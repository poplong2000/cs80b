# Wi-Fi 与 SIM 蜂窝链路对比（2026-11-27 实测）

本机同时有两条上网链路，可绑定各自源 IP 分别测速。结论：**国内方向 Wi-Fi 明显更快，国际方向吞吐相当但 SIM 更稳**。日常上网优先 Wi-Fi，SIM 作为备份够用。

## 一、两条链路

| 项 | Wi-Fi | SIM 蜂窝 |
|---|---|---|
| 本机 IP | `192.168.8.100` | `192.168.1.5` |
| 网关 | `192.168.8.1` | `192.168.1.1` |
| 网卡 | Intel Dual Band Wireless | Quectel ECM Adapter #2 |
| 接口索引 / 跃点 | 9 / 50（默认优先） | 3 / 55（备用） |

默认路由两条都在，Wi-Fi 跃点更低所以优先；Wi-Fi 断开后流量自动落到 SIM，无需手动切换。

## 二、下载速度（绑定源 IP，各 4 次取中位数）

| 方向 | Wi-Fi | SIM 蜂窝 | 说明 |
|---|---|---|---|
| 国内（华为云镜像） | **19.62 Mbps** | 7.47 Mbps | Wi-Fi 约快 2.6 倍 |
| 国际（Cloudflare） | 5.91 Mbps | 6.02 Mbps | 基本相当 |

- Wi-Fi 国际方向波动大：1.9～12.8 Mbps；SIM 国际方向很稳：5.97～6.09 Mbps。
- SIM 国内 7.5 Mbps、延迟 50 ms，网页、微信、720p 视频没问题；1080p 高清视频会吃紧。

## 三、延迟与丢包（绑定源 IP ping）

| 目标 | Wi-Fi | SIM 蜂窝 |
|---|---|---|
| 网关 | 1 ms / 0% | 1 ms / 0% |
| 国内 DNS `223.5.5.5` | 56 ms / 0% | 50 ms / 0% |
| 国际 `1.1.1.1`（ICMP） | 269 ms / 33% 丢包 | 100% 丢包 |

国际 ICMP 高丢包是常见运营商策略，不代表 TCP 不可用——Cloudflare 的 HTTPS 下载在 SIM 上跑满 6 Mbps 正常。

## 四、测试方法（可复现）

用 `curl --interface <源IP>` 强制走指定链路，避免流量串到默认路由：

```bash
# 国内：华为云 CentOS ISO 分段下载
curl -4 -k --interface 192.168.8.100  --noproxy '*' -o NUL --max-time 6 -w "%{speed_download}" "https://repo.huaweicloud.com/centos/7/isos/x86_64/CentOS-7-x86_64-DVD-2009.iso"
curl -4 -k --interface 192.168.1.5     --noproxy '*' -o NUL --max-time 6 -w "%{speed_download}" "https://repo.huaweicloud.com/centos/7/isos/x86_64/CentOS-7-x86_64-DVD-2009.iso"

# 国际：Cloudflare 固定 8 MB
curl -4 --interface 192.168.8.100 --noproxy '*' -o NUL --max-time 6 -w "%{speed_download}" "https://speed.cloudflare.com/__down?bytes=8388608"
curl -4 --interface 192.168.1.5    --noproxy '*' -o NUL --max-time 6 -w "%{speed_download}" "https://speed.cloudflare.com/__down?bytes=8388608"

# 延迟：ping -S 绑定源 IP
ping -n 6 -S 192.168.1.5 223.5.5.5
```

`speed_download` 单位为 B/s，乘 8 再除 1048576 得 Mbps。每组跑 4 次取中位数；测速前确认守护在维持 SIM 拨号（`cs80_lte.py --status` 的 `internet: true`）。

## 五、结论与建议

- **日常上网用 Wi-Fi**：国内快近 3 倍，延迟略低。
- **SIM 当备份足够**：掉 Wi-Fi 时网页、消息、标清视频不受影响。
- SIM 的 NAT/PDP 由 `cs80_lte.py` 自动维持，详见 `LTE-SIM.md`。
- 想让两条链路**自动互为补充**（而不只是物理掉线才切），用下一节的链路协同守护。

---

## 六、链路协同：Wi-Fi 与 SIM 自动互为补充

### 能做什么、不能做什么

- **不能把两条带宽相加**。Windows 客户端没有 MPTCP，也无法对 Wi-Fi + USB 蜂窝做网卡绑定（NIC Teaming），
  所以"1+1=2 的叠加"在原生系统上做不到（要真叠加需 Speedify 之类的第三方 VPN 或支持 MPTCP 的服务端）。
- **能做智能故障转移**：Windows 原生只在 Wi-Fi **物理断开**时才切 SIM；遇到"Wi-Fi 连着路由器但没网"（假在线）
  不会切。`cs80_links.py` 绑定源 IP 探测真实公网连通性，假在线/掉线时自动把流量切到 SIM，Wi-Fi 恢复后自动切回。

### 已自动启用，无需安装、无需管理员、不弹 UAC

链路协同已直接集成进 `auto_extend.py` 守护（原本就开机自启）。守护每 15 秒在后台线程跑一次
`cs80_links.py --check`，与 SIM 拨号错开。**你什么都不用做**，插好 CS80 就自动生效。

切换方式（关键）：**不修改系统路由表**，而是断开 / 重连 Wi-Fi——
- 切 SIM：断开 Wi-Fi → Windows 自动把 Wi-Fi 跃点抬到 70，SIM 的 55 变成默认路由（普通权限即可）。
- 切回 Wi-Fi：重连已记录的 SSID → Wi-Fi 跃点回到 50，自动恢复优先。

所以不需要管理员、不需要计划任务、不需要 UAC。实测断开后默认路由确实落到 SIM（可出网 37 ms），
重连后回到 Wi-Fi（56 ms）。

### 三种模式（默认 auto）

| 模式 | 行为 |
|---|---|
| `auto`（默认） | Wi-Fi 正常走 Wi-Fi（快）；Wi-Fi 假在线/掉线且 SIM 可用 → 断 Wi-Fi 切 SIM；Wi-Fi 恢复 → 重连切回 |
| `wifi` | 强制保持 Wi-Fi，不自动切 |
| `sim` | 强制保持 SIM（断开 Wi-Fi），不自动切 |

- 连续 3 次探测失败才切、恢复也需连续 3 次成功（防抖），避免抖动误切。
- 占用 SIM 期间每 60 秒短暂重连一次 Wi-Fi 试探：恢复了就保持连接切回，仍假在线就再断开。
  试探失败不会丢已保存的 SSID。

### SIM 掉信号 / 无公网时怎么办（自动兜底）

切到 SIM 后若 SIM 没信号（欠费、拔卡、无服务、PDP 掉线），守护**不会停在断网的 SIM 上干等**：

- **立即回退**：SIM 探测无公网时跳过 60 秒试探间隔，马上重连 Wi-Fi 切回。
  即便用 `links-mode-sim.bat` 强制 SIM，SIM 没信号时也会临时回退 Wi-Fi 保底；SIM 恢复后强制策略才重新生效。
- **双链路都没网**：保持 Wi-Fi 连接而不是把它也断开（留恢复机会），并在 `auto_extend.log` /
  `cs80_links.log` 写一条每 5 分钟去重一次的告警。
- 想确认 SIM 到底有没有信号（`csq` / `creg` / `pdp_active` / `internet`），运行 `lte-status.bat`，详见 `LTE-SIM.md`。

状态里新增 `sim_down` 和 `alert` 字段；`cs80_links.py --status` 和 `auto_extend.py --status` 都能看到。

### 快捷入口

| 文件 | 作用 |
|---|---|
| `links-status.bat` | 查看两条链路健康度、当前优先、模式（只读） |
| `links-mode-auto.bat` | 切回自动互补 |
| `links-mode-wifi.bat` / `links-mode-sim.bat` | 强制指定链路（普通权限即可） |

也可在任意状态里看链路摘要：

```bash
py\python.exe auto_extend.py --status     # 末尾 links 字段
py\python.exe cs80_links.py --status      # 详细
py\python.exe cs80_links.py --once        # 立即探测并决策一次（跳过防抖）
py\python.exe cs80_links.py --check       # 带防抖探测一次（守护内部调用）
```

> 说明：`links-install.bat` / `links-uninstall.bat`（管理员计划任务方式，改路由跃点）仍保留作为可选，
> 但**普通用户用不到**——默认的 Wi-Fi 断连方式无需 UAC 已够用。

### 关键文件

- `cs80_links.py`：探测 / 决策 / 切换 / 守护，配置为 `~/.cs80_panel/links.json`
  （`mode`、`method=auto|wifi|metric`、`retry_seconds`、`fail_after`、`recover_after`），
  状态写入 `~/.cs80_panel/links_state.json`，日志 `~/.cs80_panel/cs80_links.log`。
- `auto_extend.py`：后台线程每 15 秒调用 `--check`，`--status` 末尾显示链路摘要。
