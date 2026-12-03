#!/usr/bin/env python3
"""CS80 双链路协同：Wi-Fi 与 SIM 蜂窝互为补充（智能故障转移）。

Windows 客户端无法把 Wi-Fi 和 USB 蜂窝的带宽真正相加（无 MPTCP / 无异构网卡绑定）。
本脚本做的是更实用的"互为补充"：
  - 绑定各自源 IP 探测两条链路的真实公网连通性（能识别"Wi-Fi 假在线"）。
  - auto 模式：Wi-Fi 正常走 Wi-Fi（快）；Wi-Fi 假在线/掉线且 SIM 可用时自动把流量
    切到 SIM；Wi-Fi 恢复后自动切回。切换通过改接口跃点数实现。
  - wifi / sim 模式：强制指定优先链路，不做自动切换。

改路由跃点需要管理员权限。推荐用 links-install.bat（右键管理员运行一次）安装
"最高权限、登录自启"的计划任务来跑 --daemon，之后全自动、无 UAC 弹窗。

用法：
    py\\pythonw.exe cs80_links.py --daemon        # 常驻守护（计划任务里运行）
    py\\python.exe  cs80_links.py --once          # 探测并决策一次
    py\\python.exe  cs80_links.py --status        # 查看链路状态（只读，无需管理员）
    py\\python.exe  cs80_links.py --set mode=auto # auto | wifi | sim
    py\\python.exe  cs80_links.py --install-task  # 安装管理员自启计划任务（需管理员）
    py\\python.exe  cs80_links.py --uninstall-task
    py\\python.exe  cs80_links.py --quit          # 停止守护

配置 ~/.cs80_panel/links.json，状态 ~/.cs80_panel/links_state.json。
"""
import argparse
import ctypes
import json
import os
import re
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(os.path.expanduser("~"), ".cs80_panel")
CFG_FILE = os.path.join(STATE_DIR, "links.json")
STATE_FILE = os.path.join(STATE_DIR, "links_state.json")
LOG_FILE = os.path.join(STATE_DIR, "cs80_links.log")
PID_FILE = os.path.join(STATE_DIR, "cs80_links.pid")
TASK_NAME = "CS80 Link Balance"

DEFAULT_CFG = {
    "mode": "auto",
    "interval": 15,
    "fail_after": 3,
    "recover_after": 3,
    "sim_metric_boost": 5,
    "method": "auto",          # auto | wifi | metric
    "retry_seconds": 60,       # 占用 SIM 期间，每隔多久试探一次 Wi-Fi 是否恢复
}
PROBE_TARGETS = [("223.5.5.5", 53), ("114.114.114.114", 53), ("223.5.5.5", 443)]
CREATE_NO_WINDOW = 0x08000000


# ---------------------------------------------------------------- 基础工具
def ensure_state_dir():
    os.makedirs(STATE_DIR, exist_ok=True)


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        print(line)
    except Exception:
        pass
    try:
        ensure_state_dir()
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def note(state, msg):
    """同一状态每 5 分钟最多记一条，避免守护刷屏。"""
    now = time.time()
    if msg != state.get("_note") or now - state.get("_note_ts", 0) > 300:
        log(msg)
        state["_note"] = msg
        state["_note_ts"] = now


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CFG_FILE, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    except Exception as e:
        log("读取链路配置失败，用默认值：%s" % e)
    return cfg


def save_cfg(cfg):
    ensure_state_dir()
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    try:
        ensure_state_dir()
        tmp = dict(st)
        tmp.pop("_note", None)
        tmp.pop("_note_ts", None)
        tmp["update_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(tmp, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def ps(cmd, timeout=15):
    """跑 PowerShell，返回 stdout（mbcs 解码）。"""
    full = ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd]
    try:
        r = subprocess.run(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, creationflags=CREATE_NO_WINDOW)
        out = r.stdout.decode("mbcs", "replace") if r.stdout else ""
        return out.strip()
    except Exception as e:
        log("PowerShell 失败：%s" % e)
        return ""


# ---------------------------------------------------------------- 链路发现
def find_links():
    """返回 {'wifi': {...}, 'sim': {...}}，每项含 idx/ip/gateway/metric。"""
    links = {"wifi": None, "sim": None}
    out = ps(
        "Get-NetRoute -DestinationPrefix '0.0.0.0/0' | ForEach-Object { "
        "$i=$_.InterfaceIndex; $a=Get-NetAdapter -InterfaceIndex $i -ErrorAction SilentlyContinue; "
        "$ip=(Get-NetIPAddress -InterfaceIndex $i -AddressFamily IPv4 -ErrorAction SilentlyContinue "
        "| Select-Object -First 1 -ExpandProperty IPAddress); "
        "\"$i|$($a.InterfaceDescription)|$($_.NextHop)|$ip|$($_.InterfaceMetric)\" }"
    )
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) < 5:
            continue
        idx, desc, gw, ip, metric = parts[:5]
        if not idx.isdigit():
            continue
        d = desc.lower()
        item = {"idx": int(idx), "desc": desc, "gateway": gw,
                "ip": ip, "metric": int(metric) if metric.isdigit() else 0}
        if "quectel" in d:
            if links["sim"] is None or item["metric"] >= links["sim"]["metric"]:
                links["sim"] = item
        elif any(k in d for k in ("wireless", "wi-fi", "wifi", "802.11")):
            if links["wifi"] is None or item["metric"] >= links["wifi"]["metric"]:
                links["wifi"] = item
    return links


# ---------------------------------------------------------------- 连通探测
def probe(src_ip, timeout=1.5):
    """绑定源 IP 连公网，判断该链路是否真能出网。"""
    if not src_ip or src_ip.startswith("169.254."):
        return False, 0.0
    for host, port in PROBE_TARGETS:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        t0 = time.time()
        try:
            s.bind((src_ip, 0))
            s.settimeout(timeout)
            s.connect((host, port))
            return True, round((time.time() - t0) * 1000, 1)
        except OSError:
            pass
        finally:
            s.close()
    return False, 0.0


def health(links):
    """返回每条链路 {ip, net, rtt, gateway, gateway_ping}。"""
    result = {}
    for key, item in links.items():
        if not item:
            result[key] = {"ip": None, "net": False, "rtt": 0.0,
                           "gateway": None, "gateway_ping": False}
            continue
        ok, rtt = probe(item["ip"])
        gw_ok = False
        if item["gateway"]:
            gw_ok = probe_gateway(item["ip"], item["gateway"])
        result[key] = {"ip": item["ip"], "net": ok, "rtt": rtt,
                       "gateway": item["gateway"], "gateway_ping": gw_ok}
    return result


def sim_has_network(links=None, timeout=1.5):
    """轻量判断 SIM 蜂窝是否还有公网（只绑 SIM 源 IP 探测，不做全量检查）。"""
    links = links if links is not None else find_links()
    sim = links["sim"]
    if not sim:
        return False
    ip = sim.get("ip")
    if not ip or ip.startswith("169.254."):
        return False
    ok, _ = probe(ip, timeout=timeout)
    return ok


def probe_gateway(src_ip, gateway):
    """用 socket bind + ping -S 判断网关物理在线（区分假在线）。"""
    try:
        r = subprocess.run(["ping", "-n", "1", "-w", "800", "-S", src_ip, gateway],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=4, creationflags=CREATE_NO_WINDOW)
        txt = r.stdout.decode("mbcs", "replace")
        return "TTL=" in txt.upper() or "ttl=" in txt
    except Exception:
        return False


# ---------------------------------------------------------------- Wi-Fi 连接控制（普通权限可用）
def wifi_current_ssid():
    """读当前已连接的 Wi-Fi SSID（切换前记录，恢复时重连）。"""
    out = ps("netsh wlan show interfaces")
    for line in out.splitlines():
        if "SSID" in line and ":" in line:
            key, val = line.split(":", 1)
            if key.strip().upper() == "SSID":
                ssid = val.strip()
                if ssid and ssid.lower() != "off":
                    return ssid
    return None


def wifi_disconnect():
    out = ps("netsh wlan disconnect", timeout=20)
    return True, out[-160:] if out else "已断开 Wi-Fi"


def wifi_connect(ssid):
    if not ssid:
        return False, "没有可重连的 SSID"
    # SSID 可能含引号，做基本转义
    safe = ssid.replace('"', '\\"')
    out = ps('netsh wlan connect name="%s"' % safe, timeout=25)
    if "已成功" in out or "successfully" in out.lower() or "请求" in out and "完成" in out:
        return True, out[-160:]
    if "已经连接" in out or "already" in out.lower():
        return True, out[-160:]
    return False, out[-160:] if out else "连接无输出"


def switch_via_wifi(want, state, cfg):
    """用断开/重连 Wi-Fi 的方式切换默认路由（普通权限可执行）。

    切 SIM：断开 Wi-Fi → Windows 自动把默认路由落到 SIM。
    切 Wi-Fi：重连已记录的 SSID → Wi-Fi 跃点低，自动恢复优先。
    """
    if want == "sim":
        if state.get("wifi_off"):
            return True, "Wi-Fi 已断开，保持走 SIM"
        ssid = wifi_current_ssid()
        if ssid:
            state["wifi_ssid"] = ssid
        ok, info = wifi_disconnect()
        if ok:
            state["wifi_off"] = True
            state["wifi_probe_ts"] = time.time()
        return ok, "断开 Wi-Fi(%s)→走 SIM：%s" % (ssid or "?", info)
    if want == "wifi":
        ssid = state.get("wifi_ssid") or wifi_current_ssid()
        ok, info = wifi_connect(ssid)
        if ok:
            state["wifi_off"] = False
        return ok, "重连 Wi-Fi(%s)：%s" % (ssid or "?", info)
    return False, "未知目标 %s" % want


def maybe_probe_wifi(cfg, state, force=False, sim_down=False):
    """占用 SIM 期间短暂重连 Wi-Fi 探测是否恢复。

    force=True   忽略 retry_seconds（SIM 掉线时需立即兜底，不能等 60 秒）。
    sim_down=True 时即使 Wi-Fi 仍假在线也保持连接，不再断开——避免
                  SIM 与 Wi-Fi 双双不可用时彻底断网（Wi-Fi 连着还有恢复机会）。

    返回 (kind, 说明)：
      restored    - Wi-Fi 已恢复公网，保持连接（调用方切回 Wi-Fi）
      kept_for_sim - Wi-Fi 未恢复但 SIM 也无公网，保持 Wi-Fi 连接等待恢复
      still_down  - Wi-Fi 仍假在线、SIM 正常，已再次断开继续走 SIM
      probe_fail  - 重连动作本身失败
      None        - 未到探测时间
    """
    if not state.get("wifi_off"):
        return None
    retry = int(cfg.get("retry_seconds", 60))
    last = float(state.get("wifi_probe_ts", 0))
    if not force and time.time() - last < retry:
        return None
    state["wifi_probe_ts"] = time.time()
    ssid = state.get("wifi_ssid")
    ok, info = wifi_connect(ssid)
    if not ok:
        return "probe_fail", "Wi-Fi 试探重连失败：%s" % info
    time.sleep(2)  # 等路由表收敛
    links2 = find_links()
    w = links2["wifi"]
    wifi_ok, _ = probe(w["ip"]) if w else (False, 0.0)
    if wifi_ok:
        state["wifi_off"] = False
        return "restored", "Wi-Fi 已恢复公网，保持连接并切回 Wi-Fi"
    if sim_down:
        # SIM 也没网：宁可留着假在线的 Wi-Fi 等恢复，也不要两条都断
        state["wifi_off"] = False
        return "kept_for_sim", "SIM 与 Wi-Fi 均无公网，保持 Wi-Fi 连接等待恢复（%s）" % info
    wifi_disconnect()
    return "still_down", "Wi-Fi 仍无公网，保持走 SIM（%s）" % info


# ---------------------------------------------------------------- 路由切换
def set_metric(idx, metric):
    """改接口跃点数（需管理员）。返回 (ok, 说明)。"""
    cmd = ("Set-NetIPInterface -InterfaceIndex %d -AddressFamily IPv4 "
           "-AutomaticMetric Disabled -InterfaceMetric %d -ErrorAction Stop; "
           "'OK'" % (idx, metric))
    out = ps(cmd, timeout=20)
    if "OK" in out:
        return True, "跃点=%d" % metric
    return False, out[-160:] if out else "无输出（可能非管理员）"


def current_prefer(links):
    """根据当前默认路由跃点判断谁在优先（跃点小的优先）。"""
    w = links["wifi"]
    s = links["sim"]
    if not w and not s:
        return "none"
    if not w:
        return "sim"
    if not s:
        return "wifi"
    return "wifi" if w["metric"] <= s["metric"] else "sim"


def apply_prefer(want, links, cfg, state):
    """把默认路由切到指定链路。返回 (ok, 说明)。"""
    w = links["wifi"]
    s = links["sim"]
    if want == "wifi":
        if w and s and w["metric"] <= s["metric"]:
            return True, "已是 Wi-Fi 优先"
        if not w:
            return False, "未发现 Wi-Fi 默认路由"
        ok, info = set_metric(w["idx"], 1)
        if ok and s:
            set_metric(s["idx"], 55)
        return ok, "切到 Wi-Fi：%s" % info
    if want == "sim":
        boost = int(cfg.get("sim_metric_boost", 5))
        if s and w and s["metric"] <= w["metric"]:
            return True, "已是 SIM 优先"
        if not s:
            return False, "未发现 SIM 默认路由（检查蜂窝拨号）"
        ok, info = set_metric(s["idx"], boost)
        if ok and w:
            set_metric(w["idx"], 55)
        return ok, "切到 SIM：%s" % info
    return False, "未知目标 %s" % want


def apply_switch(want, links, cfg, state):
    """按配置选择切换方式。

    auto：管理员用改跃点（不动 Wi-Fi 连接，最优）；非管理员用断连/重连 Wi-Fi。
    """
    method = cfg.get("method", "auto")
    if method == "auto":
        method = "metric" if is_admin() else "wifi"
    if method == "wifi":
        return switch_via_wifi(want, state, cfg)
    return apply_prefer(want, links, cfg, state)


def decide(cfg, links, h, counters, immediate=False):
    """auto 模式决策：返回 ('wifi'|'sim'|None, 原因)。

    immediate=True 时（手动 --once）直接用本次探测结果，不做连续 N 次防抖。
    """
    mode = cfg.get("mode", "auto")
    if mode == "wifi":
        return "wifi", "策略：强制 Wi-Fi"
    if mode == "sim":
        # 强制 SIM 但没信号时也不能干等断网，临时回退 Wi-Fi 保底
        if not h["sim"]["net"]:
            return "wifi", "强制 SIM 但 SIM 无信号，临时回退 Wi-Fi 保底"
        return "sim", "策略：强制 SIM"

    fail_after = int(cfg.get("fail_after", 3))
    recover_after = int(cfg.get("recover_after", 3))
    if immediate:
        fail_after = recover_after = 1
    for key in ("wifi", "sim"):
        c = counters.setdefault(key, {"fail": 0, "ok": 0})
        if h[key]["net"]:
            c["ok"] = max(fail_after, recover_after)
            c["fail"] = 0
        else:
            c["fail"] = max(fail_after, recover_after)
            c["ok"] = 0

    w = h["wifi"]
    s = h["sim"]
    cur = current_prefer(links)
    w_down = counters["wifi"]["fail"] >= fail_after
    w_up = counters["wifi"]["ok"] >= recover_after
    s_ok = counters["sim"]["ok"] >= recover_after
    s_down = counters["sim"]["fail"] >= fail_after

    # SIM 掉信号/无公网时绝不能停在 SIM 上干等——优先回退 Wi-Fi。
    if s_down and cur == "sim":
        return "wifi", "SIM 无信号/无公网，回退 Wi-Fi"
    if w_down and s_ok:
        if cur == "sim":
            return None, "Wi-Fi 假在线/掉线，已走 SIM"
        return "sim", "Wi-Fi 不通且 SIM 可用，切到 SIM"
    if w_up:
        if cur == "wifi":
            return None, "Wi-Fi 正常，继续走 Wi-Fi"
        return "wifi", "Wi-Fi 已恢复，切回 Wi-Fi"
    if not s_ok and not w["net"]:
        return None, "两条链路都暂不可用，保持当前路由"
    return None, "观察中"


# ---------------------------------------------------------------- 动作
def do_once(cfg, apply_changes=True, immediate=False):
    state = load_state()
    counters = state.setdefault("_counters", {"wifi": {"fail": 0, "ok": 0},
                                              "sim": {"fail": 0, "ok": 0}})

    method = cfg.get("method", "auto")
    eff_method = method if method != "auto" else ("metric" if is_admin() else "wifi")

    # 先用轻量探测判断 SIM 是否掉信号（只看 SIM 是否有公网，不与 Wi-Fi 全量探测混淆）
    links0 = find_links()
    sim_down = not sim_has_network(links0)

    # 占用 SIM 期间：定期试探 Wi-Fi；SIM 掉线时立即兜底，不等 retry_seconds。
    probe = None
    if apply_changes and eff_method == "wifi" and state.get("wifi_off"):
        probe = maybe_probe_wifi(cfg, state, force=sim_down, sim_down=sim_down)
        if probe:
            note(state, "Wi-Fi 试探：%s" % probe[1])

    links = find_links()
    h = health(links)
    # 试探可能改变了连接和路由，重新判定 SIM 状态
    sim_down = not h["sim"]["net"]
    wifi_ok = h["wifi"]["net"]
    want, reason = decide(cfg, links, h, counters, immediate=immediate)
    cur = current_prefer(links)

    # 探测刚恢复 Wi-Fi：强制切回（否则 health 可能因路由未收敛误判）
    if probe and probe[0] == "restored":
        want, reason = "wifi", "Wi-Fi 试探恢复，切回"
        counters["wifi"]["ok"] = int(cfg.get("recover_after", 3))
        counters["wifi"]["fail"] = 0

    # ---- SIM 无信号兜底：无论 auto 还是强制 sim，都不停在断网的 SIM 上 ----
    alert = None
    if sim_down and (cur == "sim" or want == "sim"):
        if wifi_ok:
            want, reason = "wifi", "SIM 无信号/无公网，回退 Wi-Fi"
            alert = reason
        elif state.get("wifi_off"):
            # Wi-Fi 还断着（试探未成功）：强制重连，哪怕它只是假在线也比没有强
            ok, info = wifi_connect(state.get("wifi_ssid") or wifi_current_ssid())
            if ok:
                state["wifi_off"] = False
                want, reason = None, "SIM 无信号，已重连 Wi-Fi 兜底（%s）" % info
                alert = reason
            else:
                want, reason = None, "SIM 无信号且 Wi-Fi 重连失败：%s" % info
                alert = reason
        else:
            want, reason = None, "SIM 与 Wi-Fi 均无公网，保持 Wi-Fi 连接等待恢复"
            alert = reason
        if alert:
            note(state, "链路告警：" + alert)

    applied = None
    # 已在目标链路时不重复切换（否则强制 sim 模式下每轮都会重连一次 Wi-Fi）
    if want and apply_changes and cur != want:
        ok, info = apply_switch(want, links, cfg, state)
        applied = {"want": want, "ok": ok, "info": info, "method": eff_method}
        if ok and not (probe and probe[0] == "still_down"):
            note(state, "链路切换：%s → %s（%s）" % (cur, want, reason))
        elif not ok:
            note(state, "链路切换失败：%s（%s）" % (info, eff_method))
    result = {
        "mode": cfg.get("mode", "auto"),
        "admin": is_admin(),
        "method": eff_method,
        "prefer": cur,
        "want": want,
        "reason": reason,
        "applied": applied,
        "sim_down": bool(sim_down),
        "alert": alert,
        "wifi_off": bool(state.get("wifi_off")),
        "wifi": h["wifi"],
        "sim": h["sim"],
    }
    state["last"] = result
    save_state(state)
    return result


def status(cfg):
    st = load_state()
    links = find_links()
    out = {
        "mode": cfg.get("mode", "auto"),
        "config_file": CFG_FILE,
        "admin": is_admin(),
        "prefer_now": current_prefer(links),
        "links": {
            "wifi": {"idx": links["wifi"]["idx"], "ip": links["wifi"]["ip"],
                     "metric": links["wifi"]["metric"]} if links["wifi"] else None,
            "sim": {"idx": links["sim"]["idx"], "ip": links["sim"]["ip"],
                    "metric": links["sim"]["metric"]} if links["sim"] else None,
        },
        "last_probe": st.get("last"),
        "update_time": st.get("update_time"),
        "note": "已集成在 auto_extend 守护（免 UAC），无需计划任务",
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))


def daemon(cfg):
    write_pid()
    log("链路协同守护启动：模式=%s 间隔=%ss 管理员=%s"
        % (cfg.get("mode"), cfg.get("interval"), is_admin()))
    try:
        while True:
            live = load_cfg()
            if live.get("mode") == "quit":
                log("收到停止指令，退出")
                break
            try:
                do_once(live, apply_changes=True)
            except Exception as e:
                log("探测异常：%s" % e)
            time.sleep(int(live.get("interval", 15)))
    finally:
        try:
            os.remove(PID_FILE)
        except Exception:
            pass


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def write_pid():
    ensure_state_dir()
    try:
        with open(PID_FILE, "r", encoding="ascii") as f:
            old = int(f.read().strip())
        if old != os.getpid() and pid_alive(old):
            raise SystemExit("链路守护已在运行 PID=%d" % old)
    except (FileNotFoundError, ValueError):
        pass
    with open(PID_FILE, "w", encoding="ascii") as f:
        f.write(str(os.getpid()))


def quit_daemon():
    try:
        with open(PID_FILE, "r", encoding="ascii") as f:
            pid = int(f.read().strip())
        if pid_alive(pid):
            ps("Stop-Process -Id %d -Force" % pid)
            log("已停止链路守护 PID=%d" % pid)
        else:
            log("链路守护未运行")
    except Exception:
        log("链路守护未运行")


def schtasks(args, timeout=30):
    """直接调用 schtasks（不经 PowerShell），用参数列表避免引号转义问题。"""
    try:
        r = subprocess.run(["schtasks"] + list(args), stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
        out = r.stdout.decode("mbcs", "replace") if r.stdout else ""
        return r.returncode, out.strip()
    except FileNotFoundError:
        return 1, "找不到 schtasks.exe"
    except Exception as e:
        return 1, str(e)


def task_installed():
    rc, out = schtasks(["/query", "/tn", TASK_NAME])
    return rc == 0 and TASK_NAME in out


def install_task():
    if not is_admin():
        log("安装计划任务需要管理员：请右键 links-install.bat 选“以管理员身份运行”")
        return False
    bat = os.path.join(HERE, "links-daemon.bat")
    if not os.path.isfile(bat):
        log("缺少 %s" % bat)
        return False
    # /tr 的值本身要带引号（指向含空格路径的 bat）；用参数列表传递，无需手工转义
    rc, out = schtasks(["/create", "/tn", TASK_NAME, "/tr", '"%s"' % bat,
                        "/sc", "onlogon", "/rl", "highest", "/f"])
    log("安装计划任务：%s" % (out or ("完成 rc=%d" % rc)))
    if rc != 0:
        return False
    rc2, out2 = schtasks(["/run", "/tn", TASK_NAME])
    log("启动守护：%s" % (out2 or ("完成 rc=%d" % rc2)))
    return True


def uninstall_task():
    if task_installed():
        rc, out = schtasks(["/delete", "/tn", TASK_NAME, "/f"])
        log("卸载计划任务：%s" % (out or ("完成 rc=%d" % rc)))
    quit_daemon()


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description="CS80 Wi-Fi / SIM 双链路协同")
    ap.add_argument("--daemon", action="store_true", help="常驻守护")
    ap.add_argument("--once", action="store_true", help="立即探测并决策一次（跳过防抖，手动用）")
    ap.add_argument("--check", action="store_true", help="带防抖探测一次（供守护循环调用）")
    ap.add_argument("--status", action="store_true", help="查看状态（只读）")
    ap.add_argument("--set", action="append", default=[], metavar="K=V", help="设置配置")
    ap.add_argument("--install-task", action="store_true", help="安装管理员自启计划任务")
    ap.add_argument("--uninstall-task", action="store_true", help="卸载计划任务")
    ap.add_argument("--quit", action="store_true", help="停止守护")
    args = ap.parse_args()

    cfg = load_cfg()
    changed = False
    for kv in args.set:
        if "=" in kv:
            k, v = kv.split("=", 1)
            if k in DEFAULT_CFG:
                if isinstance(DEFAULT_CFG[k], bool):
                    cfg[k] = v.lower() in ("1", "true", "yes", "on")
                elif isinstance(DEFAULT_CFG[k], int):
                    try:
                        cfg[k] = int(v)
                    except ValueError:
                        continue
                else:
                    cfg[k] = v
                changed = True
    if changed:
        save_cfg(cfg)
        log("配置已更新：%s" % json.dumps(cfg, ensure_ascii=False))

    if args.install_task:
        install_task()
    elif args.uninstall_task:
        uninstall_task()
    elif args.quit:
        quit_daemon()
    elif args.status:
        status(cfg)
    elif args.once:
        print(json.dumps(do_once(cfg, apply_changes=True, immediate=True), ensure_ascii=False, indent=2))
    elif args.check:
        print(json.dumps(do_once(cfg, apply_changes=True, immediate=False), ensure_ascii=False, indent=2))
    elif args.daemon or True:
        daemon(cfg)


if __name__ == "__main__":
    main()
