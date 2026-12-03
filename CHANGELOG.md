# CS80 便携屏变更说明

- **变更日期**：2026-11-27
- **范围**：`C:\cs80b`（便携屏 + 独立声道自包含包）
- **主题**：修复视频播放时画面停滞 / 整屏闪回「QDisplay 等待连接」
- **影响组件**：显示推帧服务、守护配置透传、使用文档
- **风险等级**：低。仅调整整帧 ACK 策略与失败恢复；音频、拓扑、抓屏链路未改
- **用户操作**：本次为默认值修复，正常用户无需改动配置；如曾手动设过 `batch_max_bytes`，请按第 4 节恢复

## 1. 问题现象

在扩展屏播放视频时，画面偶尔停滞不更新，或整屏闪回「QDisplay 等待连接」页面后才能恢复。鼠标操作与静态桌面不受影响。

日志特征：`FULL ack#4 status=8 rx≈3000000`（3 秒接收超时）、随后 `status=3 BAD_HASH`、`status=4 BAD_STATE`，并伴随音频 PCM 连锁失败。

## 2. 根因定位

停掉常驻服务、独占 COM20 后做受控复现，并记录每个写包的实际长度：

1. **直接原因**：整帧走 `BEGIN + 4×DATA + COMMIT` 批量连续写 6 包。渐变帧压缩后小（约 320 KB），批量写稳定；但噪点 / 纹理密集帧压缩后比原始还大，退化为 4 个裸块（每块 512032 B，整帧约 2 MB）。固件接收缓冲来不及消化，连续写入造成数据错位 → `BAD_HASH` / `BAD_STATE` / 3 秒超时。
   - 受控实验：**批量 ACK 2/2 帧失败**（ack#3 BAD_HASH、ack#4 BAD_STATE、ack#5 收不到）；**逐条 ACK 69 帧 0 失败**。
   - `hit512=[]`，总包长并非 512 整数倍，**排除**协议文档里的 ZLP（零长度包）坑；此前误判为 ZLP，实际是无视包长批量连写导致固件缓冲溢出。
2. **二次恶化**：旧代码失败后只 `sleep(0.5)` 重试，不清理串口残留 ACK、不重置影子 framebuffer、不同步 seq。迟到的 ACK 让后续 `wait_acks` 全部错位，连续失败 5 次后显示线程退出，屏幕永久停在等待页；共用串口的 PCM 也被带崩。
3. `status=8 rx≈3s` 是接收超时的**后果**，不是根因。

## 3. 改动清单

| 文件 | 改动 | 说明 |
|---|---|---|
| `cs80_sound.py` | `Display.push_full()` 按整帧总负载选择 ACK 策略 | 新增 `batch_max_bytes` 判定；默认 0 即整帧一律逐条等 ACK。局部 patch 路径不变，仍按原批量策略发送（高频小数据，不受影响） |
| `cs80_sound.py` | 新增 `Qdc1.resync()` | 链路失败后清收/发缓冲与 `rx_buf`，重新 HELLO 握手，丢弃迟到 ACK，恢复 seq 同步 |
| `cs80_sound.py` | 新增 `Display.reset_link()` | 在 `resync()` 基础上清空 `shadow` / `shadow_arr` / `last_hash`，下一帧推完整整帧重建设备 framebuffer |
| `cs80_sound.py` | `run()` 异常处理改为「失败即自愈」 | 每次推帧异常都调用 `reset_link()` 并记日志「链路已重同步，下一帧重建整帧」；不再积累坏状态直到线程退出 |
| `cs80_sound.py` | 新增 CLI `--batch-max-bytes N` | 设置批量 ACK 的整帧负载上限，仅用于 A/B；同时修正帮助文本中过期的「默认 1MB」说明 |
| `auto_extend.py` | 默认配置新增 `batch_max_bytes: 0` 并透传给服务 | 守护拉起服务时，只有非 0 才追加 `--batch-max-bytes` 参数 |
| `README.md` | 新增「视频播放卡顿 / 退回等待连接（已修复）」小节，配置说明同步 | 说明症状、根因、已内置修复与 A/B 方法 |
| `PERFORMANCE-60FPS.md` | 新增第十四节「视频停滞 / 退回等待连接根因与修复」，复现开关顺延至第十五节 | 记录完整日志证据、受控实验数据与代价 |

## 4. 配置与行为变化

| 项 | 变更前 | 变更后 |
|---|---|---|
| `~/.cs80_panel/auto_extend.json` 的 `batch_max_bytes` | 默认 1048576（整帧大帧走批量 ACK） | **默认 0**（整帧一律逐条 ACK，杜绝大帧超时） |
| 局部 patch 的 ACK 策略 | 批量 | 不变 |
| 推帧失败后的处理 | 仅 sleep 重试，残留 ACK / shadow 保留 | resync + 重置 shadow，下一帧推整帧自愈；连续失败 5 次才退出并显示线程（守护会拉起服务） |
| 音频 PCM | 共用串口，受错位连锁影响 | 逻辑不变；因不再发生 ACK 错位，PCM 不再连锁失败 |

若曾手动设过该值，恢复默认：

```bat
py\python.exe auto_extend.py --set batch_max_bytes=0
py\python.exe auto_extend.py --quit
start-auto.bat
```

> `--set` 只写配置文件，必须重启守护才生效。

## 5. 验证结果（默认配置，整帧逐条 ACK）

| 场景 | 结果 |
|---|---|
| 受控复现：噪点帧批量 vs 逐条 | 批量 2/2 失败；逐条 69 帧 0 失败 |
| 纯噪点全屏压测 20 s | 0 错误，无等待连接 |
| 混合视频（渐变 + 局部噪点）40 s × 2 轮 | 0 错误；推帧持续增长（469→722）；PCM 0 失败；进程存活 |
| 渐变视频 10 s | 0 错误；端到端 p50≈54.6 ms，与此前批量模式 48–55 ms 基本持平（渐变帧多走 patch，不受整帧策略影响） |
| 画质 / 正确性 | `VERIFY` 回读 framebuffer 哈希与主机一致；未改压缩与像素路径 |

## 6. 代价与注意事项

- **代价**：极端噪点帧（整帧占比很高）逐条往返使端到端 p50 升到约 150 ms。这类画面日常罕见，且换来的是「绝不卡死」；普通桌面与视频无感。
- **不要开启批量 ACK 做日常使用**：`--set batch_max_bytes=1048576` 会重现超时闪回，仅用于 A/B 复现。`--no-batch-ack` 现与默认值等效（默认整帧即逐条）。
- **无需回滚**：本次改的是默认值与错误恢复，未改协议、像素格式、音频与拓扑逻辑；关闭新恢复逻辑没有安全收益。
- 其他已确认有效的默认配置保持不变：`mode=smart`、`fps=0`、`lz4_mode=fast`、`dither=true`、`cython=true`（`full_threshold` 随后又有调整，见第 8 节）。

## 7. 相关文档

- 使用与排障：`C:\cs80b\README.md`
- 性能数据与实验记录：`C:\cs80b\PERFORMANCE-60FPS.md`（第十一～十四节为视频相关结论，第十四节为本次根因与修复，第十六节为鼠标阈值调整）

## 8. 后续补充：内容密集窗口的鼠标流畅度（2026-11-27）

- **问题**：虚拟屏上打开微信等密集 UI 后移动鼠标，仍不如主机流畅，偶发长卡顿。
- **根因**：鼠标悬停列表/消息气泡一次改 60–100 个 tile，被原默认 `full_threshold=40` 误判为大块运动，
  触发整帧推送（单次约 90–110 ms）；视频场景脏 tile 远超 200，原本就不受此阈值影响。
- **改动**：默认 `full_threshold` 由 40 改为 **200**（`cs80_sound.py`、`auto_extend.py`、用户配置
  `~/.cs80_panel/auto_extend.json` 均已更新）。
- **实测**（10 秒，DDA + smart + 指针补检 + 抖动）：推帧 300→470、整帧 43→1、
  端到端 p50 19.1→18.0 ms、p95 112.2→35.0 ms；`VERIFY` 哈希一致、无 ACK 错误。
- **使用**：配置已写入，守护已启动并确认 `full_threshold=200` 生效；`--set full_threshold=40` 可回退做 A/B。
- **启动后复测（2026-11-27 15:26）**：守护启动后以 60Hz 连续移动鼠标 24 秒，
  抓屏 674 / 推帧 498 / 局部 495 / 整帧 1 / 兜底 26，端到端 p50=20.1 ms、p95=79.4 ms。
  当时整机 CPU 长时间 100%（WorkBuddy 单进程约占 1.7 核），排队 p95 仅 5.7 ms，
  尖峰来自 CPU 争用而非协议/串口；同环境受控 A/B 中阈值 40 的 p95 为 96.3 ms、阈值 200 为 33.5 ms。

## 9. 降低 DDA 空转 CPU（2026-11-27）

- **问题**：画面静止时抓屏线程每 1ms 轮询 `dxcam.grab()`，显示服务单独约占 0.99 核；
  叠加 WorkBuddy 测试进程后整机 100%，推帧延迟 p95 被抬高到 75–100 ms。
- **改动**：新增 `capture_idle_ms`（默认 4，范围 1–20），DDA 无新帧时睡 4ms。
  `cs80_sound.py`、`auto_extend.py` 与用户配置均已更新。
- **实测**：显示服务空闲 CPU 从 0.99 核降到 0.08 核；60Hz 鼠标 10 秒 p50=18.7ms，帧率无回归。
- **使用**：`--set capture_idle_ms=1` 可切回最低延迟（CPU 更高），默认 4 兼顾手感与占用。

## 10. 新增：SIM 卡蜂窝上网（2026-11-27）

- **硬件确认**：EC600U-CN 板载 SIM 槽；USB if0/if1 为 CDC ECM，Windows 已枚举
  `Quectel ECM Adapter`；AT 口 COM16 与显示口 COM20 互不冲突。
- **实测限制**：QDisplay 固件下 `AT+QCFG="usbnet"` / `AT+QICSGP` / `AT+QIACT` 均返回
  `CME ERROR: 58`，但 `AT+QNETDEVCTL?` 可用，可用 `AT+QNETDEVCTL=1,1,1` 激活 ECM 数据承载。
- **新增文件**：`cs80_lte.py`、`lte-status.bat`、`lte-up.bat`、`lte-down.bat`、`LTE-SIM.md`。
- **改动**：`auto_extend.py` 新增 `lte_enabled`（默认 false），开启后守护每 15 秒检查 SIM/注册状态
  并自动拨号或重拨；失败只写日志，不影响显示与音频。
- **验证**：未插卡时 `--status` 正确报告 `SIM 未就绪`（`CME ERROR: 10`），`--up` 安全退出；
  网卡识别为 `以太网 3`（`Quectel ECM Adapter #2`），IP 为 `169.254.118.8`（未拨号状态）。

## 11. 插卡即自动（2026-11-27）

- **配置**：`lte_enabled` 已设为 `true`，插卡后无需任何命令；守护每 15 秒检查 SIM/注册状态，
  SIM 就绪即自动激活 ECM 并续租 IP，掉线重拨，拔卡自动断开旧承载。
- **守护改造**：拨号从守护主循环改为独立子进程 `cs80_lte.py --auto`，带 90 秒硬超时，
  卡住也不影响显示/音频与拔插检测；失败日志按状态去重（相同状态每 5 分钟一条）。
- **热生效**：守护每轮重新读取 `auto_extend.json`，`--set lte_enabled=false/true` 无需重启。
- **修复**：内置 Python 不自动把脚本目录加入 `sys.path`，已显式补 `HERE`；
  自动流程改为解析子进程输出中的 JSON 行，避免把带时间戳的日志行误当状态。
- **验证**：未插卡时守护日志稳定输出 `SIM 未就绪，等待插卡：CME_ERROR_10`，无刷屏；
  `--status` 显示 `lte_enabled=true`，显示服务 PID 正常、扩展屏拓扑保持 800×1280。

## 12. SIM 上网连通性修复与实测通过（2026-11-27 17:35）

- **问题**：此前为排查 RNDIS 把 USB 数据模式切走后，ECM 网卡只能拿到 `169.254.x.x`；
  虽然模组蜂窝注册正常，Windows 侧却没有可用默认路由。
- **修正**：执行 `AT+QCFG="usbnet",1` 切回 ECM，并以 `AT+CFUN=1,1` 重启模组；
  再执行 `AT+QNETDEVCTL=1,1,1` 激活数据承载、`ipconfig /renew` 续租网卡。
- **验证**：`--status` / `--auto` 显示 `usbnet: "\"usbnet\",1"`、`netdev: 1,1,1,1`、
  `ip: 192.168.1.4`、网关 `192.168.1.1`、DNS `114.114.114.114`；
  `ping 223.5.5.5` 平均约 58 ms，`curl --noproxy '*' -I https://www.baidu.com` 返回 200。
- **代码改动**：`cs80_lte.py` 的 `probe()` 增加 `usbnet`、`internet`、`ok` 字段，
  用公网 TCP 探测替代“只看 IP 就算成功”；`ensure_up()` 仅在公网可用时判定已联网；
  `auto_extend.py` 的 `lte_enabled` 新安装默认值改为 `true`。
- **文档改动**：`LTE-SIM.md` 更正固件能力说明和断开命令，新增恢复 ECM 转发步骤；
  `README.md` 增加 `internet: true` 的判定说明。
- **并发修正**：自动拨号间隔改为从每轮结束后计算 15 秒，避免上一轮未释放 COM16 时又启动下一轮；
  `At()` 打开串口改为多次重试，手动 `--status` 不再因守护短暂占用 COM16 直接报错；
  `--auto` 自身不再重复写成功日志，由守护按状态去重；
  `ensure_up()` 区分“已联网 / IP 正常但公网探测偶发失败 / 承载已开但网卡未续租 / 承载未开”四种状态，
  不再对已激活承载反复 `QNETDEVCTL`，避免把正常链路拨断。
- **用户操作**：不需要重插卡或刷机；下次开机自启的守护会按已开启的 `lte_enabled=true` 自动维持。

## 13. 手动查询状态失败 / 偶发误报不可上网（2026-11-27 17:52）

- **现象**：手动执行 `cs80_lte.py --status` 时，若守护的拨号子进程正在使用 COM16，会报
  `请求的资源在使用中`；另有偶发 `ip: null`、`ok: false`，但浏览器和 `ping 223.5.5.5` 实际正常。
- **根因**：AT 口被守护短暂占用且重试窗口不足；`Get-NetIPConfiguration` 偶发返回空对象，
  导致 IP 误判为不可用。
- **修正**：
  - `cs80_lte.py` 增加 `~/.cs80_panel/lte_state.json` 状态缓存；`--auto` / `--up` / 成功的 `--status` 都会写入。
  - `probe()` 在 COM16 打不开时自动回退：SIM 信息取 120 秒内的缓存，IP/公网状态仍实时查询，结果标记 `stale: true`。
  - `adapter()` / `adapter_ip()` 改用 `Get-NetIPAddress` 并各重试 3 次，消除 IP 偶发为空。
  - `internet_ok()` 增加 `www.baidu.com:443` 探测点，超时从 2 秒降到 1.5 秒。
- **验证**：人为占用 COM16 后 `--status` 返回 `ok: true`、`internet: true`、`stale: true`；
  释放后连续 5 次 IP 查询均为 `192.168.1.4`；守护已恢复运行。

## 14. 真正修好“有内网 IP 但无互联网”（2026-11-27 18:10）

- **现象**：用户再次反馈 ECM 网卡拿到 `192.168.1.x` 私网地址，Windows 显示“无 Internet”。
  之前的 `--status internet: true` 是**假成功**：Wi-Fi 同时在线，TCP 探测从 Wi-Fi 出去，没走蜂窝。
- **根因（三项缺一不可）**：
  1. `AT+QCFG="nat/cid"` 原值 `0x0`，模组不做 NAT，ECM 只给 PC 内网 IP、不转发公网包；
  2. `AT+QNETDEVCTL=1,1,1` 只开 USB 承载，不会自动激活 PDP；`AT+CGACT?` 为 `1,0`、`CGPADDR=0.0.0.0`；
  3. 公网探测未绑定蜂窝 IP，被 Wi-Fi 默认路由接管，误报联网成功。
- **修正**：
  - `cs80_lte.py`：首次拨号检测 `nat_cid=0` 时自动写 `nat/cid=1` + `nat/subnet` 并 `CFUN=1,1` 重启模组；
    每张卡拨号都执行 `AT+CGACT=1,1` 激活 PDP，再 `QNETDEVCTL=1,1,1`；
  - `probe()` 新增 `nat_cid` / `pdp_active` / `pdp_ip` 字段；
  - `internet_ok(source_ip=...)` 绑定蜂窝网卡 IP 探测，杜绝 Wi-Fi 假成功；
  - `ensure_up()` 在 NAT/PDP 丢失时重新完整拨号，并尝试降低蜂窝接口跃点数（需管理员权限）。
- **验证**：`nat/cid=0x1`、`CGACT: 1,1`、`CGPADDR: 1,"10.87.46.12"`、`QNETDEVCTL: 1,1,1,1`、
  Windows IP `192.168.1.5`；绑定该 IP 连 `223.5.5.5:53` 成功，
  `curl --interface 192.168.1.5 --noproxy '*' -I https://www.baidu.com` 返回 200；
  `Get-NetConnectionProfile` 中蜂窝网卡 `IPv4Connectivity=Internet`。
- **注意**：Wi-Fi 同时在场且未提权时，Windows 默认路由仍可能优先 Wi-Fi（接口跃点数 50 vs 55）；
  蜂窝链路本身已可用，若需强制蜂窝优先，管理员运行一次
  `Set-NetIPInterface -InterfaceIndex 3 -AddressFamily IPv4 -InterfaceMetric 5`。

## 15. 双链路自动互补守护（2026-11-27 18:30）

- **需求**：让 Wi-Fi 与 SIM 两条链路叠加上网或互为补充。
- **结论**：Windows 客户端原生无法把两条带宽相加（无 MPTCP、无法对 Wi-Fi+USB 蜂窝做 NIC Teaming）；
  改为实现智能故障转移：Wi-Fi 假在线/掉线自动切 SIM，恢复后自动切回。
- **新增** `cs80_links.py`：绑定各自源 IP 探测真实公网连通性（识别假在线），
  连续 3 次失败才切、恢复需连续 3 次成功（防抖）；切换通过改接口跃点数
  （SIM 顶上降到 5、Wi-Fi 抬到 55）；支持 auto/wifi/sim 三种模式、
  --status/--once/--daemon/--set/--install-task/--uninstall-task/--quit。
  配置 `~/.cs80_panel/links.json`，状态 `links_state.json`，日志 `cs80_links.log`。
- **新增** 快捷入口：`links-install.bat`（管理员安装最高权限登录自启计划任务 CS80 Link Balance）、
  `links-uninstall.bat`、`links-status.bat`、`links-daemon.bat`、`links-mode-auto/wifi/sim.bat`。
- **集成** `auto_extend.py`：`--status` 末尾新增 links 摘要（只读）。
- **验证**：链路发现正确识别 Wi-Fi(9/50) 与 SIM(3/55)；绑定源 IP 两链路均可出网；
  6 种故障场景决策全部符合预期（含"Wi-Fi 宕但已在 SIM"不重复切）；py_compile 通过。
- **用户操作**：右键管理员运行一次 `links-install.bat` 即全自动；之后无需干预。
- **修正**：`install_task/uninstall_task/task_installed` 改为直接调用 schtasks（参数列表传递），
  不再经命令行解释器转手，避免任务名空格与 /tr 路径引号转义导致创建失败；py_compile 通过。
  注：本会话非管理员且 schtasks 被安全策略黑名单拦截，安装步骤需用户右键管理员运行完成。

## 16. 免 UAC 链路切换（2026-11-27 18:42）

- **背景**：用户 UAC 弹窗被挡住，无法用管理员计划任务。找到更优路径：断开/重连 Wi-Fi 属普通权限操作。
- **原理**：断 Wi-Fi 后 Windows 自动把其默认路由跃点从 50 抬到 70，SIM 的 55 顶上成为默认；
  重连后 Wi-Fi 跃点回 50 恢复优先。全程不改系统路由表、不提权、不弹 UAC。
- **改动** `cs80_links.py`：新增 `method=auto|wifi|metric`（auto 下非管理员自动用 wifi）；
  Wi-Fi 断连/重连函数 + SSID 记录；占用 SIM 期间每 `retry_seconds`(60s) 短暂重连试探是否恢复，
  恢复则保持、未恢复则再断开（状态机 `wifi_off` 避免死锁）；新增 `--check`（带防抖，供守护调用）
  与 `--once`（跳过防抖，手动用）区分。
- **集成** `auto_extend.py`：新增 `links_enabled`(默认 true) 与 `links_worker` 后台线程，
  每 15s 调 `cs80_links.py --check`，与蜂窝拨号错开；`--status` 显示链路摘要。
- **验证**：实测断 Wi-Fi→默认路由 prefer=sim 且 SIM 出网 37ms；重连→prefer=wifi 出网 56ms；
  守护重启后链路线程正常计数、状态 `method=wifi`；6 场景决策、py_compile 均通过。
- **用户操作**：无需安装、无需管理员。原 links-install/uninstall.bat（计划任务方式）保留但不推荐。
  `links-mode-wifi/sim.bat` 去掉提权（普通权限即可）。

## 17. SIM 掉信号自动回退（2026-11-27 18:45）

- **问题**：原逻辑在"已切到 SIM、SIM 又没信号"时，auto 模式判定为"两条链路都暂不可用，保持当前路由"，
  实际停在断网的 SIM 上干等（唯一兜底是 60 秒后的 Wi-Fi 试探）；强制 sim 模式更直接保持 SIM，彻底断网。
- **修正** `cs80_links.py`：
  - 新增 `sim_has_network()` 轻量探测；`decide()` 增加 `s_down` 分支，SIM 掉线且当前在 SIM 时回退 Wi-Fi；
    强制 sim 模式下 SIM 无信号也临时回退 Wi-Fi 保底，SIM 恢复后强制策略才重新生效。
  - `maybe_probe_wifi()` 增加 `force` / `sim_down` 参数：SIM 掉线时跳过 60 秒试探间隔立即兜底；
    双链路都没网时保持 Wi-Fi 连接（不再主动断开），避免彻底断网。
  - `do_once()` 增加 SIM 掉线兜底状态机与 `sim_down` / `alert` 状态字段；已在目标链路时不重复切换。
  - `--status` 去掉 `task_installed`（已不用计划任务，避免无意义查询）。
- **集成** `auto_extend.py`：链接线程把 `alert` 写入统一日志（5 分钟去重）；`--status` 的 links 段新增
  `sim_down` / `alert`。
- **验证**：6 个模拟场景全部通过（SIM 掉线+Wi-Fi 好回退、强制 sim 回退、双链路断告警、正常不动、
  Wi-Fi 掉 SIM 好仍切 SIM、强制 sim 正常不抖）；py_compile 通过；真实 `--status` 输出干净。
- **文档**：`NETWORK-LINKS-COMPARISON.md` 新增「SIM 掉信号自动兜底」小节，README 索引同步。
