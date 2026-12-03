#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DDA 抓帧最小验证（CS80）。

用 DXGI Desktop Duplication 枚举所有输出并抓帧，统计真实刷新帧率与抓帧耗时；
同时可选对比 mss/GDI BitBlt 在同一块 CS80 虚拟屏上的表现。

用法：
    C:\\cs80b\\py\\python.exe C:\\cs80b\\dda_probe.py
    C:\\cs80b\\py\\python.exe C:\\cs80b\\dda_probe.py --output 1 --seconds 5 --compare-gdi
    C:\\cs80b\\py\\python.exe C:\\cs80b\\dda_probe.py --list

说明：
  - --output 1 通常就是 800x1280 的 CS80 虚拟屏；用 --list 确认。
  - 若桌面完全静止，DDA 不会产生新帧；此时可加 --move-cursor 让鼠标在目标屏内微动。
  - 只依赖 vendor/ 里已有的 dxcam / numpy / comtypes / mss，不改动现有服务。
"""
import argparse
import ctypes
import json
import os
import statistics
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "vendor"))

import dxcam


def pct(values, p):
    if not values:
        return None
    s = sorted(values)
    i = min(len(s) - 1, int(round((len(s) - 1) * p / 100.0)))
    return s[i]


def stats(values):
    if not values:
        return None
    return {
        "n": len(values),
        "min": round(min(values), 3),
        "avg": round(statistics.fmean(values), 3),
        "p50": round(pct(values, 50), 3),
        "p95": round(pct(values, 95), 3),
        "max": round(max(values), 3),
    }


def cursor_pump(rect, stop):
    """在目标屏内微小移动鼠标，制造 DWM 合成帧（可选）。"""
    x0 = rect[0] + (rect[2] - rect[0]) // 2
    y0 = rect[1] + (rect[3] - rect[1]) // 2
    dx, dy = 0, 0
    u = ctypes.windll.user32
    while not stop.is_set():
        dx = 24 if dx <= 0 else -24
        dy = 16 if dy <= 0 else -16
        u.SetCursorPos(x0 + dx, y0 + dy)
        stop.wait(0.016)


def probe_dda(output_idx, seconds, warmup, device_idx, color, move_cursor, rect):
    cam = dxcam.create(
        device_idx=device_idx,
        output_idx=output_idx,
        output_color=color,
        processor_backend="numpy",
        max_buffer_len=16,
    )
    stop = threading.Event()
    t_cursor = None
    if move_cursor:
        t_cursor = threading.Thread(target=cursor_pump, args=(rect, stop), daemon=True)
        t_cursor.start()

    try:
        for _ in range(warmup):
            cam.grab()
            time.sleep(0.005)

        intervals = []
        grab_costs = []
        frames = 0
        shape = None
        t0 = time.perf_counter()
        end = t0 + seconds
        last = None
        while time.perf_counter() < end:
            g0 = time.perf_counter()
            frame = cam.grab()
            g1 = time.perf_counter()
            if frame is None:
                time.sleep(0.0002)
                continue
            if shape is None:
                shape = list(frame.shape)
            grab_costs.append((g1 - g0) * 1000.0)
            if last is not None:
                intervals.append((g1 - last) * 1000.0)
            last = g1
            frames += 1
        elapsed = time.perf_counter() - t0
        result = {
            "api": "DDA (dxcam/desktop duplication)",
            "output_idx": output_idx,
            "size": [cam.width, cam.height],
            "frame_shape": shape,
            "seconds": round(elapsed, 3),
            "frames": frames,
            "fps": round(frames / elapsed, 2) if elapsed else 0,
            "grab_cost_ms": stats(grab_costs),
            "frame_interval_ms": stats(intervals),
        }
        return result
    finally:
        stop.set()
        if t_cursor:
            t_cursor.join(timeout=0.5)
        cam.release()


def probe_gdi(mon, seconds, warmup):
    import mss
    with mss.mss() as sct:
        for _ in range(warmup):
            sct.grab(mon)
        intervals = []
        grab_costs = []
        frames = 0
        t0 = time.perf_counter()
        end = t0 + seconds
        last = None
        while time.perf_counter() < end:
            g0 = time.perf_counter()
            sct.grab(mon)
            g1 = time.perf_counter()
            grab_costs.append((g1 - g0) * 1000.0)
            if last is not None:
                intervals.append((g1 - last) * 1000.0)
            last = g1
            frames += 1
        elapsed = time.perf_counter() - t0
        return {
            "api": "mss/GDI BitBlt",
            "region": {k: mon[k] for k in ("left", "top", "width", "height")},
            "seconds": round(elapsed, 3),
            "frames": frames,
            "fps": round(frames / elapsed, 2) if elapsed else 0,
            "grab_cost_ms": stats(grab_costs),
            "frame_interval_ms": stats(intervals),
        }


def main():
    ap = argparse.ArgumentParser(description="DDA 抓帧最小验证")
    ap.add_argument("--seconds", type=float, default=3.0, help="每个输出测量时长")
    ap.add_argument("--warmup", type=int, default=10, help="预热帧数")
    ap.add_argument("--output", type=int, action="append", default=None,
                    help="只测指定 output（可重复），默认全部")
    ap.add_argument("--device", type=int, default=0, help="DXGI 设备索引")
    ap.add_argument("--color", default="BGR", choices=["RGB", "BGR"], help="输出像素序")
    ap.add_argument("--move-cursor", action="store_true", help="测量时微动鼠标制造新帧")
    ap.add_argument("--compare-gdi", action="store_true", help="同时对比 mss/GDI BitBlt")
    ap.add_argument("--list", action="store_true", help="只列出 DXGI 输出")
    args = ap.parse_args()

    print("== DXGI outputs ==")
    print(dxcam.output_info().strip())
    print(dxcam.device_info().strip())
    meta = dxcam.get_output_metadata()
    print("metadata keys:", list(meta.keys()))
    if args.list:
        return

    import mss
    with mss.mss() as sct:
        mss_monitors = list(sct.monitors[1:])

    n_outputs = len([line for line in dxcam.output_info().splitlines() if line.strip()])
    outputs = args.output if args.output else list(range(n_outputs))
    report = []
    for idx in outputs:
        print("\n== probing output %d ==" % idx)
        try:
            mon = mss_monitors[idx]
            rect = (mon["left"], mon["top"], mon["left"] + mon["width"],
                    mon["top"] + mon["height"])
            r = probe_dda(idx, args.seconds, args.warmup, args.device,
                          args.color, args.move_cursor, rect)
            report.append(r)
            print(json.dumps(r, ensure_ascii=False, indent=2))
        except Exception as e:
            r = {"output_idx": idx, "error": "%s: %s" % (type(e).__name__, e)}
            report.append(r)
            print(json.dumps(r, ensure_ascii=False, indent=2))
            continue

        if args.compare_gdi:
            try:
                g = probe_gdi(mss_monitors[idx], args.seconds, args.warmup)
                report.append(g)
                print(json.dumps(g, ensure_ascii=False, indent=2))
            except Exception as e:
                print("GDI compare failed:", repr(e))

    print("\n== summary ==")
    for r in report:
        if "error" in r:
            print("output %s: ERROR %s" % (r.get("output_idx"), r["error"]))
        else:
            print("%-28s out=%s size=%s fps=%s grab_avg=%sms" % (
                r["api"], r.get("output_idx", "-"), r.get("size", r.get("region")),
                r["fps"], r["grab_cost_ms"]["avg"]))


if __name__ == "__main__":
    main()
