#!/usr/bin/env python3
"""CS80 蜂窝上网：通过板载 Quectel EC600U 的 SIM 卡 + USB ECM 网卡让 PC 上网。

硬件路径：
    SIM -> EC600U-CN -> USB if0/if1 (CDC ECM) -> Windows "Quectel ECM Adapter"
控制路径：
    Quectel USB AT Port (COMx) -> AT+CPIN? / AT+CEREG? / AT+QNETDEVCTL=1,1,1

用法：
    py\\python.exe cs80_lte.py --status
    py\\python.exe cs80_lte.py --up --apn cmnet
    py\\python.exe cs80_lte.py --down
    py\\python.exe cs80_lte.py --set apn=cmnet

配置保存在 ~/.cs80_panel/lte.json。--apn 留空表示不写 APN（公网卡通常可自动获取）。
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import time

try:
    import serial
    import serial.tools.list_ports as list_ports
except Exception as e:  # pragma: no cover
    print("缺少 pyserial：%s" % e)
    raise

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(os.path.expanduser("~"), ".cs80_panel")
CFG_FILE = os.path.join(STATE_DIR, "lte.json")
STATE_FILE = os.path.join(STATE_DIR, "lte_state.json")
DEFAULT_CFG = {"apn": "", "pin": "", "wait": 25}

AT_OK = "OK"
AT_ERROR = "ERROR"


# ---------------------------------------------------------------- 配置
def ensure_state_dir():
    os.makedirs(STATE_DIR, exist_ok=True)


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CFG_FILE, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    except Exception as e:
        log("读取 LTE 配置失败，使用默认值：%s" % e)
    return cfg


def save_cfg(cfg):
    ensure_state_dir()
    with open(CFG_FILE, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def save_state(st):
    """守护每轮拨号后缓存结果，供 COM16 被占用时手动查询回退。"""
    if not isinstance(st, dict) or "error" in st and not st.get("sim"):
        return
    try:
        ensure_state_dir()
        cached = dict(st)
        cached["cache_time"] = time.time()
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(cached, f, ensure_ascii=False)
    except Exception:
        pass


def load_state(max_age=120):
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            st = json.load(f)
        if time.time() - float(st.get("cache_time", 0)) <= max_age:
            return st
    except Exception:
        pass
    return None


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        print(line)
    except Exception:
        pass
    try:
        ensure_state_dir()
        with open(os.path.join(STATE_DIR, "cs80_lte.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ---------------------------------------------------------------- AT 口
def find_at_port():
    """找 Quectel USB AT Port；返回 COMx 或 None。"""
    for p in list_ports.comports():
        desc = p.description or ""
        if "Quectel" in desc and "AT Port" in desc:
            return p.device
    for p in list_ports.comports():
        desc = p.description or ""
        if "Quectel" in desc and "AT" in desc:
            return p.device
    return None


class At:
    def __init__(self, port, timeout=2.0, retries=6, retry_delay=0.5):
        # 守护的自动拨号子进程也会短暂打开 COM16；手动查询时重试而不是直接报错。
        last = None
        for i in range(retries):
            try:
                self.ser = serial.Serial(port, 115200, timeout=timeout)
                self.ser.reset_input_buffer()
                return
            except Exception as e:
                last = e
                if i < retries - 1:
                    time.sleep(retry_delay)
        raise last

    def cmd(self, command, timeout=None):
        """发一条 AT 命令，返回完整文本（含回显与 OK/ERROR）。"""
        old = self.ser.timeout
        if timeout is not None:
            self.ser.timeout = timeout
        self.ser.reset_input_buffer()
        self.ser.write((command + "\r\n").encode("utf-8"))
        buf = b""
        end = time.time() + (timeout or old or 2.0) + 0.5
        while time.time() < end:
            if self.ser.in_waiting:
                buf += self.ser.read(self.ser.in_waiting)
                text = buf.decode("utf-8", "replace")
                if ("OK" in text or "ERROR" in text) and command.strip() not in text[-len(command):]:
                    break
            time.sleep(0.03)
        self.ser.timeout = old
        return buf.decode("utf-8", "replace")

    def value(self, command, prefix):
        """取 AT 回包里 prefix 后面的内容；失败返回 None。"""
        raw = self.cmd(command)
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith(prefix):
                return line[len(prefix):].strip()
        if "CME ERROR" in raw or AT_ERROR in raw:
            return None
        return None

    def ok(self, command):
        raw = self.cmd(command)
        return re.search(r"(?m)^OK\r?$", raw) is not None

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass


def cpin_state(at):
    v = at.value("AT+CPIN?", "+CPIN:")
    if v:
        return v
    raw = at.cmd("AT+CPIN?")
    m = re.search(r"CME ERROR:\s*(\d+)", raw)
    if m:
        return "CME_ERROR_%s" % m.group(1)
    return "UNKNOWN"


def sim_ready(state):
    return str(state).upper().startswith("READY")


def registered(state):
    """兼容完整回包 `+CEREG: 0,1` 与 value() 剥离后的 `0,1`。"""
    if not state:
        return False
    m = re.search(r"(?:CEREG:\s*)?\d+,(\d+)", state)
    return bool(m and m.group(1) in ("1", "5"))


def netdev_active(state):
    """兼容完整回包 `+QNETDEVCTL: 1,1,1` 与剥离后的 `1,1,1`。"""
    if not state:
        return False
    m = re.search(r"(?:QNETDEVCTL:\s*)?(\d+)", state)
    return bool(m and m.group(1) != "0")


def nat_cid(at):
    """返回 NAT 已启用的 PDP CID；0 表示未启用（此时 ECM 只有内网 IP，不转发）。"""
    v = at.value('AT+QCFG="nat/cid"', "+QCFG:")
    m = re.search(r"(?:0x)?([0-9A-Fa-f]+)\s*$", v or "")
    return int(m.group(1), 16) if m else 0


def pdp_active(at, cid=1):
    v = at.value("AT+CGACT?", "+CGACT:")
    return bool(re.search(r"(?m)^%d,1$" % cid, v or ""))


def wait_at_port(timeout=45):
    """模组重启后 AT 口会短暂消失，等待它回来。"""
    end = time.time() + timeout
    last = None
    while time.time() < end:
        port = find_at_port()
        if port:
            try:
                return At(port)
            except Exception as e:
                last = e
        time.sleep(1)
    raise RuntimeError("模组重启后 AT 口未恢复：%s" % last)


# ---------------------------------------------------------------- Windows ECM 网卡
def _ps(command):
    """运行 PowerShell，按 Windows ANSI 解码（网卡名可能是中文）。"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12,
        )
        out = r.stdout.decode("mbcs", "replace") if r.stdout else ""
        err = r.stderr.decode("mbcs", "replace") if r.stderr else ""
        return out.strip(), err.strip()
    except Exception as e:
        return "", str(e)


def adapter():
    """返回 Quectel ECM 网卡的 (name, index)；找不到返回 (None, None)。"""
    cmd = ("Get-NetAdapter | Where-Object { $_.InterfaceDescription -like '*Quectel ECM*' } "
           "| ForEach-Object { \"$($_.InterfaceIndex)|$($_.Name)\" }")
    for _ in range(3):
        out, _ = _ps(cmd)
        for line in out.splitlines():
            line = line.strip()
            if "|" in line:
                idx, name = line.split("|", 1)
                if idx.strip().isdigit():
                    return name.strip(), int(idx.strip())
        time.sleep(0.3)
    return None, None


def adapter_ip(index=None):
    if index is None:
        _, index = adapter()
    if index is None:
        return None
    # Get-NetIPConfiguration 偶发返回空；改用 Get-NetIPAddress 并重试几次。
    cmd = ("Get-NetIPAddress -InterfaceIndex %d -AddressFamily IPv4 | "
           "ForEach-Object { $_.IPAddress }" % index)
    for _ in range(3):
        out, _ = _ps(cmd)
        for line in out.splitlines():
            ip = line.strip()
            if re.match(r"^\d+\.\d+\.\d+\.\d+$", ip):
                return ip
        time.sleep(0.3)
    return None


def usable_ip(ip):
    return bool(ip) and not ip.startswith("169.254.")


def internet_ok(timeout=1.5, source_ip=None):
    """用短 TCP 连接判断蜂窝网卡是否真能出公网。

    必须绑定 ECM 网卡的 IP；否则 Wi-Fi 同时在线时探测会从 Wi-Fi 出去，造成假成功。
    """
    for host, port in (("223.5.5.5", 53), ("114.114.114.114", 53),
                       ("223.5.5.5", 443), ("www.baidu.com", 443)):
        s = None
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if source_ip:
                s.bind((source_ip, 0))
            s.settimeout(timeout)
            s.connect((host, port))
            return True
        except OSError:
            pass
        finally:
            if s is not None:
                s.close()
    return False


def renew(name):
    if not name:
        return "无网卡可续租"
    try:
        r = subprocess.run(["ipconfig", "/renew", name],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=18)
        out = r.stdout.decode("mbcs", "replace") if r.stdout else ""
        return out.strip().splitlines()[-1] if out.strip() else "ipconfig /renew 完成"
    except Exception as e:
        return "ipconfig /renew 失败：%s" % e


def prefer_adapter(index, metric=5):
    """让蜂窝默认路由优先于 Wi-Fi，否则 Windows 仍会从 Wi-Fi 出去。"""
    if index is None:
        return
    _ps("Set-NetIPInterface -InterfaceIndex %d -AddressFamily IPv4 "
        "-InterfaceMetric %d" % (index, metric))


# ---------------------------------------------------------------- 动作
def probe(at=None):
    own = at is None
    port = find_at_port()
    if not port:
        cached = load_state() if own else None
        if cached:
            return dict(cached, stale=True,
                        error="找不到 AT 口，SIM 状态来自缓存；网络状态为实时查询")
        return {"error": "找不到 Quectel USB AT Port"}
    try:
        at = at or At(port)
    except Exception as e:
        if own:
            cached = load_state()
            if cached:
                cached = dict(cached)
                cached["stale"] = True
                cached["adapter"] = adapter()[0]
                cached["ip"] = adapter_ip()
                cached["ip_ok"] = usable_ip(cached["ip"])
                cached["internet"] = internet_ok(source_ip=cached["ip"]) if cached["ip_ok"] else False
                cached["ok"] = bool(cached["ip_ok"] and cached["internet"])
                cached["error"] = "COM16 正被占用，SIM 状态来自缓存；网络状态为实时查询"
                return cached
        return {"error": "无法打开 %s：%s" % (port, e)}
    try:
        result = {
            "port": port,
            "sim": cpin_state(at),
            "ccid": at.value("AT+CCID", "+CCID:"),
            "csq": at.value("AT+CSQ", "+CSQ:"),
            "creg": at.value("AT+CEREG?", "+CEREG:"),
            "attach": at.value("AT+CGATT?", "+CGATT:"),
            "netdev": at.value("AT+QNETDEVCTL?", "+QNETDEVCTL:"),
            "usbnet": at.value('AT+QCFG="usbnet"', "+QCFG:"),
            "nat_cid": nat_cid(at),
            "pdp_active": pdp_active(at),
            "pdp_ip": at.value("AT+CGPADDR=1", "+CGPADDR:"),
            "adapter": adapter()[0],
            "ip": adapter_ip(),
        }
        result["sim_ready"] = sim_ready(result["sim"])
        result["registered"] = registered(result["creg"])
        result["netdev_active"] = netdev_active(result["netdev"])
        result["ip_ok"] = usable_ip(result["ip"])
        result["internet"] = internet_ok(source_ip=result["ip"]) if result["ip_ok"] else False
        result["ok"] = bool(result["ip_ok"] and result["internet"])
        return result
    finally:
        if own:
            at.close()


def up(apn="", pin="", wait=25, at=None):
    """插卡后启用 ECM 数据拨号；返回状态字典。"""
    own = at is None
    port = find_at_port()
    if not port:
        return {"ok": False, "error": "找不到 Quectel USB AT Port"}
    at = at or At(port)
    try:
        # 0. 关键：QDisplay 固件默认 NAT 未启用，ECM 只会给 PC 一个内网 IP 且不转发。
        #    必须先开 NAT CID 并重启模组，否则 PDP 和 QNETDEVCTL 都成功也上不了公网。
        if own and nat_cid(at) == 0:
            at.ok('AT+QCFG="nat/cid",1')
            at.ok('AT+QCFG="nat/subnet",1,"192.168.1.0","255.255.255.0"')
            at.ok("AT+CFUN=1,1")
            at.close()
            time.sleep(3)
            at = wait_at_port()

        # 1. SIM
        deadline = time.time() + 10
        state = cpin_state(at)
        while not sim_ready(state) and time.time() < deadline:
            if state == "SIM PIN" and pin:
                at.ok('AT+CPIN="%s"' % pin)
            time.sleep(0.8)
            state = cpin_state(at)
        if not sim_ready(state):
            return {"ok": False, "error": "SIM 未就绪", "sim": state}

        ccid = at.value("AT+CCID", "+CCID:")

        # 2. 注册网络
        deadline = time.time() + wait
        creg = at.value("AT+CEREG?", "+CEREG:")
        while not registered(creg) and time.time() < deadline:
            time.sleep(0.8)
            creg = at.value("AT+CEREG?", "+CEREG:")
        if not registered(creg):
            return {"ok": False, "error": "未注册蜂窝网络", "creg": creg,
                    "csq": at.value("AT+CSQ", "+CSQ:"), "ccid": ccid}

        # 3. APN（可选；公网卡留空通常可自动获取）
        if apn:
            if not re.match(r"^[A-Za-z0-9._-]+$", apn):
                return {"ok": False, "error": "APN 含非法字符：%s" % apn}
            if not at.ok('AT+CGDCONT=1,"IP","%s"' % apn):
                return {"ok": False, "error": "设置 APN 失败", "apn": apn}

        # 4. 激活 PDP 上下文（QNETDEVCTL 只开 USB 承载，不会自动拨 PDP）
        if not at.ok("AT+CGACT=1,1"):
            return {"ok": False, "error": "AT+CGACT=1,1 失败",
                    "pdp": at.value("AT+CGACT?", "+CGACT:")}

        # 5. 激活 ECM 数据承载
        if not at.ok("AT+QNETDEVCTL=1,1,1"):
            return {"ok": False, "error": "AT+QNETDEVCTL=1,1,1 失败",
                    "netdev": at.value("AT+QNETDEVCTL?", "+QNETDEVCTL:")}

        deadline = time.time() + 15
        netdev = at.value("AT+QNETDEVCTL?", "+QNETDEVCTL:")
        while not netdev_active(netdev) and time.time() < deadline:
            time.sleep(0.5)
            netdev = at.value("AT+QNETDEVCTL?", "+QNETDEVCTL:")

        # 6. 让 Windows ECM 网卡拿 IP，并让蜂窝路由优先于 Wi-Fi
        name, idx = adapter()
        prefer_adapter(idx)
        lease = renew(name)
        deadline = time.time() + 15
        ip = adapter_ip(idx)
        while not usable_ip(ip) and time.time() < deadline:
            time.sleep(1)
            ip = adapter_ip(idx)
            if not usable_ip(ip):
                renew(name)
        if not usable_ip(ip):
            # 最后一次续租后给网卡一点稳定时间，避免误报失败。
            renew(name)
            time.sleep(1.5)
            ip = adapter_ip(idx)

        result = probe(at)
        result.update({"ip": ip, "apn": apn, "ccid": ccid,
                       "lease": lease, "netdev": netdev})
        result["ok"] = bool(result["ip_ok"] and result["internet"])
        if not result["ok"]:
            result["error"] = (
                "ECM 数据承载已激活，但 Windows 网卡未拿到可用 IP"
                if not result["ip_ok"] else
                "ECM 已拿到 IP 但公网不通：检查 nat/cid、CGACT PDP 与 QNETDEVCTL，并从蜂窝网卡 IP 绑定探测"
            )
        return result
    finally:
        if own:
            at.close()


def down(at=None):
    own = at is None
    port = find_at_port()
    if not port:
        return {"ok": False, "error": "找不到 Quectel USB AT Port"}
    at = at or At(port)
    try:
        ok = at.ok("AT+QNETDEVCTL=0,1,1")
        return {"ok": ok, "netdev": at.value("AT+QNETDEVCTL?", "+QNETDEVCTL:")}
    finally:
        if own:
            at.close()


def ensure_up(cfg=None):
    """供守护调用：仅在 SIM/注册就绪且数据承载未激活时拨号，失败不抛异常。"""
    cfg = cfg or load_cfg()
    try:
        st = probe()
        if st.get("error") or not st.get("sim_ready") or not st.get("registered"):
            return st
        if st.get("netdev_active") and st.get("ip_ok") and st.get("internet"):
            # 已联网也要维持路由优先级；NAT/PDP 丢了则重新完整拨号。
            _, idx = adapter()
            prefer_adapter(idx)
            if not st.get("nat_cid") or not st.get("pdp_active"):
                return up(apn=cfg.get("apn", ""), pin=cfg.get("pin", ""),
                          wait=int(cfg.get("wait", 25)))
            return st
        if st.get("netdev_active") and st.get("ip_ok"):
            # IP 正常但公网探测偶发失败：不要反复 QNETDEVCTL/renew，避免把好链路拨断。
            st["error"] = "IP 正常但公网探测未通过，等待下一轮复核"
            return st
        if st.get("netdev_active"):
            # 承载已开但网卡还在 169.254：只续租，不重复激活承载。
            name, _ = adapter()
            renew(name)
            time.sleep(1.5)
            st2 = probe()
            if st2.get("ok"):
                return st2
            st2.setdefault("error", "ECM 承载已激活，但续租后 Windows 网卡仍无可用 IP")
            return st2
        return up(apn=cfg.get("apn", ""), pin=cfg.get("pin", ""),
                  wait=int(cfg.get("wait", 25)))
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description="CS80 SIM 卡 → Windows ECM 上网")
    ap.add_argument("--status", action="store_true", help="查看 SIM / 网络 / ECM 网卡状态")
    ap.add_argument("--up", action="store_true", help="启用蜂窝数据拨号")
    ap.add_argument("--auto", action="store_true", help="守护调用：插卡且未联网时自动拨号，输出 JSON")
    ap.add_argument("--down", action="store_true", help="断开蜂窝数据承载")
    ap.add_argument("--apn", default=None, help="APN，如 cmnet / 3gnet / ctnet；留空=自动")
    ap.add_argument("--pin", default=None, help="SIM PIN（有 PIN 锁时才需要）")
    ap.add_argument("--wait", type=int, default=None, help="等待注册网络的秒数")
    ap.add_argument("--set", nargs="+", default=[], metavar="KEY=VALUE", help="写配置")
    args = ap.parse_args()

    cfg = load_cfg()
    dirty = False
    for item in args.set:
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        if k in DEFAULT_CFG:
            cfg[k] = int(v) if isinstance(DEFAULT_CFG[k], int) else v
            dirty = True
    if dirty:
        save_cfg(cfg)
        print("配置已更新：" + ", ".join(args.set))
        if not (args.status or args.up or args.down):
            return 0

    if args.status:
        r = probe()
        if not r.get("stale"):
            save_state(r)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    if args.auto:
        r = ensure_up(cfg)
        save_state(r)
        # 日志由守护侧按状态去重；这里只输出 JSON，避免每 15 秒刷一条成功日志。
        print(json.dumps(r, ensure_ascii=False))
        return 0
    if args.up:
        r = up(apn=args.apn if args.apn is not None else cfg.get("apn", ""),
               pin=args.pin if args.pin is not None else cfg.get("pin", ""),
               wait=args.wait if args.wait is not None else int(cfg.get("wait", 25)))
        save_state(r)
        print(json.dumps(r, ensure_ascii=False, indent=2))
        log("拨号结果：%s" % ("成功 IP=%s" % r.get("ip") if r.get("ok") else r.get("error")))
        return 0 if r.get("ok") else 1
    if args.down:
        r = down()
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0 if r.get("ok") else 1

    print(json.dumps(probe(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
