#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CS80 便携屏模式：插上 CS80 后自动把 Windows 桌面扩展到它。

工作方式：
  1. 轮询串口，识别 VID_2C7C&PID_0901 的 Quectel USB 口（或用 QDC1 HELLO 探测）；
  2. 确认 800x1280 虚拟显示器存在，必要时调用 usbmmidd 的 deviceinstaller 启用；
  3. 用 SetDisplayConfig(SDC_TOPOLOGY_EXTEND) 把桌面设为「扩展」；
  4. 启动 cs80_ext.exe 抓虚拟屏并推给 CS80；拔线后自动停止推帧。

本目录是完全独立的便携屏包：自带 Python 运行时、驱动和推帧器，不依赖仓库其它部分。
"""
import argparse
import ctypes
import datetime
import json
import os
import signal
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)  # 内置 Python 不自动把脚本目录加入搜索路径（动态导入 cs80_lte 需要）
PYW = os.path.join(HERE, "py", "pythonw.exe")
SERVICE = os.path.join(HERE, "cs80_sound.py")
EXT_EXE = os.path.join(HERE, "cs80_ext.exe")
IDD_INSTALLER = os.path.join(HERE, "drivers", "usbmmidd_v2", "deviceinstaller64.exe")
STATE_DIR = os.path.join(os.path.expanduser("~"), ".cs80_panel")
CONFIG_FILE = os.path.join(STATE_DIR, "auto_extend.json")
LOG_FILE = os.path.join(STATE_DIR, "auto_extend.log")
PID_FILE = os.path.join(STATE_DIR, "auto_extend.pid")
STARTUP_FILE = os.path.join(
    os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu",
    "Programs", "Startup", "CS80-Auto-Extend.cmd",
)

DEFAULT_CONFIG = {
    "enabled": True,
    "poll_seconds": 2.0,
    "settle_seconds": 1.0,
    "mode": "smart",
    "fps": 0,
    "monitor_index": -1,
    "monitor_width": 800,
    "monitor_height": 1280,
    "stop_repo_host": False,
    "restore_topology_on_unplug": True,
    "audio": True,
    "audio_device": "",
    "volume": 0,
    "diff_step": 4,
    "diff_full_every": 15,
    "capture_idle_ms": 4,
    "full_threshold": 200,
    "batch_max_bytes": 0,
    "lz4_mode": "fast",
    "cursor": True,
    "dither": True,
    "cython": True,
    "latency": True,
    "lte_enabled": True,
    "links_enabled": True,   # Wi-Fi / SIM 自动互补（普通权限，无需管理员）
}

CREATE_NO_WINDOW = 0x08000000
SDC_TOPOLOGY_EXTEND = 0x00000004
SDC_TOPOLOGY_INTERNAL = 0x00000001
SDC_APPLY = 0x00000080

CHILD = None
_LTE = {"next": 0.0, "busy": False, "note": "", "note_ts": 0.0}  # 拨号节流 + 日志去重
_LINKS = {"next": 0.0, "busy": False, "note": "", "note_ts": 0.0}  # 链路协同节流 + 去重


def _dedup_note(bucket, msg):
    """同一状态每 5 分钟最多记一条。"""
    now = time.time()
    if msg != bucket["note"] or now - bucket["note_ts"] > 300:
        log(msg)
        bucket["note"] = msg
        bucket["note_ts"] = now


def lte_note(msg):
    """同一状态每 5 分钟最多记一条，避免等插卡时刷屏。"""
    _dedup_note(_LTE, msg)


def lte_worker():
    """独立进程执行 AT 拨号：卡住也能硬超时，绝不拖住守护检测循环。"""
    script = os.path.join(HERE, "cs80_lte.py")
    py = os.path.join(HERE, "py", "python.exe")
    if not os.path.isfile(py):
        py = sys.executable
    try:
        r = subprocess.run([py, script, "--auto"], cwd=HERE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=90, creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        st = {}
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    st = json.loads(line)
                    break
                except Exception:
                    pass
        if st.get("ok"):
            lte_note("SIM 上网已就绪：%s" % st.get("ip"))
        elif st.get("sim_ready") is False:
            # SIM 拔出后清掉旧数据承载，避免 Windows 挂着失效的蜂窝默认路由
            if st.get("netdev_active"):
                try:
                    subprocess.run([py, script, "--down"], cwd=HERE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=20, creationflags=CREATE_NO_WINDOW)
                except Exception:
                    pass
            lte_note("SIM 未就绪，等待插卡：%s" % st.get("sim"))
        elif st.get("error"):
            lte_note("蜂窝拨号未完成：%s" % st.get("error"))
        elif out:
            lte_note("蜂窝拨号输出：%s" % out[-200:])
    except subprocess.TimeoutExpired:
        lte_note("蜂窝自动检查超时（90s），已跳过本轮")
    except Exception as e:
        lte_note("蜂窝拨号异常：%s" % e)
    finally:
        # 从本轮“结束”开始计算间隔，避免拨号子进程较慢时与下一轮背靠背抢 COM16。
        _LTE["next"] = time.time() + 15.0
        _LTE["busy"] = False


def links_worker():
    """独立进程执行链路探测/切换：Wi-Fi 假在线时断连切 SIM，恢复后重连。

    普通权限即可（断开/重连 Wi-Fi 不需要管理员），不碰系统路由表，不弹 UAC。
    """
    script = os.path.join(HERE, "cs80_links.py")
    py = os.path.join(HERE, "py", "python.exe")
    if not os.path.isfile(py):
        py = sys.executable
    try:
        r = subprocess.run([py, script, "--check"], cwd=HERE,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=60, creationflags=CREATE_NO_WINDOW)
        out = (r.stdout or b"").decode("utf-8", "replace").strip()
        st = {}
        for line in out.splitlines():
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    st = json.loads(line)
                    break
                except Exception:
                    pass
        alert = st.get("alert")
        if alert:
            _dedup_note(_LINKS, "链路告警：" + alert)
        applied = st.get("applied") or {}
        if applied.get("ok"):
            _dedup_note(_LINKS, "链路已切换 → %s（%s）" % (applied.get("want"), applied.get("info")))
    except subprocess.TimeoutExpired:
        _dedup_note(_LINKS, "链路协同检查超时（60s），已跳过本轮")
    except Exception as e:
        _dedup_note(_LINKS, "链路协同异常：%s" % e)
    finally:
        _LINKS["next"] = time.time() + 15.0
        _LINKS["busy"] = False


# ---------------------------------------------------------------- 基础工具
def ensure_state_dir():
    os.makedirs(STATE_DIR, exist_ok=True)


def log(msg):
    ensure_state_dir()
    line = "[%s] %s" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print(line)
    except Exception:
        pass


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    except Exception as e:
        log("读取配置失败，使用默认值：%s" % e)
    return cfg


def save_config(cfg):
    ensure_state_dir()
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def run_quiet(args, cwd=None, timeout=20):
    """跑子命令但不弹黑窗口，返回 (returncode, stdout+stderr)。"""
    try:
        p = subprocess.run(
            args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW, timeout=timeout,
        )
        return p.returncode, (p.stdout or b"").decode("utf-8", "replace").strip()
    except Exception as e:
        return -1, str(e)


# ---------------------------------------------------------------- 显示器
class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT), ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


MONITORENUMPROC = ctypes.WINFUNCTYPE(
    wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(RECT), wintypes.LPARAM
)


def monitors():
    user32 = ctypes.windll.user32
    found = []

    def cb(hmon, hdc, lprc, data):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            found.append({
                "device": str(mi.szDevice),
                "x": mi.rcMonitor.left,
                "y": mi.rcMonitor.top,
                "width": mi.rcMonitor.right - mi.rcMonitor.left,
                "height": mi.rcMonitor.bottom - mi.rcMonitor.top,
                "primary": bool(mi.dwFlags & 1),
            })
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return found


def set_extend_topology():
    """把 Windows 桌面拓扑切到「扩展」；返回错误码，0 = 成功。"""
    user32 = ctypes.windll.user32
    user32.SetDisplayConfig.argtypes = [
        wintypes.UINT, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.UINT
    ]
    user32.SetDisplayConfig.restype = ctypes.c_long
    # 实测：拓扑预设只能配 SDC_APPLY；再加 SDC_SAVE_TO_DATABASE / SDC_ALLOW_CHANGES 会返回 87
    flags = SDC_TOPOLOGY_EXTEND | SDC_APPLY
    return int(user32.SetDisplayConfig(0, None, 0, None, flags))


def ensure_virtual_display(cfg):
    w, h = int(cfg["monitor_width"]), int(cfg["monitor_height"])
    mons = monitors()
    target = next((m for m in mons if m["width"] == w and m["height"] == h), None)
    if not target:
        # 虚拟屏可能只是被 SDC_TOPOLOGY_INTERNAL 隐藏了，并非驱动丢失。
        # 先试一次扩展拓扑让它回来；这一步不需要管理员权限。
        set_extend_topology()
        time.sleep(1.0)
        mons = monitors()
        target = next((m for m in mons if m["width"] == w and m["height"] == h), None)
        if target:
            log("扩展拓扑已让 %dx%d 虚拟显示器重新出现" % (w, h))
    if not target and os.path.isfile(IDD_INSTALLER):
        log("没有 %dx%d 虚拟显示器，尝试启用 usbmmidd..." % (w, h))
        rc, out = run_quiet([IDD_INSTALLER, "enableidd", "1"],
                            cwd=os.path.dirname(IDD_INSTALLER), timeout=30)
        time.sleep(3)
        mons = monitors()
        target = next((m for m in mons if m["width"] == w and m["height"] == h), None)
        log("enableidd 返回 %s：%s" % (rc, out[:200]))
    if not target:
        log("找不到 %dx%d 虚拟显示器；请以管理员运行 install-driver.bat" % (w, h))
        return False
    rc = set_extend_topology()
    if rc:
        log("SetDisplayConfig(EXTEND) 失败，错误码 %d" % rc)
        return False
    log("桌面已设为扩展；目标屏 %s %dx%d @(%d,%d)" %
        (target["device"], target["width"], target["height"], target["x"], target["y"]))
    return True


def set_internal_topology():
    """拔线后把桌面切回单屏，避免右侧留一块空白的虚拟屏。返回 0 = 成功。"""
    user32 = ctypes.windll.user32
    user32.SetDisplayConfig.argtypes = [
        wintypes.UINT, ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p, wintypes.UINT
    ]
    user32.SetDisplayConfig.restype = ctypes.c_long
    return int(user32.SetDisplayConfig(0, None, 0, None,
                                       SDC_TOPOLOGY_INTERNAL | SDC_APPLY))


# ---------------------------------------------------------------- 设备发现
def serial_ports():
    try:
        from serial.tools import list_ports
        return list(list_ports.comports())
    except Exception as e:
        log("枚举串口失败：%s" % e)
        return []


# QDC1 HELLO 所需的最小 xxHash32（seed=0），内联实现，保持自包含
_P1, _P2, _P3, _P4, _P5 = 2654435761, 2246822519, 3266489917, 668265263, 374761393
_M = 0xFFFFFFFF


def _rotl(x, r):
    return ((x << r) | (x >> (32 - r))) & _M


def xxh32(data, seed=0):
    n, i = len(data), 0
    if n >= 16:
        v = [(seed + _P1 + _P2) & _M, (seed + _P2) & _M, seed & _M, (seed - _P1) & _M]
        while i <= n - 16:
            for k in range(4):
                lane = int.from_bytes(data[i:i + 4], "little")
                i += 4
                v[k] = (_rotl((v[k] + lane * _P2) & _M, 13) * _P1) & _M
        h = (_rotl(v[0], 1) + _rotl(v[1], 7) + _rotl(v[2], 12) + _rotl(v[3], 18)) & _M
    else:
        h = (seed + _P5) & _M
    h = (h + n) & _M
    while i <= n - 4:
        h = (h + int.from_bytes(data[i:i + 4], "little") * _P3) & _M
        h = (_rotl(h, 17) * _P4) & _M
        i += 4
    while i < n:
        h = (h + data[i] * _P5) & _M
        h = (_rotl(h, 11) * _P1) & _M
        i += 1
    h ^= h >> 15
    h = (h * _P2) & _M
    h ^= h >> 13
    h = (h * _P3) & _M
    h ^= h >> 16
    return h


def qdc1_hello(port_name):
    """发一次 QDC1 HELLO，确认是 QDisplay 固件的数据口。不依赖仓库任何模块。"""
    try:
        import serial
        s = serial.Serial(port_name, 115200, timeout=0.05, write_timeout=1.5)
    except Exception:
        return False
    try:
        s.dtr = False
        s.rts = False
        payload = b""
        h = struct.pack("<IBBHIIIII", 0x31434451, 1, 1, 0, 1, 0,
                        len(payload), 0, xxh32(payload))
        h += struct.pack("<I", xxh32(h))
        s.reset_input_buffer()
        s.write(h + payload)
        s.flush()
        t, buf = time.time(), b""
        while time.time() - t < 0.8:
            buf += s.read(128)
            while len(buf) >= 32 and len(buf) >= 32 + struct.unpack("<I", buf[16:20])[0]:
                need = 32 + struct.unpack("<I", buf[16:20])[0]
                hdr, body = buf[:32], buf[32:need]
                buf = buf[need:]
                if hdr[:4] != b"QDC1" or xxh32(hdr[:28]) != struct.unpack("<I", hdr[28:32])[0]:
                    continue
                st, rx, dec, draw, heap, detail = struct.unpack("<IIIIII", body[:24])
                return st == 0 and detail > 0
        return False
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def port_openable(port_name):
    try:
        import serial
        s = serial.Serial(port_name, 115200, timeout=0.1)
        s.close()
        return True
    except Exception:
        return False


def find_device():
    """返回 (port_name, by_identity)。先按 Quectel VID 找候选，再用 QDC1 HELLO 认出真正的数据口。"""
    ports = serial_ports()
    quectel = [p for p in ports
               if getattr(p, "vid", None) == 0x2C7C or "Quectel" in (getattr(p, "description", "") or "")]

    def rank(p):
        d = (getattr(p, "description", "") or "").lower()
        if "repl" in d:
            return 0
        if "mos" in d:
            return 1
        return 2

    for p in sorted(quectel, key=rank):
        if qdc1_hello(p.device):
            return p.device, True
    # 口被占用时 HELLO 打不开，但 REPL/MOS 口名仍可用来判断设备是否插着
    for p in sorted(quectel, key=rank):
        d = (getattr(p, "description", "") or "").lower()
        if "repl" in d or "mos" in d:
            return p.device, True
    for p in ports:
        if qdc1_hello(p.device):
            return p.device, False
    return None, False


def repo_process_pids():
    """找出仍在跑的其它 CS80 客户端进程（host.py / qdc1.exe），避免抢串口。"""
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "($_.CommandLine -like '*cs80*host.py*') -or "
        "($_.CommandLine -like '*cs80*qdc1.exe*') } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    rc, out = run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=15)
    if rc != 0:
        return []
    pids = []
    for line in out.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def stop_repo_host():
    pids = repo_process_pids()
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            log("已停止占用串口的其它客户端进程 PID=%d" % pid)
        except Exception as e:
            log("停止 PID=%d 失败：%s" % (pid, e))
    return bool(pids)


# ---------------------------------------------------------------- 推帧器
def ext_pids():
    """找出统一服务（cs80_sound.py）或旧推帧器（cs80_ext.exe）的进程。"""
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { "
        "(($_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe') "
        "-and $_.CommandLine -like '*cs80_sound.py*') -or "
        "($_.Name -eq 'cs80_ext.exe') } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    rc, out = run_quiet(["powershell", "-NoProfile", "-Command", ps], timeout=15)
    pids = []
    if rc == 0:
        for line in out.splitlines():
            if line.strip().isdigit():
                pids.append(int(line.strip()))
    return pids


def stop_ext():
    global CHILD
    pids = ext_pids()
    if CHILD is not None:
        pids.append(CHILD.pid)
    for pid in set(pids):
        try:
            os.kill(pid, signal.SIGTERM)
            log("已停止推帧器 PID=%d" % pid)
        except Exception:
            pass
    # 等进程真正退出再返回。Windows 下 SIGTERM 会直接 TerminateProcess，
    # 但句柄释放有时延；不等待的话快速重插会让新旧服务抢同一个 COM 口。
    child = CHILD
    if child is not None:
        try:
            child.wait(timeout=3.0)
        except Exception:
            pass
    deadline = time.time() + 2.0
    while time.time() < deadline and ext_pids():
        time.sleep(0.2)
    CHILD = None


def start_ext(cfg, port):
    global CHILD
    ensure_state_dir()
    logfile = os.path.join(STATE_DIR, "cs80_sound.log")
    if cfg.get("audio", True) and os.path.isfile(SERVICE) and os.path.isfile(PYW):
        args = [PYW, SERVICE, "--com", port, "--mode", str(cfg["mode"])]
        if int(cfg["fps"]) > 0:
            args += ["--fps", str(int(cfg["fps"]))]
        if int(cfg["monitor_index"]) >= 0:
            args += ["--monitor", str(int(cfg["monitor_index"]))]
        if cfg.get("audio_device"):
            args += ["--audio-device", str(cfg["audio_device"])]
        if int(cfg.get("volume") or 0) > 0:
            args += ["--volume", str(int(cfg["volume"]))]
        ds = int(cfg.get("diff_step", 4))
        if ds != 4:
            args += ["--diff-step", str(ds)]
        de = int(cfg.get("diff_full_every", 15))
        if de != 15:
            args += ["--diff-full-every", str(de)]
        ci = int(cfg.get("capture_idle_ms", 4))
        if ci != 4:
            args += ["--capture-idle-ms", str(ci)]
        ft = int(cfg.get("full_threshold", 200))
        if ft != 200:
            args += ["--full-threshold", str(ft)]
        lm = cfg.get("lz4_mode", "fast")
        if lm != "fast":
            args += ["--lz4-mode", str(lm)]
        bmb = int(cfg.get("batch_max_bytes", 0))
        if bmb != 0:
            args += ["--batch-max-bytes", str(bmb)]
        if not cfg.get("cursor", True):
            args += ["--no-cursor"]
        if not cfg.get("dither", True):
            args += ["--no-dither"]
        if not cfg.get("cython", True):
            args += ["--no-cython"]
        if not cfg.get("latency", True):
            args += ["--no-latency"]
        label = "统一服务（画面+音频）"
    else:
        if not os.path.isfile(EXT_EXE):
            log("缺少 cs80_sound.py / cs80_ext.exe")
            return False
        args = [EXT_EXE, "--com", port, "--mode", str(cfg["mode"])]
        if int(cfg["fps"]) > 0:
            args += ["--fps", str(int(cfg["fps"]))]
        if int(cfg["monitor_index"]) >= 0:
            args += ["--monitor", str(int(cfg["monitor_index"]))]
        logfile = os.path.join(STATE_DIR, "cs80_ext.log")
        label = "推帧器（仅画面）"
    out = open(logfile, "a", encoding="utf-8", errors="replace")
    CHILD = subprocess.Popen(
        args, cwd=HERE, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
        creationflags=CREATE_NO_WINDOW,
    )
    time.sleep(1.5)
    if CHILD.poll() is not None:
        log("%s启动即退出，返回码 %s（详见 %s）" % (label, CHILD.returncode, logfile))
        CHILD = None
        return False
    log("%s已启动 PID=%d，参数：%s" % (label, CHILD.pid, " ".join(args[1:])))
    return True


# ---------------------------------------------------------------- 主循环
def one_pass(cfg, state):
    running = bool(ext_pids() or (CHILD is not None and CHILD.poll() is None))
    by_identity = True
    if running and state.get("port"):
        # 推帧中：只按口名判断拔插，不再逐个 HELLO（口被推帧器占着，握手必然失败）
        present = any(p.device == state["port"] for p in serial_ports())
        port = state["port"] if present else None
    else:
        port, by_identity = find_device()
        if port and running:
            # 守护重启后 state 是空的；补记当前口，便于下次直接按口名判断拔线
            state["port"] = port

    if port and running and not state.get("topology_synced"):
        # 守护单独重启（服务仍在推帧）时 state 是空的。此时重新断言一次扩展拓扑，
        # 防止这期间被 Win+P / 休眠改成单屏后一直不恢复；不重启服务、不打断音频。
        rc = set_extend_topology()
        if rc:
            log("守护重启后重新断言扩展拓扑失败，错误码 %d" % rc)
        else:
            log("守护重启：已确认桌面为扩展拓扑")
        state["topology_synced"] = True

    if port and not running:
        log("检测到 CS80：%s（%s）" % (port, "VID/PID" if by_identity else "QDC1 握手"))
        if cfg.get("stop_repo_host", True) and not port_openable(port):
            stop_repo_host()
        deadline = time.time() + 10
        while time.time() < deadline and not port_openable(port):
            time.sleep(0.5)
        if not port_openable(port):
            log("%s 仍被占用，本次跳过（先退出官方上位机或其它 CS80 客户端）" % port)
            return
        time.sleep(float(cfg["settle_seconds"]))
        if ensure_virtual_display(cfg) and start_ext(cfg, port):
            state["running"] = True
            state["port"] = port
            state["topology_synced"] = True
    elif not port and running:
        log("CS80 已拔线，停止推帧")
        stop_ext()
        if cfg.get("restore_topology_on_unplug", True):
            rc = set_internal_topology()
            if rc:
                log("恢复单屏拓扑失败，错误码 %d（可用 --set restore_topology_on_unplug=false 关闭）" % rc)
            else:
                log("桌面已恢复为单屏")
        state["running"] = False
        state["port"] = None
    elif port and running and CHILD is not None and CHILD.poll() is not None:
        log("推帧器意外退出，准备重启")
        stop_ext()
        state["running"] = False

    # SIM 上网：由后台线程每 15s 检查一次，插卡自动拨号、拔卡自动断开、掉线自动重拨。
    # 失败只写日志，绝不影响显示/音频服务，也不阻塞拔插检测。
    if port and cfg.get("lte_enabled") and not _LTE["busy"] and time.time() >= _LTE["next"]:
        _LTE["busy"] = True
        threading.Thread(target=lte_worker, name="cs80-lte", daemon=True).start()

    # Wi-Fi / SIM 自动互补：普通权限守护，无需管理员/计划任务。与蜂窝拨号错开，避免抢资源。
    if (cfg.get("links_enabled") and not _LINKS["busy"] and time.time() >= _LINKS["next"]
            and not _LTE["busy"]):
        _LINKS["busy"] = True
        threading.Thread(target=links_worker, name="cs80-links", daemon=True).start()


def daemon(cfg):
    write_pid()
    log("便携屏守护启动：每 %.1fs 检测一次" % float(cfg["poll_seconds"]))
    state = {"running": False, "port": None, "topology_synced": False}
    try:
        while True:
            try:
                # 每轮重新读配置：--set lte_enabled=true 等改动无需重启守护即生效
                live = load_config()
                if live.get("enabled", True):
                    one_pass(live, state)
                time.sleep(float(live.get("poll_seconds", cfg["poll_seconds"])))
            except KeyboardInterrupt:
                break
            except Exception as e:
                log("检测循环异常：%s" % e)
                time.sleep(float(cfg["poll_seconds"]))
    finally:
        stop_ext()
        try:
            os.remove(PID_FILE)
        except Exception:
            pass
        log("便携屏守护退出")


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def write_pid():
    ensure_state_dir()
    old = ""
    try:
        with open(PID_FILE, "r", encoding="ascii") as f:
            old = f.read().strip()
    except FileNotFoundError:
        pass
    if old.isdigit() and int(old) != os.getpid() and pid_alive(int(old)):
        raise SystemExit("守护进程已在运行 PID=%s" % old)
    with open(PID_FILE, "w", encoding="ascii") as f:
        f.write(str(os.getpid()))


def status(cfg):
    # 链路协同状态（只读，来自 cs80_links.py 守护写入的 links_state.json）
    links_state = {}
    try:
        with open(os.path.join(STATE_DIR, "links_state.json"), "r", encoding="utf-8") as f:
            snap = json.load(f)
        links_state = {
            "mode": (snap.get("last") or {}).get("mode"),
            "prefer": (snap.get("last") or {}).get("prefer"),
            "wifi_net": ((snap.get("last") or {}).get("wifi") or {}).get("net"),
            "sim_net": ((snap.get("last") or {}).get("sim") or {}).get("net"),
            "sim_down": (snap.get("last") or {}).get("sim_down"),
            "alert": (snap.get("last") or {}).get("alert"),
            "update_time": snap.get("update_time"),
        }
    except Exception:
        pass
    print(json.dumps({
        "config": cfg,
        "config_file": CONFIG_FILE,
        "log_file": LOG_FILE,
        "device_port": find_device()[0],
        "monitors": monitors(),
        "ext_pids": ext_pids(),
        "startup_installed": os.path.isfile(STARTUP_FILE),
        "startup_file": STARTUP_FILE,
        "links": links_state,
    }, ensure_ascii=False, indent=2))


def install_startup(cfg):
    if not STARTUP_FILE:
        log("找不到启动目录，无法安装自启")
        return False
    pyw = os.path.join(HERE, "py", "pythonw.exe")
    if not os.path.isfile(pyw):
        pyw = sys.executable
    with open(STARTUP_FILE, "w", encoding="ascii", newline="\r\n") as f:
        f.write("@echo off\r\n")
        f.write('start "" /min "%s" "%s" --daemon\r\n' % (pyw, os.path.abspath(__file__)))
    cfg["enabled"] = True
    save_config(cfg)
    log("已安装开机自启：%s" % STARTUP_FILE)
    return True


def uninstall_startup():
    if os.path.isfile(STARTUP_FILE):
        os.remove(STARTUP_FILE)
        log("已移除开机自启")
    else:
        log("开机自启未安装")


def main():
    ap = argparse.ArgumentParser(description="CS80 插入后自动扩展 Windows 桌面")
    ap.add_argument("--daemon", action="store_true", help="常驻检测（默认）")
    ap.add_argument("--once", action="store_true", help="只检测一次")
    ap.add_argument("--status", action="store_true", help="打印当前状态")
    ap.add_argument("--install", action="store_true", help="安装登录自启")
    ap.add_argument("--uninstall", action="store_true", help="移除登录自启")
    ap.add_argument("--stop", action="store_true", help="停止推帧器")
    ap.add_argument("--quit", action="store_true", help="停止守护进程与推帧器")
    ap.add_argument("--set", nargs="+", default=[], metavar="KEY=VALUE", help="修改配置")
    args = ap.parse_args()

    cfg = load_config()
    dirty = False
    for item in args.set:
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        if k in DEFAULT_CONFIG:
            old = DEFAULT_CONFIG[k]
            if isinstance(old, bool):
                cfg[k] = v.lower() in ("1", "true", "yes", "on")
            elif isinstance(old, int):
                cfg[k] = int(v)
            elif isinstance(old, float):
                cfg[k] = float(v)
            else:
                cfg[k] = v
            dirty = True
    if dirty:
        save_config(cfg)
        if not any((args.status, args.install, args.uninstall, args.stop,
                    args.quit, args.once, args.daemon)):
            print("配置已更新：" + ", ".join(args.set))
            return 0

    if os.name != "nt":
        print("本程序只支持 Windows")
        return 1
    if not os.path.isfile(EXT_EXE):
        print("缺少 %s" % EXT_EXE)
        return 1

    if args.status:
        status(cfg)
        return 0
    if args.install:
        return 0 if install_startup(cfg) else 1
    if args.uninstall:
        uninstall_startup()
        return 0
    if args.stop:
        stop_ext()
        return 0
    if args.quit:
        try:
            with open(PID_FILE, "r", encoding="ascii") as f:
                pid = int(f.read().strip())
            os.kill(pid, signal.SIGTERM)
            log("已停止守护进程 PID=%d" % pid)
        except Exception:
            pass
        stop_ext()
        return 0
    if args.once:
        one_pass(cfg, {"running": False, "port": None})
        return 0
    daemon(cfg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
