# CS80 SIM 卡上网（EC600U USB ECM）

这份说明让 CS80 在作为扩展屏/音箱的同时，也能通过插入的手机 SIM 卡给 Windows 提供蜂窝网络。
全部脚本都在 `cs80b` 内，不依赖 `C:\cs80`。

---

## 1. 硬件与现状

| 项 | 实测值 |
|---|---|
| 模组 | Quectel **EC600U-CN**（`EC600UCNLBR03A04M08_OCPU_QPY`） |
| SIM 卡槽 | 有，Type-C 数据线同时承担供电、显示/音频数据、蜂窝网络 |
| 蜂窝制式 | LTE Cat.1（下行约 10 Mbps，上行约 5 Mbps） |
| Windows 网卡 | `Quectel ECM Adapter #2`（本机显示 30 Mbps 链路） |
| AT 控制口 | `Quectel USB AT Port (COM16)`，与显示用的 COM20 互不冲突 |
| USB 接口 | if0/if1 = CDC ECM 网卡；if32 = QDC1 显示/音频数据口 |

**未插卡时实测**：`AT+CPIN?` → `CME ERROR: 10`，`AT+QSIMSTAT?` → `0,0`，
ECM 网卡只有 `169.254.x.x` 自动私有地址，不能上网。

**已插中国移动卡实测（2026-11-27 18:10，NAT 修复后）**：

| 项 | 结果 |
|---|---|
| SIM | `READY`，CCID `89860096101750145738` |
| 信号 / 注册 | `+CSQ: 31,99`，`+CEREG: 0,1`，`+COPS: 0,0,"CHINA MOBILE",7` |
| USB 模式 | `+QCFG: "usbnet",1`（ECM） |
| NAT | `+QCFG: "nat/cid",0x1`（**关键：本机原值是 0x0，导致只有内网 IP 不转发**） |
| PDP | `AT+CGACT=1,1` 后 `+CGACT: 1,1`，`+CGPADDR: 1,"10.87.46.12"`（每次拨号会变） |
| 数据承载 | `+QNETDEVCTL: 1,1,1,1` |
| Windows 网卡 | `以太网 3` / `Quectel ECM Adapter #2`，IP `192.168.1.5`，网关 `192.168.1.1`，DNS `114.114.114.114` |
| 公网验证 | 绑定 `192.168.1.5` 连接 `223.5.5.5:53` 成功；`curl --interface 192.168.1.5 --noproxy '*' -I https://www.baidu.com` 返回 `HTTP/1.1 200 OK` |

IP 是模组 NAT 分配的 `192.168.1.x` 私网地址，这是正常 ECM 共享上网形态；
**关键不是 IP 是否私有，而是模组是否启用了 NAT 并激活了 PDP**。

---

## 2. 为什么之前“有内网 IP 但没互联网”

排查中确认了三个必须同时满足的条件，缺一不可：

1. **USB 网卡模式为 ECM**：`AT+QCFG="usbnet"` 必须是 `1`。之前误把模式切到 RNDIS（`3`），
   已恢复为 `1`。
2. **模组 NAT 必须启用**：`AT+QCFG="nat/cid"` 原值是 `0x0`，此时 ECM 只给 PC 发
   `192.168.1.x`，但模组不做 NAT，公网包全丢。执行：

   ```text
   AT+QCFG="nat/cid",1
   AT+QCFG="nat/subnet",1,"192.168.1.0","255.255.255.0"
   AT+CFUN=1,1        // 重启后生效
   ```

   后变为 `0x1`，蜂窝链路才真正转发。
3. **PDP 上下文要激活**：`AT+QNETDEVCTL=1,1,1` 只打开 USB 承载，不会自动拨 PDP；
   必须再执行 `AT+CGACT=1,1`，`+CGPADDR=1` 从 `0.0.0.0` 变成运营商地址后才算拨号成功。

完整顺序：`CPIN/CEREG` → `CGDCONT(APN)` → `nat/cid=1` → 重启 → `CGACT=1,1` →
`QNETDEVCTL=1,1,1` → Windows `ipconfig /renew` → 绑定蜂窝 IP 做公网探测。
控制走 COM16，显示/音频走 COM20，**不会互相占用**。

---

## 3. 首次使用

1. **按卡槽方向插入可用的手机 SIM 卡**（需开通移动数据）。
2. 确认 CS80 已通过 Type-C 连上电脑并开机。
3. 双击 `lte-status.bat`，应看到：

   ```json
   {
     "sim": "READY",
     "csq": "31,99",
     "creg": "0,1",
     "netdev": "0,0,0,0",
     "usbnet": "\"usbnet\",1",
     "nat_cid": 1,
     "pdp_active": false,
     "ip": "169.254.118.8",
     "sim_ready": true,
     "registered": true,
     "ok": false
   }
   ```

   - `sim` 必须是 `READY`
   - `creg` 必须是 `0,1`（本地网）或 `0,5`（漫游）
   - `usbnet` 应包含 `,1`（ECM）；若是 `,3`（RNDIS）请按第 7 节恢复
   - `nat_cid` 必须是 `1`；脚本会在首次拨号时自动设置并重启模组
   - 还没拨号时 `netdev=0,0,0,0`、`ip=169.254.x.x` 是正常的

4. 双击 `lte-up.bat`。成功后会显示 `"ok": true`、`internet: true`、`pdp_active: true`
   和 NAT IP `192.168.1.x`（不再是 169.254 开头）。
5. 打开网页验证。若 Wi-Fi 同时在线，Windows 可能仍优先走 Wi-Fi；
   用 `route print` 看默认路由，必要时调整接口跃点数。

---

## 4. APN 设置

公网卡通常留空即可自动获取；如果拿不到 IP，按下表设置后重拨：

| 运营商 | APN |
|---|---|
| 中国移动 | `cmnet` |
| 中国联通 | `3gnet`（部分卡为 `uninet`） |
| 中国电信 | `ctnet` |

```bat
py\python.exe cs80_lte.py --set apn=cmnet
py\python.exe cs80_lte.py --down
py\python.exe cs80_lte.py --up
```

SIM 有 PIN 锁时：`py\python.exe cs80_lte.py --set pin=1234`。

---

## 5. 插卡即自动（已开启）

当前配置已设为 `lte_enabled=true`（新安装默认值也是 `true`），**插上手机 SIM 卡后什么都不用做**：守护每轮结束后间隔 15 秒再检查，
SIM 就绪且注册成功就自动开 NAT（首次会重启模组）、激活 PDP 与 ECM 承载并让 Windows 网卡续租 IP；
公网探测**绑定蜂窝网卡 IP**（避免 Wi-Fi 在线时假成功），只有通过才记为成功；掉线自动重拨，
拔卡会自动断开旧承载。不开卡时只每 5 分钟写一条等待日志，不刷屏。

检查自动拨号是否开启：

```bat
py\python.exe auto_extend.py --status
```

看到 `"lte_enabled": true` 即可。配置改动**无需重启守护**（守护每轮都重新读配置）：
只需启动一次 `start-auto.bat`（或已装开机自启，开机即运行）。

- 想临时关掉自动：`py\python.exe auto_extend.py --set lte_enabled=false`，下一轮生效。
- 手动立即拨号/断开仍然可用：`lte-up.bat` / `lte-down.bat`。
- 自动拨号在独立子进程里执行且有 90 秒硬超时；即使蜂窝侧卡住，也不会拖住扩展屏和音频服务。
- 自动拨号的间隔从「本轮结束」开始算，避免上一轮还没释放 COM16 时又启动下一轮；手动 `--status` 会先重试 COM16，再自动回退到最近缓存的 SIM 状态，`stale: true` 表示 SIM 信息来自缓存、网络信息仍是实时查询。
- 成功状态由守护按状态去重（相同内容每 5 分钟一条），`cs80_lte.log` 不再每轮都刷成功日志。
- 已联网时不再反复激活承载：公网探测偶发失败只记一条待复核日志；承载已开但网卡还在 `169.254.x.x` 时只做 `ipconfig /renew`，不会重复 `QNETDEVCTL`，避免把正常链路拨断。

---

## 6. 脚本与命令

| 脚本 / 命令 | 作用 |
|---|---|
| `lte-status.bat` | 查看 SIM、信号、注册状态、ECM 网卡 IP |
| `lte-up.bat` | 激活蜂窝数据并让 Windows 续租 IP |
| `lte-down.bat` | 断开蜂窝数据承载 |
| `py\python.exe cs80_lte.py --status` | 同上，输出 JSON（含 `usbnet` / `nat_cid` / `pdp_active` / `internet` / `ok`） |
| `py\python.exe cs80_lte.py --up` | 同上，激活并验证公网连通性 |
| `py\python.exe cs80_lte.py --auto` | 守护实际调用：已联网则只报状态，否则自动拨号 |
| `py\python.exe cs80_lte.py --down` | 同上，断开 |
| `py\python.exe cs80_lte.py --set apn=cmnet` | 写 APN 到 `~/.cs80_panel/lte.json` |
| `py\python.exe cs80_lte.py --set pin=1234` | 写 SIM PIN |
| `py\python.exe cs80_lte.py --up --apn 3gnet` | 临时指定 APN，不写配置 |

配置保存在 `~/.cs80_panel/lte.json`；日志在 `~/.cs80_panel/cs80_lte.log`。

---

## 7. 排障

| 现象 | 原因 / 处理 |
|---|---|
| `sim: CME_ERROR_10` | 没插卡、卡未插到位或卡损坏 |
| `sim: SIM PIN` | SIM 有 PIN 锁，设置 `pin` 配置 |
| `creg: 0,2` | 未注册网络；等 10–30 秒、看 `csq`，或换位置 |
| `csq: 99,99` | 无信号；检查天线/位置 |
| `up` 报“未注册蜂窝网络” | 卡欠费、无服务或 APN 不对 |
| 网卡仍是 `169.254.x.x` | APN 错误或数据承载未激活；先 `--set apn=...` 再重拨 |
| `AT+QNETDEVCTL=1,1,1` 失败 | 固件/卡状态异常；重启设备后再试 |
| 能拿到 `192.168.1.x` 但网页不通 | **最常见**：`nat_cid=0` 或 `pdp_active=false`；`--status` 看这两个字段，再按下面恢复步骤 |
| `--status` 显示 `internet: true` 但浏览器仍走 Wi-Fi | 蜂窝接口跃点数 55 高于 Wi-Fi 50；管理员运行 `Set-NetIPInterface -InterfaceIndex 3 -AddressFamily IPv4 -InterfaceMetric 5` 可让蜂窝优先（脚本自动设置需要管理员权限） |
| `usbnet` 显示 `,3`（RNDIS） | 说明 USB 数据模式被切到 RNDIS；执行下面恢复命令切回 ECM |
| 显示为 `Quectel ECM Adapter #2` 但不是本机那个 | 多张 Quectel 卡时以 InterfaceDescription 匹配，脚本已自动找 |
| 手动 `--status` 报 COM16 被占用 | 守护的自动拨号子进程正在短暂占用 AT 口；脚本先重试，仍占用则自动用最近一次缓存的 SIM 状态 + 实时网卡/公网探测回退，结果带 `stale: true`，不会再直接失败 |
| `--status` 偶发 `ip: null` / `ok: false`，但网页能开 | `Get-NetIPConfiguration` 偶发返回空；已改为 `Get-NetIPAddress` 并重试 3 次 |

### 恢复蜂窝转发（实测有效）

`cs80_lte.py --up` 已内置下面整套流程；手动排障时可按顺序核对：

```bat
py\python.exe cs80_lte.py --status
py\python.exe cs80_lte.py --up
```

脚本在检测到 `nat_cid=0` 时会自动执行 `nat/cid=1` + `nat/subnet` + `CFUN=1,1`，
等 AT 口恢复后继续 `CGACT=1,1` 和 `QNETDEVCTL=1,1,1`，最后续租 IP。
完成后 `--status` 应显示：

```text
usbnet: "\"usbnet\",1"
nat_cid: 1
pdp_active: true
pdp_ip: 1,"10.x.x.x"
ip: 192.168.1.x
internet: true
ok: true
```

若仍失败，手动逐条检查：

```text
AT+QCFG="usbnet"        → 必须是 1
AT+QCFG="nat/cid"       → 必须是 0x1
AT+CGACT?               → 必须有 +CGACT: 1,1
AT+CGPADDR=1            → 不能是 0.0.0.0
AT+QNETDEVCTL?          → 应该是 1,1,1,1
```

---

## 8. 边界与注意

- EC600U 是 Cat.1，不是 4G 高速猫；实测链路 30 Mbps，实际受运营商与信号影响。
- SIM 上网与显示/音频共用一条 Type-C，带宽足够，但**供电不足时可能整体掉线**，建议按原说明接 12V/2A。
- 本方案不改固件、不刷机，只通过 AT 口配置 USB 模式、NAT、PDP 和 ECM 承载；无需刷回 QuecPython。
- QDisplay native 固件**不会**像 QuecPython 那样自动 `USBNET.open()`，所以必须显式开 `nat/cid` 和 `CGACT`。
- `cs80_lte.py` 的 `ok` 必须是绑定蜂窝 IP 的公网 TCP 探测通过，不是只看 `192.168.1.x`。
- 若 Wi-Fi 同时在线且未提权，Windows 默认可能仍走 Wi-Fi；此时蜂窝网卡本身仍可正常出公网，
  需要蜂窝优先就以管理员身份运行一次 `Set-NetIPInterface -InterfaceIndex 3 -AddressFamily IPv4 -InterfaceMetric 5`。
