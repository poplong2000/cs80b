#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CS80 统一服务：便携屏推帧 + 虚拟声卡独立声道，共享同一条 QDC1 串口。

工作方式：
  1. 打开 COM20（或 --com 指定），HELLO 握手；
  2. 显示线程：抓 800x1280 虚拟屏 -> BGR565 -> LZ4 -> QDC1 BEGIN/DATA/COMMIT 或 PATCH；
  3. 音频线程：WASAPI 环回 VB-CABLE 输出 -> 16 kHz 单声道 PCM16LE -> QDC1 type 9 实时流；
  4. 两类命令共用 _lock 串行发送，固件已实测可在 PCM 流中穿插整帧/PATCH。

依赖全部随包内置在 vendor/（soundcard、numpy、lz4、mss、dxcam、comtypes、xxhash）。
"""
import argparse
import ctypes
import datetime
import json
import os
import struct
import sys
import threading
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "vendor"))

import warnings
import serial
from serial.tools import list_ports
import xxhash as xx
import lz4.block
import mss
import numpy as np

# 必须在 soundcard 之前导入：dxcam 依赖 comtypes，后者在导入时会 CoInitializeEx；
# 若 soundcard 先设置了 STA 线程模式，comtypes 会因 RPC_E_CHANGED_MODE 加载失败。
try:
    import dxcam
except Exception:  # vendor 缺失时仍可用 GDI / mss 回退
    dxcam = None

# Cython 加速的 BGR565 转换（vendor/bgr565.pyd），缺失时回退 numpy 查表版
try:
    import bgr565 as _bgr565_ext
except Exception:
    _bgr565_ext = None

import soundcard as sc

try:
    from soundcard import SoundcardRuntimeWarning
    warnings.filterwarnings("ignore", category=SoundcardRuntimeWarning)
except Exception:
    pass

class CURSORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hCursor", wintypes.HANDLE), ("ptScreenPos", wintypes.POINT)]


MAGIC = 0x31434451
W, H = 800, 1280
FRAME = W * H * 2
BLK = 512000
PCM_RATE = 16000
PCM_CHUNK = 16384
TILE_W, TILE_H = 32, 16
TILE_BYTES = 8 + TILE_W * TILE_H * 2
MAX_TILES = 496

STATE_DIR = os.path.join(os.path.expanduser("~"), ".cs80_panel")
LOG_FILE = os.path.join(STATE_DIR, "cs80_sound.log")


def log(msg):
    line = "[%s] %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


def xx32(data):
    return xx.xxh32(data).intdigest()


class Qdc1:
    """QDC1 串口：所有命令都过 _lock，保证显示/音频不互相穿插。"""

    def __init__(self, port):
        self.s = serial.Serial(port, 115200, timeout=0.05, write_timeout=10)
        self.seq = 0
        self.lock = threading.RLock()
        self.rx_buf = bytearray()

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass

    def resync(self):
        """链路失败后恢复：丢弃残留 ACK / 串口缓冲，重新 HELLO 确认设备在线。
        status=8 超时后固件可能还在补发迟到的 ACK，不同步会导致后续 wait_acks
        全部错位 -> 连续失败 -> 显示线程退出 -> 屏停在「等待连接」。"""
        with self.lock:
            try:
                self.s.reset_input_buffer()
                self.s.reset_output_buffer()
            except Exception:
                pass
            self.rx_buf.clear()
        r = self.cmd(1, flags=2, wait=8)
        if r.get("status") != 0:
            raise RuntimeError("resync HELLO %s" % r)
        return r

    def _write_packet(self, kind, flags, offset, raw, payload):
        """组包并写出，返回本包 seq；不读 ACK（供批量流水线使用）。"""
        self.seq += 1
        h = bytearray(32)
        struct.pack_into("<I", h, 0, MAGIC)
        h[4] = 1
        h[5] = kind
        struct.pack_into("<H", h, 6, flags)
        struct.pack_into("<I", h, 8, self.seq)
        struct.pack_into("<I", h, 12, offset)
        struct.pack_into("<I", h, 16, len(payload))
        struct.pack_into("<I", h, 20, raw)
        struct.pack_into("<I", h, 24, xx32(payload))
        struct.pack_into("<I", h, 28, xx32(bytes(h[:28])))
        pkt = bytes(h) + payload
        # 总长正好 512 整数倍时 HCD 补 ZLP，固件不认 -> 拆成 len-1 + 1
        if len(pkt) % 512 == 0:
            self.s.write(pkt[:-1])
            self.s.write(pkt[-1:])
        else:
            self.s.write(pkt)
        return self.seq

    def cmd(self, kind, flags=0, offset=0, raw=0, payload=b"", wait=8.0):
        with self.lock:
            self._write_packet(kind, flags, offset, raw, payload)
            return self._ack(wait)

    def cmd_nowait(self, kind, flags=0, offset=0, raw=0, payload=b""):
        """只写不等 ACK，返回 seq。必须随后用 wait_acks 收取。"""
        with self.lock:
            return self._write_packet(kind, flags, offset, raw, payload)

    def wait_acks(self, n, wait=8.0):
        """一次收取 n 个 ACK（固件按命令顺序回复）。"""
        with self.lock:
            return [self._ack(wait) for _ in range(n)]

    def _parse_ack(self, buf):
        """解析 rx_buf 里的一个 ACK，返回 (结果, 消费字节数)；未完整返回 (None, 0)。"""
        if len(buf) < 32:
            return None, 0
        plen = struct.unpack_from("<I", buf, 16)[0]
        if plen > 1024 * 1024:
            return None, 1
        need = 32 + plen
        if len(buf) < need:
            return None, 0
        if bytes(buf[:4]) == b"QDC1" and xx32(bytes(buf[:28])) == struct.unpack_from("<I", buf, 28)[0]:
            vals = struct.unpack_from("<6I", buf, 32)
            seq = struct.unpack_from("<I", buf, 8)[0]
            return ({"status": vals[0], "rx": vals[1], "dec": vals[2],
                     "draw": vals[3], "heap": vals[4], "detail": vals[5],
                     "seq": seq}, need)
        return None, 1

    def _ack(self, wait):
        # 关键：不要用 read(256) 等超时。设备只回 32 字节，read(256) 会一直等到
        # serial timeout（0.05s）才返回，每次命令白等 50ms，把帧率压到 ~14fps。
        # 改成先查 in_waiting，有数据才读；实测 ACK 100ms -> 0.86ms。
        end = time.time() + wait
        buf = self.rx_buf
        while time.time() < end:
            n = self.s.in_waiting
            if n:
                buf += self.s.read(n)
            else:
                time.sleep(0.0002)
            while len(buf) >= 32:
                r, consumed = self._parse_ack(buf)
                if r is not None:
                    del buf[:consumed]
                    return r
                if consumed:
                    del buf[:consumed]
                    continue
                break
        return {"status": None, "err": "timeout"}

    # ---- 音频子命令（QDC1 type 7） ----
    def audio(self, sub, offset=0, raw=0, wait=8.0):
        return self.cmd(7, flags=sub, offset=offset, raw=raw, wait=wait)

    def pcm_start(self):
        return self.audio(7, offset=PCM_RATE, raw=1, wait=15)

    def pcm_send(self, chunk):
        if not chunk or len(chunk) > PCM_CHUNK or (len(chunk) & 1):
            return {"status": None, "err": "bad-pcm-length"}
        return self.cmd(9, raw=len(chunk), payload=chunk, wait=10)

    def pcm_stop(self):
        return self.audio(1, wait=10)


# BGR565 查表：比逐通道 astype 快，避免每次抓屏分配 3 个 uint16 临时数组
_B565_B = ((np.arange(256, dtype=np.uint16) & 0xF8) << 8)
_B565_G = ((np.arange(256, dtype=np.uint16) & 0xFC) << 3)
_B565_R = (np.arange(256, dtype=np.uint16) >> 3)


def bgr565_numpy(raw):
    """numpy 查表版（回退用）。BGRA uint8 (H,W,4) -> BGR565 uint8 bytes。"""
    return (_B565_B[raw[:, :, 0]] | _B565_G[raw[:, :, 1]] |
            _B565_R[raw[:, :, 2]]).astype("<u2").tobytes()


USE_CYTHON = True   # main() 里可用 --no-cython 关闭，用于 A/B 对比
USE_DITHER = True   # main() 里可用 --no-dither 关闭，用于 A/B 对比


def bgr565(raw):
    """BGR/BGRA uint8 -> BGR565 bytes。优先 Cython（含 Bayer 抖动），缺失回退 numpy。"""
    if _bgr565_ext is not None and USE_CYTHON:
        try:
            arr = raw if raw.ndim == 3 and raw.shape[2] == 3 else raw[:, :, :3]
            return _bgr565_ext.bgr565(np.ascontiguousarray(arr), 1 if USE_DITHER else 0).tobytes()
        except Exception:
            pass
    return bgr565_numpy(raw)


class DdaGrab:
    """DXGI Desktop Duplication 抓屏（dxcam），替代 GDI BitBlt。

    实测 CS80 800x1280 虚拟屏：DDA 5.5ms/次，GDI 24.2ms/次。
    桌面静止时 DDA 无新合成帧，grab_array() 返回 None，调用方应跳过而不是报错。
    """

    def __init__(self, output_idx, width=W, height=H):
        if dxcam is None:
            raise RuntimeError("vendor 里没有 dxcam")
        self.cam = dxcam.create(
            device_idx=0, output_idx=output_idx, output_color="BGR",
            processor_backend="numpy", max_buffer_len=16,
        )
        if (self.cam.width, self.cam.height) != (width, height):
            size = (self.cam.width, self.cam.height)
            self.cam.release()
            raise RuntimeError("DXGI 输出 %d 尺寸 %s != %s" % (output_idx, size, (width, height)))
        for _ in range(5):
            self.cam.grab()

    def grab_array(self):
        """返回 (H,W,3) BGR uint8；无新帧返回 None。"""
        return self.cam.grab()

    def close(self):
        try:
            self.cam.release()
        except Exception:
            pass


def pick_dda_output():
    """从 dxcam.output_info() 里找 800x1280 的 DXGI 输出序号。"""
    if dxcam is None:
        return None
    import re
    for line in dxcam.output_info().splitlines():
        m = re.search(r"Output\[(\d+)\].*?Res:\((\d+),\s*(\d+)\)", line)
        if m and (int(m.group(2)), int(m.group(3))) == (W, H):
            return int(m.group(1))
    return None


class GdiGrab:
    """原生 GDI BitBlt+GetDIBits 抓屏，比 mss 快约 40%（实测 32ms -> 20ms）。
    抓不到时（如远程会话）由 Display 回退到 mss。
    """

    SRCCOPY = 0x00CC0020

    class _BIH(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    def __init__(self, left, top, width, height):
        self.u = ctypes.windll.user32
        self.g = ctypes.windll.gdi32
        self.x, self.y, self.w, self.h = left, top, width, height
        self.hdc = self.u.GetDC(0)
        self.memdc = self.g.CreateCompatibleDC(self.hdc)
        self.hbm = self.g.CreateCompatibleBitmap(self.hdc, width, height)
        self.old = self.g.SelectObject(self.memdc, self.hbm)
        bi = self._BIH()
        bi.biSize = ctypes.sizeof(bi)
        bi.biWidth = width
        bi.biHeight = height
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0
        self.bi = bi
        self.buf = ctypes.create_string_buffer(width * height * 4)
        # 试抓一次，失败则抛异常让调用方回退
        self.grab_array()

    def grab_array(self):
        ok = self.g.BitBlt(self.memdc, 0, 0, self.w, self.h,
                           self.hdc, self.x, self.y, self.SRCCOPY)
        if not ok:
            raise RuntimeError("BitBlt 失败")
        n = self.g.GetDIBits(self.memdc, self.hbm, 0, self.h,
                             self.buf, ctypes.byref(self.bi), 0)
        if not n:
            raise RuntimeError("GetDIBits 失败")
        # DIB 是自下而上的 BGRA，翻转到正常行序
        arr = np.frombuffer(self.buf, dtype=np.uint8).reshape(self.h, self.w, 4)
        return arr[::-1]

    def close(self):
        try:
            self.g.SelectObject(self.memdc, self.old)
            self.g.DeleteObject(self.hbm)
            self.g.DeleteDC(self.memdc)
            self.u.ReleaseDC(0, self.hdc)
        except Exception:
            pass


class Display:
    """抓屏 + BGR565 + smart patch，算法移植自 cs80_ext.cs。"""

    def __init__(self, q, cfg):
        self.q = q
        self.monitor_index = int(cfg.get("monitor_index", -1))
        self.mode = cfg.get("mode", "smart")
        self.cursor = bool(cfg.get("cursor", True))
        self.fps = int(cfg.get("fps", 0))
        self.shadow = None          # bytearray，原地复用不重复分配 2 MB
        self.shadow_arr = None      # self.shadow 的 uint16 (H,W) 视图
        self.batch_ack = not cfg.get("no_batch_ack", False)
        self.batch_max_bytes = int(cfg.get("batch_max_bytes", 0))  # 批量 ACK 的整帧负载上限
        self.diff_step = int(cfg.get("diff_step", 4)) or 1
        self.diff_full_every = int(cfg.get("diff_full_every", 15))
        # DDA 无新帧时的轮询间隔：1ms 会让 dxcam 每秒空查 1000 次，
        # 在 CPU 紧张时单是抓屏线程就能占满一个核；4ms 仍远高于面板 60Hz，
        # 最坏只多等 4ms，但能显著降低空转开销。
        self.capture_idle_s = max(0.001, min(0.02,
                                             float(cfg.get("capture_idle_ms", 4)) / 1000.0))
        self.full_threshold = int(cfg.get("full_threshold", 200))
        self.lz4_mode = cfg.get("lz4_mode", "fast")
        self.step_count = 0
        self.full_checks = 0        # 漏检复核/定期兜底触发次数
        self.cursor_checks = 0      # 鼠标区域逐像素判脏补回的 tile 数
        self.last_hash = 0
        self.sct = mss.MSS() if hasattr(mss, "MSS") else mss.mss()
        self.mon = self._pick_monitor()
        if self.mon is None:
            raise RuntimeError("找不到 800x1280 虚拟显示器（先装虚拟屏驱动）")
        # 抓屏优先级：DDA(DXGI) -> 原生 GDI BitBlt -> mss
        self.dda = None
        self.gdi = None
        if not cfg.get("no_dda") and dxcam is not None:
            try:
                out_idx = self.monitor_index if self.monitor_index >= 0 else pick_dda_output()
                if out_idx is None:
                    raise RuntimeError("找不到 %dx%d 的 DXGI 输出" % (W, H))
                self.dda = DdaGrab(out_idx)
                log("抓屏：DDA (DXGI Desktop Duplication)，输出 %d" % out_idx)
            except Exception as e:
                log("DDA 抓屏不可用，回退 GDI：%s" % e)
        if self.dda is None and os.name == "nt":
            try:
                self.gdi = GdiGrab(self.mon["left"], self.mon["top"], W, H)
                log("抓屏：原生 GDI BitBlt")
            except Exception as e:
                log("GDI 抓屏不可用，回退 mss：%s" % e)
        self.full = 0
        self.patch = 0
        self.skip = 0
        self.bytes = 0
        # 抓屏/推帧解耦：抓屏线程按 DDA 自然节奏填单槽，推帧线程只消费最新帧。
        # 单槽「新的覆盖旧的」保证低延迟：推帧慢时不会积压过期画面。
        self.decouple = not cfg.get("no_decouple", False) and self.dda is not None
        self.slot = None                       # (frame_bytes, capture_ts)
        self.slot_cond = threading.Condition()
        self.cap_frames = 0                    # 抓屏线程产出的帧数
        self.cap_drops = 0                     # 未被消费就被覆盖的帧数
        self.push_frames = 0                   # 推帧线程消费的帧数
        # 端到端延迟：DDA 抓到新帧 -> 该帧最后一个 QDC1 ACK 返回。
        # 拆成排队（帧在单槽里等推帧线程）与推送（BGR565+diff+串口）两段，
        # 便于区分「解耦积压」与「处理链路慢」。只统计真正推送成功的帧。
        self.latency_enabled = not cfg.get("no_latency", False)
        self.lat_total = []
        self.lat_queue = []
        self.lat_push = []

    def _pick_monitor(self):
        mons = self.sct.monitors[1:]
        if self.monitor_index >= 0 and self.monitor_index < len(mons):
            m = mons[self.monitor_index]
        else:
            m = next((x for x in mons if x["width"] == W and x["height"] == H), None)
        if m is None:
            return None
        return {"left": m["left"], "top": m["top"], "width": W, "height": H}

    def grab(self):
        if self.dda is not None:
            try:
                raw = self.dda.grab_array()  # BGR, uint8；静止时为 None
                if raw is None:
                    return None
                return bgr565(raw)
            except Exception as e:
                log("DDA 抓屏异常，回退 GDI/mss：%s" % e)
                self.dda.close()
                self.dda = None
        if self.gdi is not None:
            try:
                return bgr565(self.gdi.grab_array())
            except Exception:
                self.gdi = None  # 本次失败后永久回退 mss
        raw = np.asarray(self.sct.grab(self.mon))  # BGRA, uint8
        return bgr565(raw)

    def push_full(self, frame):
        fh = xx32(frame)
        # 预算每块压缩结果，按「整帧总负载」决定是否批量 ACK：
        # 实测 bulk 连续写 6 包时，若总负载过大（噪点帧 4×512032B 裸块 ≈ 2MB），
        # 固件接收不过来 -> BAD_HASH/BAD_STATE/3s 超时，屏闪回「等待连接」；
        # 逐条 ACK 同场景 69 帧 0 失败。渐变帧 ~320KB 批量稳定，保持低延迟。
        blocks = []
        total_bytes = 0
        for off in range(0, FRAME, BLK):
            src = frame[off:off + BLK]
            comp = lz4.block.compress(src, mode=self.lz4_mode, store_size=False)
            use_comp = len(comp) < len(src)
            payload_len = len(comp) if use_comp else len(src)
            total_bytes += payload_len + 64
            blocks.append((off, src, comp if use_comp else None))
        use_batch = self.batch_ack and total_bytes <= self.batch_max_bytes
        if use_batch:
            # BEGIN + 4×DATA + COMMIT 连续写，最后按 seq 收 6 个 ACK。
            # 固件顺序处理并逐条回 ACK，字节流不会丢；省掉 5 次往返等待。
            # 整批必须包在同一个 RLock 内，否则音频线程会插进 PCM 命令，
            # ACK 交错后 wait_acks 会收到不属于本批的回复。
            with self.q.lock:
                seqs = [self.q.cmd_nowait(2, offset=0, raw=FRAME)]
                for off, src, comp in blocks:
                    if comp is not None:
                        seqs.append(self.q.cmd_nowait(3, flags=1, offset=off,
                                                      raw=len(src), payload=comp))
                        self.bytes += len(comp) + 64
                    else:
                        seqs.append(self.q.cmd_nowait(3, flags=0, offset=off,
                                                      raw=len(src), payload=src))
                        self.bytes += len(src) + 64
                seqs.append(self.q.cmd_nowait(4, flags=1, offset=fh))
                acks = self.q.wait_acks(len(seqs))
            for i, r in enumerate(acks):
                if r.get("status") != 0:
                    raise RuntimeError("FULL ack#%d %s" % (i, r))
                if r.get("seq") != seqs[i]:
                    raise RuntimeError("FULL ack seq#%d %s != %s" %
                                       (i, r.get("seq"), seqs[i]))
        else:
            r = self.q.cmd(2, offset=0, raw=FRAME, wait=6)
            if r.get("status") != 0:
                raise RuntimeError("BEGIN %s" % r)
            for off, src, comp in blocks:
                if comp is not None:
                    r = self.q.cmd(3, flags=1, offset=off, raw=len(src), payload=comp, wait=15)
                    self.bytes += len(comp) + 64
                else:
                    r = self.q.cmd(3, flags=0, offset=off, raw=len(src), payload=src, wait=15)
                    self.bytes += len(src) + 64
                if r.get("status") != 0:
                    raise RuntimeError("DATA@%d %s" % (off, r))
            r = self.q.cmd(4, flags=1, offset=fh, wait=6)
            if r.get("status") != 0:
                raise RuntimeError("COMMIT %s" % r)
        # shadow 用 bytearray 原地维护，后续 patch 不再复制整帧
        if self.shadow is None:
            self.shadow = bytearray(FRAME)
            self.shadow_arr = np.frombuffer(self.shadow, dtype="<u2").reshape(H, W)
        self.shadow[:] = frame
        self.last_hash = fh
        self.full += 1

    def push_patch(self, frame, blocks):
        """返回 True 表示确实推送了 patch，False 表示无脏块被跳过。"""
        coords = [(tx * TILE_W, ty * TILE_H) for ty, tx in zip(*np.where(blocks))]
        coords = coords[:MAX_TILES]
        if not coords:
            self.skip += 1
            return False
        fa = np.frombuffer(frame, dtype="<u2").reshape(H, W)
        sa = self.shadow_arr
        patch = bytearray(8)
        # 只把脏 tile 写回 shadow，不再 bytearray(sa) + bytes(sh) 两次 2 MB 拷贝
        for tx, ty in coords:
            x0, x1 = tx, tx + TILE_W
            y0, y1 = ty, ty + TILE_H
            tile = fa[y0:y1, x0:x1]
            patch += struct.pack("<HHHH", tx, ty, TILE_W, TILE_H)
            patch += tile.tobytes()
            sa[y0:y1, x0:x1] = tile
        target = xx32(self.shadow)
        struct.pack_into("<I", patch, 0, target)
        struct.pack_into("<I", patch, 4, len(coords))
        comp = lz4.block.compress(bytes(patch), mode=self.lz4_mode, store_size=False)
        r = self.q.cmd(10, flags=1, offset=self.last_hash, raw=len(patch), payload=comp, wait=15)
        if r.get("status") != 0:
            raise RuntimeError("PATCH %s" % r)
        if r.get("detail") and r["detail"] != target:
            raise RuntimeError("PATCH hash mismatch dev=%x host=%x" % (r["detail"], target))
        self.last_hash = target
        self.patch += 1
        self.bytes += len(comp) + 64
        return True

    def _add_latency(self, queue_ms, push_ms):
        """记录一帧的排队/推送延迟（只有推帧线程调用，无需加锁）。"""
        if not self.latency_enabled:
            return
        self.lat_total.append(queue_ms + push_ms)
        self.lat_queue.append(queue_ms)
        self.lat_push.append(push_ms)

    def _latency_line(self):
        """输出本统计周期的延迟分位，并清空窗口。"""
        if not self.lat_total:
            return ""
        def pct(a, p):
            s = sorted(a)
            return s[min(len(s) - 1, int(len(s) * p))]
        n = len(self.lat_total)
        line = ("延迟(ms) n=%d 端到端 p50=%.1f p95=%.1f max=%.1f | "
                "排队 p50=%.1f p95=%.1f | 推送 p50=%.1f p95=%.1f" %
                (n, pct(self.lat_total, 0.5), pct(self.lat_total, 0.95),
                 max(self.lat_total), pct(self.lat_queue, 0.5),
                 pct(self.lat_queue, 0.95), pct(self.lat_push, 0.5),
                 pct(self.lat_push, 0.95)))
        self.lat_total.clear()
        self.lat_queue.clear()
        self.lat_push.clear()
        return line

    def diff_blocks(self, fa, step=1):
        """按 tile 判断脏块。step>1 时每个 tile 内每隔 step 像素采样一次。

        step 只影响「是否把这个 tile 标脏」，不影响推送的 tile 像素（仍整块 32x16 传），
        所以漏检的后果是设备少更新一小块，主机 shadow 也不同步——必须靠兜底修正。
        """
        sa = self.shadow_arr
        if step <= 1:
            diff = fa != sa
        else:
            diff = fa[::step, ::step] != sa[::step, ::step]
        return diff.reshape(H // TILE_H, TILE_H // step,
                            W // TILE_W, TILE_W // step).any(axis=(1, 3))

    def cursor_tiles(self):
        """鼠标指针附近需要逐像素判脏的 tile；鼠标不在虚拟屏时返回空。

        DXGI 抓屏包含指针，但 4 像素降采样可能漏掉快速移动的小指针，
        漏掉后要等 diff-full-every（默认 15 帧 ≈ 280ms）兜底，手感很差。
        这里只对指针周围 48px 做精确比较，成本约几十微秒。
        """
        if not self.cursor or os.name != "nt":
            return []
        ci = CURSORINFO()
        ci.cbSize = ctypes.sizeof(CURSORINFO)
        try:
            if not ctypes.windll.user32.GetCursorInfo(ctypes.byref(ci)) or not (ci.flags & 1):
                return []
            x = ci.ptScreenPos.x - self.mon["left"]
            y = ci.ptScreenPos.y - self.mon["top"]
        except Exception:
            return []
        if not (0 <= x < W and 0 <= y < H):
            return []
        r = 48  # 覆盖箭头 + 悬停高亮，避免边缘被降采样漏掉
        x0, x1 = max(0, (x - r) // TILE_W), min(W // TILE_W, (x + r) // TILE_W + 1)
        y0, y1 = max(0, (y - r) // TILE_H), min(H // TILE_H, (y + r) // TILE_H + 1)
        return [(tx, ty) for ty in range(y0, y1) for tx in range(x0, x1)]

    def force_cursor_tiles(self, fa, blocks):
        """把鼠标区域里被降采样漏掉的脏 tile 补回 blocks，返回补回数量。"""
        sa = self.shadow_arr
        if sa is None:
            return 0
        added = 0
        for tx, ty in self.cursor_tiles():
            if blocks[ty, tx]:
                continue
            x0, y0 = tx * TILE_W, ty * TILE_H
            tile = fa[y0:y0 + TILE_H, x0:x0 + TILE_W]
            if not np.array_equal(tile, sa[y0:y0 + TILE_H, x0:x0 + TILE_W]):
                blocks[ty, tx] = True
                added += 1
        return added

    def _push_frame(self, frame):
        """把一帧推到设备：整帧 / LZ4 / smart patch。返回 True 表示确实推送了。"""
        if self.mode == "full" or self.shadow is None:
            self.push_full(frame)
            return True
        fh = xx32(frame)
        if fh == self.last_hash:
            self.skip += 1
            return False
        if self.mode == "lz4":
            self.push_full(frame)
            return True
        fa = np.frombuffer(frame, dtype="<u2").reshape(H, W)
        self.step_count += 1
        step = self.diff_step
        blocks = self.diff_blocks(fa, step)
        added = self.force_cursor_tiles(fa, blocks)  # 鼠标区域不允许多帧漏检
        self.cursor_checks += added
        dirty = int(blocks.sum())
        # 兜底1：降采样可能漏掉细线/小字（采样点恰好全落在未变像素上）。
        # 定期做一次全量 diff，把漏掉的脏 tile 补上。
        if step > 1 and self.diff_full_every > 0 and \
                self.step_count % self.diff_full_every == 0:
            full = self.diff_blocks(fa, 1)
            if not np.array_equal(full, blocks):
                blocks = full
                dirty = int(blocks.sum())
                self.full_checks += 1
        # 兜底2：降采样判定「无变化」但整帧哈希不同 -> 一定是漏检，立即全量复核
        if step > 1 and dirty == 0 and fh != self.last_hash:
            blocks = self.diff_blocks(fa, 1)
            dirty = int(blocks.sum())
            self.full_checks += 1
        if dirty > self.full_threshold:
            self.push_full(frame)
            return True
        try:
            return self.push_patch(frame, blocks)  # 传 blocks，patch 内不再重复算一遍 diff
        except Exception:
            self.shadow = None
            self.shadow_arr = None
            self.push_full(frame)
            return True

    def step(self):
        """耦合模式：抓一帧立刻推（旧路径，供 --no-decouple 对比）。"""
        frame = self.grab()
        if frame is None:  # DDA：桌面无变化，无需推帧
            self.skip += 1
            time.sleep(0.001)
            return
        t0 = time.perf_counter()
        pushed = self._push_frame(frame)
        if pushed:  # 耦合模式抓完立刻推，排队时间为 0
            self._add_latency(0.0, (time.perf_counter() - t0) * 1000.0)

    def capture_loop(self, stop):
        """抓屏线程：按 DDA 自然节奏取帧，单槽保留最新帧。

        DDA 只在 DWM 重新合成时产出新帧；本线程高频轮询，一旦拿到新帧立即
        覆盖 slot 并唤醒推帧线程。推帧线程慢时（patch + 串口 ACK），中间的
        帧被覆盖丢弃——这是有意的低延迟取舍，宁可推旧画面的最新态，也不
        排队推积压的过期帧。
        """
        err = 0
        while not stop.is_set():
            try:
                frame = self.grab()
                if frame is not None:
                    cap_ts = time.perf_counter()  # DDA 帧可用时刻，延迟打点起点
                    with self.slot_cond:
                        if self.slot is not None:
                            self.cap_drops += 1
                        self.slot = (frame, cap_ts)
                        self.slot_cond.notify()
                    self.cap_frames += 1
                    err = 0
                else:
                    # DDA 无新帧：短暂休眠，避免空转烧 CPU
                    time.sleep(self.capture_idle_s)
            except Exception as e:
                err += 1
                log("抓屏线程异常(%d): %s" % (err, e))
                if err >= 5:
                    log("抓屏连续失败过多，线程退出")
                    break
                time.sleep(0.05)
        with self.slot_cond:
            self.slot_cond.notify_all()  # 唤醒等待中的推帧线程以便退出

    def run(self, stop):
        period = 1.0 / self.fps if self.fps > 0 else 0.0
        cap_thread = None
        if self.decouple:
            cap_thread = threading.Thread(target=self.capture_loop, args=(stop,),
                                          daemon=True, name="capture")
            cap_thread.start()
            log("抓屏/推帧解耦：capture 线程已启动")
        err = 0
        t0 = time.time()
        while not stop.is_set():
            begin = time.time()
            try:
                if self.decouple:
                    with self.slot_cond:
                        if self.slot is None:
                            self.slot_cond.wait(0.2)
                        if self.slot is None:
                            continue
                        frame, cap_ts = self.slot
                        self.slot = None     # 取走后立即释放槽，抓屏线程可继续填
                    push_t0 = time.perf_counter()
                    pushed = self._push_frame(frame)
                    push_t1 = time.perf_counter()
                    if pushed:
                        self._add_latency((push_t0 - cap_ts) * 1000.0,
                                          (push_t1 - push_t0) * 1000.0)
                    self.push_frames += 1
                else:
                    self.step()
                err = 0
            except Exception as e:
                err += 1
                log("显示推帧失败(%d): %s" % (err, e))
                # 关键：失败后必须 resync + 重置 shadow。status=8/3 之后固件状态机
                # 可能已损坏、串口有迟到 ACK，直接重试会连续错位直至线程退出、
                # 屏停在「等待连接」。重连后下一帧推完整整帧自愈。
                try:
                    self.reset_link()
                    log("链路已重同步，下一帧重建整帧")
                except Exception as re:
                    log("链路重同步失败：%s" % re)
                if err >= 5:
                    log("连续失败过多，显示线程退出（守护会拉起服务）")
                    return
                time.sleep(0.3)
            dt = time.time() - begin
            if period and dt < period:
                stop.wait(period - dt)
            if time.time() - t0 > 10:
                if self.decouple:
                    log("显示: 抓屏 %d (丢弃 %d) / 推帧 %d / 整帧 %d 局部 %d 跳过 %d 兜底 %d 鼠标补检 %d 传输 %.1fMB" %
                        (self.cap_frames, self.cap_drops, self.push_frames,
                         self.full, self.patch, self.skip, self.full_checks,
                         self.cursor_checks, self.bytes / 1048576.0))
                else:
                    log("显示: 整帧 %d 局部 %d 跳过 %d 传输 %.1fMB" %
                        (self.full, self.patch, self.skip, self.bytes / 1048576.0))
                lat = self._latency_line()
                if lat:
                    log(lat)
                t0 = time.time()
        if cap_thread is not None:
            cap_thread.join(timeout=2.0)

    def reset_link(self):
        """链路失败后重置显示状态：重新握手 + 丢弃影子 framebuffer。
        下一帧会推完整整帧重建设备状态；并临时降级逐条 ACK 避免再次踩坑。"""
        self.q.resync()
        self.shadow = None
        self.shadow_arr = None
        self.last_hash = 0

    def close(self):
        if self.dda is not None:
            self.dda.close()
            self.dda = None
        if self.gdi is not None:
            self.gdi.close()
            self.gdi = None


def pick_loopback(name=None):
    """返回可 record 的环回麦克风。VB-CABLE：播放端 CABLE Input -> 捕获端 CABLE Output。"""
    mics = [m for m in sc.all_microphones(include_loopback=True)]
    if name:
        # 用户写 CABLE Input 时自动映射到它的环回端 CABLE Output
        key = name.lower()
        if "cable input" in key:
            key = "cable output"
        for m in mics:
            if key in m.name.lower():
                return m
        raise RuntimeError("找不到音频设备：%s（可用：%s）" % (name, ", ".join(x.name for x in mics)))
    for m in mics:
        if "cable output" in m.name.lower():
            return m
    for m in mics:
        if m.isloopback:
            return m
    return None


def audio_loop(q, cfg, stop):
    """WASAPI 环回 -> 16 kHz 单声道 PCM16LE -> QDC1 type 9 实时流。"""
    # COM 是线程本地的：soundcard 在导入线程初始化 MTA，音频线程必须自己初始化，
    # 否则 CoCreateInstance 返回 0x800401f0 (CO_E_NOTINITIALIZED)。
    com_ok = False
    if os.name == "nt":
        try:
            hr = ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
            code = hr & 0xFFFFFFFF
            com_ok = code in (0, 1, 0x80010106)  # S_OK / S_FALSE / RPC_E_CHANGED_MODE
        except Exception:
            com_ok = False
    name = cfg.get("audio_device")
    mic = pick_loopback(name)
    if mic is None:
        log("没有可用音频环回设备，音频线程退出")
        return
    log("音频声道：%s" % mic.name)
    volume = cfg.get("volume")
    if volume is not None:
        q.audio(2, offset=int(volume))
    q.pcm_start()
    block = max(1, int(PCM_RATE * 0.1))  # 100 ms
    frames = 0
    bytes_sent = 0
    silence = 0
    t0 = time.time()
    try:
        with mic.recorder(samplerate=PCM_RATE, channels=1, blocksize=block) as rec:
            while not stop.is_set():
                data = rec.record(numframes=block)  # (frames, channels) float32
                if data is None or not len(data):
                    continue
                mono = np.asarray(data).reshape(-1)
                pcm = np.clip(mono, -1.0, 1.0)
                pcm = (pcm * 32767.0).astype("<i2").tobytes()
                r = q.pcm_send(pcm)
                if r.get("status") != 0:
                    log("PCM 发送失败：%s" % r)
                    # 固件可能已退出 PCM 态，尝试重启
                    q.audio(7, offset=PCM_RATE, raw=1, wait=15)
                frames += 1
                bytes_sent += len(pcm)
                if np.max(np.abs(mono)) < 0.0005:
                    silence += 1
                if time.time() - t0 > 10:
                    log("音频: %d 块 / %.1f KB / 静音 %d 块" %
                        (frames, bytes_sent / 1024.0, silence))
                    frames = 0; bytes_sent = 0; silence = 0; t0 = time.time()
    except Exception as e:
        log("音频线程异常：%s" % e)
    finally:
        try:
            q.pcm_stop()
        except Exception:
            pass
        if com_ok:
            try:
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass


def find_port():
    for p in list_ports.comports():
        desc = p.description or ""
        if getattr(p, "vid", None) == 0x2C7C and "REPL" in desc:
            return p.device
    # PID 在部分机器上读不到，退化成按口名找
    for p in list_ports.comports():
        if "Quectel" in (p.description or "") and "REPL" in (p.description or ""):
            return p.device
    return None


def main():
    ap = argparse.ArgumentParser(description="CS80 统一服务（便携屏 + 独立声卡）")
    ap.add_argument("--com", help="QDC1 串口，默认自动探测")
    ap.add_argument("--mode", default="smart", choices=["smart", "full", "lz4"])
    ap.add_argument("--fps", type=int, default=0)
    ap.add_argument("--monitor", type=int, default=-1)
    ap.add_argument("--audio-device", help="虚拟声卡名称关键字，默认找 CABLE")
    ap.add_argument("--volume", type=int, help="启动音量 0..100（不指定则保持设备当前值）")
    ap.add_argument("--no-audio", action="store_true", help="只推画面")
    ap.add_argument("--no-display", action="store_true", help="只做音频")
    ap.add_argument("--no-dda", action="store_true", help="禁用 DDA，回退 GDI/mss（用于对比）")
    ap.add_argument("--no-batch-ack", action="store_true", help="整帧逐条等 ACK（用于对比）")
    ap.add_argument("--batch-max-bytes", type=int, default=0,
                    help="整帧负载超过此值自动降级逐条 ACK（默认 0=整帧一律逐条；>0 仅 A/B）")
    ap.add_argument("--no-decouple", action="store_true",
                    help="禁用抓屏/推帧解耦，回到单线程抓完立刻推（用于对比）")
    ap.add_argument("--diff-step", type=int, default=4, choices=[1, 2, 4, 8],
                    help="diff 降采样步长：1=全量，4=默认，8=最快（漏检风险高）")
    ap.add_argument("--diff-full-every", type=int, default=15,
                    help="每 N 帧做一次全量 diff 兜底，0=禁用")
    ap.add_argument("--capture-idle-ms", type=int, default=4,
                    help="DDA 无新帧时的轮询间隔毫秒（默认 4；调小降低延迟但增加 CPU 空转）")
    ap.add_argument("--full-threshold", type=int, default=200,
                    help="脏 tile 超过此数改推整帧（默认 200；鼠标经过内容密集窗口时保持局部补丁，避免整帧卡顿）")
    ap.add_argument("--no-cython", action="store_true",
                    help="禁用 Cython 加速的 BGR565 转换，回退 numpy（用于 A/B 对比）")
    ap.add_argument("--no-dither", action="store_true",
                    help="关闭 BGR565 的 Bayer 抖动着色（默认开启，用于 A/B 对比）")
    ap.add_argument("--no-latency", action="store_true",
                    help="关闭端到端延迟统计（默认开启，每 10 秒输出 p50/p95/max）")
    ap.add_argument("--no-cursor", action="store_true",
                    help="关闭鼠标区域逐像素判脏（默认开启，用于 A/B 对比）")
    ap.add_argument("--lz4-mode", default="fast",
                    choices=["high_compression", "default", "fast"],
                    help="LZ4 压缩模式（默认 high_compression；渐变/纹理帧 fast 快 20-60 倍）")
    args = ap.parse_args()
    global USE_CYTHON, USE_DITHER
    USE_CYTHON = not args.no_cython and _bgr565_ext is not None
    USE_DITHER = not args.no_dither

    port = args.com or find_port()
    if not port:
        log("找不到 CS80 数据口")
        return 2
    log("连接 %s" % port)
    q = Qdc1(port)
    r = q.cmd(1, flags=2)
    if r.get("status") != 0:
        log("HELLO 失败：%s" % r)
        q.close()
        return 2
    log("QDC1 OK features=0x%x" % r.get("detail", 0))

    cfg = {"monitor_index": args.monitor, "mode": args.mode, "fps": args.fps,
           "audio_device": args.audio_device, "volume": args.volume,
           "no_dda": args.no_dda, "no_batch_ack": args.no_batch_ack,
           "batch_max_bytes": args.batch_max_bytes,
           "no_decouple": args.no_decouple, "no_latency": args.no_latency,
           "diff_step": args.diff_step, "diff_full_every": args.diff_full_every,
           "capture_idle_ms": args.capture_idle_ms,
           "full_threshold": args.full_threshold, "cursor": not args.no_cursor,
           "lz4_mode": args.lz4_mode}
    stop = threading.Event()
    threads = []
    d = None
    if not args.no_display:
        try:
            d = Display(q, cfg)
        except Exception as e:
            log("显示初始化失败：%s" % e)
        else:
            t = threading.Thread(target=d.run, args=(stop,), daemon=True, name="display")
            t.start()
            threads.append(t)
    if not args.no_audio:
        t = threading.Thread(target=audio_loop, args=(q, cfg, stop), daemon=True, name="audio")
        t.start()
        threads.append(t)

    def on_signal(signum, frame):
        log("收到退出信号")
        stop.set()

    try:
        import signal
        signal.signal(signal.SIGTERM, on_signal)
        signal.signal(signal.SIGINT, on_signal)
    except Exception:
        pass
    while not stop.is_set():
        stop.wait(1.0)
    log("服务退出")
    for t in threads:               # 先等线程退出，再释放抓屏器/串口
        t.join(timeout=3.0)
    if d is not None:
        d.close()
    q.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
