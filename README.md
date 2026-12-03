# CS80 便携屏 + 独立声道独立包（cs80b）

> 把 CS80 同时当作 **Windows 扩展显示器** 和 **可单独选择的立体声音箱**。
> 插上即用，拔线自动停止；整包拷到任意盘符都能跑。

`Windows 10/11` · `Python 3.13 自带` · `DDA 51–58 fps` · `60 Hz 面板上限`

## 核心特性

| 特性 | 说明 |
|---|---|
| 便携扩展屏 | 800×1280 虚拟屏，DDA 抓屏 + Cython 转换，实测 51–58 fps |
| 独立声道 | VB-CABLE 环回采集，应用声音单独走 CS80 喇叭，不与本地混音 |
| SIM + 双链路 | EC600U 插卡自动拨号，Wi-Fi 掉线切 SIM，恢复后自动切回 |
| 开箱即用 | Python、依赖、驱动全部随包，任意盘符跑一次 start-auto.bat |

## 快速开始

1. 克隆或下载整个文件夹到任意位置
2. 管理员运行 `install-driver.bat` 与 `install-audio-driver.bat`
3. 双击 `start-auto.bat`，之后登录自动运行

## 文档导航

- `README.md` — 完整文档
- `PERFORMANCE-60FPS.md` — 性能实测
- `LTE-SIM.md` — 上网配置
- `CHANGELOG.md` — 变更记录

---

把 CS80 同时当成：**Windows 扩展显示器** + **可单独选择的立体声音箱**。
插上设备 → 桌面自动扩展到 CS80 → 自动推画面；任何应用把声音输出到「CABLE Input」→ CS80 喇叭出声。拔线自动停止。

这个文件夹**完全独立**，不依赖 `C:\cs80` 或仓库其它目录：

- 自带便携 Python 3.13 x64 + pyserial、soundcard、numpy、lz4、mss、xxhash（`py\`、`vendor\`）
- 自带虚拟显示器驱动（`drivers\usbmmidd_v2\`，WHQL 签名）
- 自带虚拟声卡驱动（`drivers\vb-cable\`，VB-Audio Virtual Cable）
- 自带统一服务 `cs80_sound.py`（画面 + 音频共享一条 QDC1 串口）
- 自带自动检测守护 `auto_extend.py` 和全部 bat 脚本

整个文件夹拷到 U 盘 / 新电脑 / 任意盘符都能直接用，只需在新位置跑一次 `start-auto.bat` 重写登录自启路径。

> 今天（2026-11-27）的改动与最终配置速查：`SUMMARY-2026-11-27.md`。
> 详细实验数据见 `PERFORMANCE-60FPS.md`，逐项变更见 `CHANGELOG.md`。
> SIM 上网见 `LTE-SIM.md`；Wi-Fi / SIM 两条链路测速对比与自动互补守护见 `NETWORK-LINKS-COMPARISON.md`。
> Wi-Fi 假在线/掉线会自动切到 SIM、恢复后自动切回；切到 SIM 后若 SIM 没信号会立即回退 Wi-Fi，
> 两条链路都没网也不会彻底断网（已集成进开机守护，普通权限、无需 UAC）。

## 原理

```
Windows 桌面
  └─ usbmmIdd 虚拟显示器（800×1280）  ← Windows 认为这里有第二块屏
       └─ cs80_sound.py 抓这块屏
            └─ BGRA → BGR565 → LZ4 / 32×16 patch → QDC1 type 2/3/4/10 → COM 口

应用音频 → CABLE Input (VB-Audio Virtual Cable)   ← Windows 声音设置里可单独选
       └─ CABLE Output 环回采集 → 48k 立体声重采样到 16k 单声道 PCM16
            └─ QDC1 type 7/9 实时音频流 → 同一 COM 口 → CS80 喇叭
```

CS80 本身不是 USB 显示器/声卡，刷的是 QDisplay 固件，走私有 QDC1 协议，Windows 原生看不到它。
虚拟屏驱动负责让系统「有」这块屏，虚拟声卡负责让系统「有」这个输出设备，统一服务负责把像素和声音搬过去。

**显示和音频共用一条串口**：固件实测可在 PCM 流中穿插整帧 / patch，统一服务用一把锁把两类命令串行发送。
真机验证：播放 8 秒扫频音的同时推帧 40 个 patch、0 错误。

## 安装（换电脑只需一次）

1. 新电脑先装 USB 串口驱动（设备管理器里看不到 Quectel 串口时）：
   解压 `drivers\quectel-usb-driver.zip` 跑 `setup.exe`，然后拔插一次 Type-C。
2. 双击 `install-driver.bat`（管理员）。它会：
   - 停用并改为手动启动官方 `QDisplayDevice` 服务；
   - 安装 `drivers\usbmmidd_v2` 里的虚拟显示器驱动；
   - 登记 800×1280 等显示模式并启用虚拟显示器。
3. 双击 `install-audio-driver.bat`（会自动请求管理员）。它静默安装 VB-CABLE 虚拟声卡。
   装完后 Windows 声音设置里应出现：
   - 输出设备：`CABLE Input (VB-Audio Virtual Cable)`
   - 输入设备：`CABLE Output (VB-Audio Virtual Cable)`
   若没有，重启电脑后再跑一次。
4. 看到虚拟显示器与虚拟声卡都出现即可。

驱动许可见 `LICENSE-usbmmidd.txt`（虚拟屏）。

## 日常使用

双击 `start-auto.bat`：

- 第一次会往启动目录写 `CS80-Auto-Extend.cmd`，以后登录 Windows 自动后台运行；
- 每 2 秒检测 CS80，检测到后：确认虚拟屏 → `SetDisplayConfig(SDC_TOPOLOGY_EXTEND|SDC_APPLY)` → 启动统一服务；
- 统一服务同时开始推画面和采集虚拟声卡音频；
- 拔线后自动停止服务、把桌面切回单屏（不再留一块空白虚拟屏），CS80 约 5 秒回等待页；
  重新插上会自动恢复扩展拓扑并拉起服务，无需手动干预。

**让 CS80 响**：在 Windows 声音设置里，把想听的应用（音乐播放器、浏览器、游戏等）的输出设备选成
`CABLE Input (VB-Audio Virtual Cable)`，或直接把它设为系统默认输出设备。
这样这些声音只走 CS80 喇叭，不经过本地扬声器——即独立声道。
想同时本地也听，需要用 mixer 类软件把音频同时送到两个设备。

**让 CS80 用 SIM 卡上网**：板载 Quectel EC600U 有 SIM 卡槽和 USB ECM 网卡。
已开启**插卡即自动**（`lte_enabled=true`）：插上 SIM 后无需操作，守护每 15 秒检查并自动拨号/重拨，
拔卡自动断开。`lte-status.bat` 看状态，`lte-up.bat` / `lte-down.bat` 可手动干预。
自动拨号独立进程 + 90 秒硬超时，不会拖慢扩展屏和音频；脚本会自动启用模组 NAT（`nat/cid=1`，首次重启模组）、
激活 PDP（`CGACT=1,1`）和 ECM 承载，再绑定蜂窝网卡 IP 做公网 TCP 探测，`internet: true` 才算真正联网。
若只看到 `192.168.1.x` 但没公网，按 `LTE-SIM.md` 第 7 节核对 `nat_cid` / `pdp_active`。完整说明见 `LTE-SIM.md`。

其他脚本：

| 脚本 | 作用 |
|---|---|
| `status.bat` | 看当前状态：串口、显示器、服务进程、自启是否安装 |
| `stop-auto.bat` | 停掉守护进程和统一服务 |
| `install-driver.bat` | 首次安装 / 换电脑后安装虚拟屏驱动 |
| `install-audio-driver.bat` | 安装虚拟声卡驱动（自动提权） |
| `lte-status.bat` | 查看 SIM / 信号 / ECM 网卡状态 |
| `lte-up.bat` | 激活 SIM 蜂窝上网 |
| `lte-down.bat` | 断开蜂窝数据 |

也可以直接调自带 Python：

```bat
py\python.exe auto_extend.py --once        :: 只检测一次
py\python.exe auto_extend.py --daemon      :: 常驻
py\python.exe auto_extend.py --status      :: 状态 JSON
py\python.exe auto_extend.py --install     :: 只装登录自启
py\python.exe auto_extend.py --uninstall   :: 移除登录自启
py\python.exe auto_extend.py --quit        :: 停守护+服务
py\python.exe auto_extend.py --set fps=20  :: 限速 20 fps（0=不限速）
py\python.exe auto_extend.py --set audio=false  :: 关掉音频，只推画面
py\python.exe auto_extend.py --set volume=60    :: 设备启动音量 0..100
py\python.exe auto_extend.py --set lte_enabled=false :: 临时关闭插卡自动拨号（改回 true 即恢复）
py\python.exe cs80_lte.py --set apn=cmnet       :: 设置 SIM 的 APN（见 LTE-SIM.md）
```

直接跑统一服务（不走守护）：

```bat
py\python.exe cs80_sound.py --com COM20 --mode smart --audio-device "CABLE Input" --volume 60
py\python.exe cs80_sound.py --no-audio     :: 只推画面
py\python.exe cs80_sound.py --no-dda       :: 禁用 DDA，回退 GDI/mss 对比
py\python.exe cs80_sound.py --no-batch-ack :: 整帧逐条等 ACK 对比
py\python.exe cs80_sound.py --no-display   :: 只做音频
```

配置项存在 `~/.cs80_panel/auto_extend.json`：`poll_seconds`、`mode`（smart/lz4/full）、`fps`、
`monitor_index`（-1 自动挑 800×1280）、`monitor_width/height`、`audio`（true/false）、
`audio_device`（默认自动找 CABLE）、`volume`（0=保持设备当前值）、`stop_repo_host`
（默认 false；只有机器上还有别的 CS80 客户端抢口时才需要开）、
`restore_topology_on_unplug`（默认 true；拔线时切回单屏，重插自动恢复扩展）、
`cursor`（默认 true；鼠标周围 48px 每帧逐像素判脏，避免降采样漏掉指针）、
`diff_step`（4）、`diff_full_every`（15）、`capture_idle_ms`（4；DDA 无新帧时的轮询间隔，调小降延迟但增 CPU）、`full_threshold`（200）、
`batch_max_bytes`（0=整帧一律逐条 ACK，防大帧超时闪回等待页；>0 为批量 ACK 的整帧负载上限）、
`lz4_mode`（fast；可选 high_compression/default，视频渐变帧 fast 快 27 倍）、
`dither`（true）、`cython`（true）、`latency`（true）。

CPU 占用异常时先看任务管理器按 CPU 排序：守护+服务正常只占 0.1 核左右；若整机 100%，
通常是 WorkBuddy/浏览器等前台程序占满核心，可在测试或看视频前关闭无关会话与标签页。
服务自身的 DDA 空转已从 1ms 轮询改为 4ms（默认），避免抓屏线程单独吃满一个核。

### 鼠标手感优化（默认已开启）

DXGI 抓帧本身包含鼠标指针，但 `diff_step=4` 的降采样会漏掉快速移动的小指针，漏检后原来要等
最多 `diff_full_every=15` 帧（约 280ms）的兜底才补上，手感就是“指针卡顿/拖影”。现在对指针周围
48px 每帧做精确比较，漏检立即补回。连续移动鼠标实测：端到端 p95 从 64–109ms 降到 35–67ms，
p50 基本不变（约 19ms），帧率约 35–38fps。

想再激进一点（更低延迟，代价是帧率和渐变色质）：

```bat
py\python.exe auto_extend.py --set diff_full_every=3 dither=false
py\python.exe auto_extend.py --quit
start-auto.bat
```

想完全关掉鼠标区域补检做 A/B：`--set cursor=false`（同样要重启守护）。

**内容密集窗口（微信/浏览器）里的鼠标**：除指针补检外，还需把 `full_threshold` 从 40 提到 200，
否则悬停高亮一次改 60–100 个 tile 就会误触发整帧。默认已改好，实测 10 秒：推帧 300→470、
端到端 p50 19.1→18.0ms、p95 112→35ms；`VERIFY` 回读哈希一致。

### 视频播放卡顿 / 退回「QDisplay 等待连接」（已修复）

症状：播放视频时画面停滞，或整屏闪回「等待连接」。根因是**整帧批量 ACK 在大帧下超时**：
批量连续写 6 包时，若整帧负载过大（噪点/纹理密集帧压不动、走 4×512KB 裸块 ≈ 2MB），
固件接收不过来 → `BAD_HASH`/`BAD_STATE`/3 秒超时（`status=8`）→ 屏幕闪回等待页；
原代码失败后只 sleep 重试、不清串口残留/不重置影子缓冲，导致连续错位直至显示线程退出。

修复（已内置，无需设置）：
- **整帧一律逐条 ACK**（`batch_max_bytes=0`）：patch（高频小数据）不变；整帧（低频大数据）
  改成逐条等 ACK，实测 40 秒噪点/混合视频压测 **0 错误、无停滞**，渐变视频延迟几乎不变（p50≈55ms）。
- **失败自愈**：任何推帧失败都会 resync（清缓冲+重新 HELLO）+ 重置影子缓冲，下一帧推完整整帧重建，
  不再累积坏状态。
- 想验证批量 ACK：`--set batch_max_bytes=1048576`（大帧会重现超时，仅用于 A/B，不建议日常用）。

大块运动走整帧的阈值现为 `full_threshold=200`（脏 tile 超过 200 才推整帧）。原先 40 时，
鼠标划过微信等内容密集窗口会触发 60–100 个 tile 的悬停重绘，被误判成“大块运动”改推整帧，
每次约 90–110ms，鼠标明显一卡一卡；改成 200 后这些变化走局部补丁，实测 10 秒推帧从 ~300 帧
升到 ~470 帧、端到端 p95 从 112ms 降到 35ms。视频/全屏运动脏 tile 远超 200，仍然自动走整帧，
不受此改动影响。

**让视频更流畅真正有效的参数**（渐变密集画面实测，详见 PERFORMANCE-60FPS.md 第十三节）：
- **默认 `lz4_mode=fast`**（已设好，无需动）：整帧每帧要压 4 次 LZ4，原 `high_compression`
  对渐变/纹理慢 27~60 倍；换 `fast` 后真机推帧 +25~40%、p50 低 10~20ms，传输量几乎不变。
  想回退做 A/B：`--set lz4_mode=high_compression`（重启守护）。
- 纯色/静态画面两种模式无差异，`fast` 不会带来副作用。

以下参数**对视频无效，不要调**（详见 PERFORMANCE-60FPS.md 第十一/十二节）：
- **不要**用 `--set fps=24`：p50 延迟翻倍（~18ms→~35ms）、帧率降到 1/3、p95 无改善。保持 `fps=0`。
- **不要**为视频单独调 `full_threshold`：视频脏 tile 远超 200，40/200 都自动走整帧，
  帧率/延迟相当；200 只是额外解决了鼠标划过复杂窗口时的误触发（见上文），保持 `200`。
- **不要**改 `mode`：视频本就走整帧，`mode=full/lz4` 跳过 diff 省不下多少。
- 面板是单缓冲、无 vblank 同步的 60Hz MIPI-DSI，极快运动的轻微撕裂/拖影属硬件上限；
  全屏视频 ~15fps 是 LZ4 + D-cache clean + DSI 提交的综合限制，只能从片源侧（降分辨率/码率）缓解。

### 插拔自动恢复（已内置，无需额外设置）

`--daemon` 每 2 秒检测一次 COM 口，完整闭环：

1. **插入** → 等串口可用 → 设扩展拓扑 → 拉起统一服务；
2. **拔线** → 停服务并等进程真正退出 → 切回单屏拓扑（`SDC_TOPOLOGY_INTERNAL`）；
3. **重插** → 重新设扩展拓扑 → 再次拉起服务；
4. **服务意外崩溃** → 下一轮检测自动重启；
5. **守护单独重启（服务仍在）** → 重新断言一次扩展拓扑，不重启服务、不打断音频；
   即使期间被 Win+P / 睡眠改成单屏也会自动恢复。

若虚拟屏被单屏拓扑临时隐藏，守护会先试一次 `SetDisplayConfig(EXTEND)` 让它回来，
不需要管理员权限；只有驱动真丢了才回退到 `enableidd`（那一步需要管理员）。

多物理屏机器若不想让拔线改动桌面布局，可关掉拓扑恢复（改完需重启守护才生效）：

```bat
py\python.exe auto_extend.py --set restore_topology_on_unplug=false
py\python.exe auto_extend.py --quit
start-auto.bat
```

> `--stop` 只停推帧服务，守护仍在，约 2 秒后会重新拉起；要完全停止用 `--quit`。

### 只用画面、不接音频（`--set audio=false`）

默认 `audio=true`，守护拉起统一服务 `cs80_sound.py`，画面和音频一起走。如果暂时不想让 CS80 出声
（例如没装虚拟声卡、只想当纯扩展屏、或想省一点 CPU），把音频关掉即可：

```bat
py\python.exe auto_extend.py --set audio=false
py\python.exe auto_extend.py --quit        :: 停掉正在运行的守护+服务
start-auto.bat                             :: 重新用新配置启动
```

关掉后守护改用旧的 `cs80_ext.exe` 推帧器，**只推画面**：不打开虚拟声卡、不采集音频，日志写在
`~/.cs80_panel/cs80_ext.log`（统一服务的日志是 `cs80_sound.log`）。

想恢复声音时改回 `true`，同样要重启守护才生效：

```bat
py\python.exe auto_extend.py --set audio=true
py\python.exe auto_extend.py --quit
start-auto.bat
```

> 注意：`--set` 只写配置文件，**不会重启已在运行的守护**。改完必须 `--quit` 再启动一次（或重新跑
> `--daemon`），新配置才会被读取。改完可用 `status.bat` 或 `py\python.exe auto_extend.py --status`
> 确认 `audio` 当前值。

## 实测性能

| 场景 | 结果 |
|---|---|
| 静态桌面 | ~29 fps（画面没变化就不传） |
| 鼠标持续移动 / 打字 | ~21 fps，每轮 45 ms，零错误 |
| 本机 5 秒验证 | 15.9 fps，1 整帧 + 79 局部 patch，0 错误 |
| 画面 + 音频并发 | 8 秒扫频音 + 40 patch，0 错误 |
| 全屏视频 / 游戏 | 不适合；大面积逐帧变化会回落到整帧压缩，约 10 fps |

统一服务默认智能模式：整帧 LZ4 分块压缩 + 局部 32×16 patch + 无变化跳过；`--fps N` 可限速省 CPU。

### 关于提到 60fps：瓶颈实测与结论

对推帧链路逐段打点（2026-11-27，本机实测）后确认，**60fps 在当前架构下不可达**，瓶颈不在固件或串口：

| 环节 | 实测耗时 | 说明 |
|---|---|---|
| 串口 ACK 往返（优化前） | 100 ms | `_ack()` 用 `read(256)` 等 50ms 超时 ×2，**已修复为轮询，现 0.8 ms** |
| 固件 PATCH 处理能力 | 152 cmd/s | 远超 60fps，完全不是瓶颈 |
| 串口波特率 115200→3Mbps | 13.6→14.7 fps | 提波特率几乎无用，证实串口不是瓶颈 |
| **GDI 抓屏（800×1280）** | **32–52 ms** | **真正瓶颈**：即使降到 64×64 也要 16.67 ms |
| BGR565 转换 | 22 ms（查表法，已优化） | 原生 GDI + 查表已是最优 |

关键点：GDI `BitBlt` 有 **16.67 ms 固定节拍**（一次 vsync），与抓屏区域大小无关——降分辨率换不来 60fps。

**2026-11-27 续：已改用 DDA 抓屏，无需换虚拟显示驱动。** 实测 Amyuni 虚拟屏在 DXGI 里是
`\\.\DISPLAY16`（`USB Mobile Monitor Virtual Display`，`Device[0] Output[1]`），可被 Desktop Duplication
正常抓取：`dda_probe.py --output 1 --compare-gdi --move-cursor` 测得 DDA 55.3 fps / 5.5 ms 一次，
GDI 41.3 fps / 24.2 ms 一次。`cs80_sound.py` 现在优先用 DDA，失败才回退 GDI / mss；`--no-dda` 可对比旧路径。

已落地的优化：修复 ACK 等待 bug（100ms→0.8ms）、DDA 抓屏替代 GDI、**Cython BGR565 加速**（`--no-cython` 可对比）、
整帧 6 条命令批量收 ACK（`--no-batch-ack` 可对比）、shadow buffer 原地复用（patch 不再复制两次 2 MB）、
**抓屏与推帧解耦**（`--no-decouple` 可对比）、**diff 降采样**（`--diff-step` 可调）。

**抓屏/推帧解耦**：抓屏线程按 DDA 自然节奏取帧，写入单槽缓冲（新帧覆盖旧帧）；推帧线程独立消费，
不再「抓一帧→推完→再抓下一帧」。这样推帧期间（patch 生成 + 串口 ACK，约 45 ms）DDA 仍持续取帧，
消除采样空窗；单槽覆盖保证低延迟，不积压过期画面。真机 `VERIFY` 哈希一致、零错误：

| 模式（5 秒，鼠标持续移动） | 推帧帧率 | 抓屏帧数 | 覆盖丢弃 |
|---|---|---|---|
| 解耦（默认） | **21.4 fps** | 109 | 1 |
| 旧单线程（`--no-decouple`） | 16.2 fps | — | — |
| 解耦 + 音频并发 | 17.8 fps | 91 | 0 |

画面变动时实测约 **16–21 fps、零错误**，并用 `VERIFY` 回读设备 framebuffer 哈希与本地逐字节一致。

**diff 降采样（默认 step=4）**：smart 模式判断脏 tile 时，每个 tile 内每隔 4 像素采样一次，
全量 1.9 ms → 0.47 ms。`--diff-step 1|2|4|8` 可调，`--diff-full-every N`（默认 15）定期做全量
diff 兜底；若降采样判定「无变化」但整帧哈希不同，会立即全量复核。两层兜底保证细线/小字不漏检
（已用单像素变化场景验证 shadow 与期望逐字节一致）。真机对比（5 秒鼠标移动，`VERIFY` 均一致）：

| `--diff-step` | 推帧帧率 | 兜底触发 |
|---|---|---|
| 1（全量） | 20.5 fps | 0 |
| **4（默认）** | **21.4 fps** | 7 |
| 8 | 21.0 fps | 7 |

收益有限（约 +1 fps），因为当时真正的瓶颈是 **bgr565 转换约 25 ms/帧**：纯 numpy 的查表法、
位运算法、2-lut 法实测都在 27–38 ms，已到该实现极限。

**Cython 加速的 BGR565（默认启用）**：`vendor/bgr565.pyd` 用 C 指针逐像素转换，
实测 2.9–4.6 ms，比 numpy 的 22–27 ms 快约 6 倍；缺失时自动回退 numpy。
`--no-cython` 可关闭做 A/B 对比。真机端到端（5 秒鼠标移动，`VERIFY` 均一致）：

| 模式 | 推帧帧率 | 抓屏帧率 | 覆盖丢弃 |
|---|---|---|---|
| **Cython（默认）** | **53.7–58.7 fps** | 55–60 fps | 6 |
| numpy（--no-cython） | 23.2–24.7 fps | 23–25 fps | 1 |
| Cython + 音频并发 | 52.9 fps | 55.0 fps | 11 |

**至此已接近 60fps 上限**。两端都锁在 60Hz：Windows 虚拟屏是 Amyuni IddCx 驱动硬编码
（120Hz 返回 `DISP_CHANGE_BADMODE`），CS80 **面板物理刷新率也是 60Hz**（MIPI-DSI 2 lane /
驱动 IC SC7705 / 固件 `FrameRate=60`，官方说明书不标刷新率；改刷新率会因 DSI PLL 不重算而黑屏）。
因此换高刷虚拟显示驱动无意义——面板只认 60Hz，推再快屏上也显示不出来。抓屏线程 cap 稳定 55–60fps，
剩余 ≈6 帧/5 秒的单槽覆盖是高帧率下「只推最新态」的正常取舍。

**端到端延迟打点（默认开启）**：从 DDA 抓到新帧到该帧最后一个 QDC1 ACK 返回，拆成「排队」
（帧在单槽里等推帧线程）与「推送」（BGR565 + diff + 串口）两段，只统计实际推送成功的帧。
每 10 秒输出一次 p50/p95/max 到 `cs80_sound.log`，格式如
`延迟(ms) n=566 端到端 p50=8.3 p95=18.6 max=132.6 | 排队 p50=0.3 p95=0.9 | 推送 p50=7.8 p95=18.0`；
`--no-latency` 可关闭。实测（10 秒窗口，`VERIFY` 均一致）：

| 模式 | 端到端 p50 / p95 | 排队 p50 | 推送 p50 |
|---|---|---|---|
| 解耦（默认） | 8.3 / 18.6 ms | 0.3 ms | 7.8 ms |
| 解耦 + 音频并发 | 7.7 / 18.0 ms | 0.4 ms | 7.2 ms |
| 旧单线程（`--no-decouple`） | 6.0 / 13.9 ms | 0 | 6.0 ms |

延迟主要来自推送链路，排队等待几乎可忽略——单槽覆盖没有造成积压。p95 < 19 ms，端到端体验达标，
不需要为延迟再做优化。

**5 分钟长稳压力测试**（显示+音频并发、鼠标持续移动、每 30 秒采样）：QDC1 命令 18080 条、
ACK 错位 0、推送错误 0、`VERIFY` 10/10 一致；RSS 全程稳定在 67–70 MB 无增长（无内存泄漏），
推帧稳定在 46–56 fps，延迟 p50=9.5 / p95=35.1 ms。另验证强杀服务后守护约 2 秒自动重建拓扑
并拉起新进程，COM20 能正常释放与重占。结论：长稳与异常自愈均已验证通过。

**串口带宽基准**（独占 COM20）：纯 ACK 往返 0.91 ms（1103 cmd/s），典型 PATCH 2.4–2.6 ms，
有效载荷上限约 7.5 MB/s；60 fps 下典型帧 patch 仅 26 B–4 KB，串口占用 <1%，远未饱和。
音频并发时 PATCH 仅 +7.4% 耗时、p95 3.5→4.6 ms，RLock 争用可忽略。
早期「152 cmd/s 上限」是修复 ACK 等待 bug 之前的旧结论，已作废。详见 `PERFORMANCE-60FPS.md`。

**BGR565 抖动着色（默认开启）**：565 只有 5/6/5 位，渐变会出现色带。Cython 转换里加了 8×8 Bayer
有序抖动，在量化前给每像素加一个位置相关的 ±半步长偏移，打散色带。纯黑/白/三原色端点不受影响，
灰度渐变色阶从 64 级提升到 126 级。抖动是确定性的（同位置同颜色结果恒定），静止画面不会额外产生
patch。代价是转换 2.8→5.2 ms/帧、真机推帧约 55→51 fps，仍在流畅区间；`--no-dither` 可关闭做 A/B。
抖动开/关两组 `VERIFY` 均一致（设备与主机 framebuffer 逐字节相同）。
**不影响音质**：抖动增加的是串口锁外的 CPU 计算，不占音频 PCM 通道；显示+音频并发实测 PCM 块间隔
p50/p95 在抖动开/关下几乎一致（100 vs 100 ms / 115 vs 117 ms）、ACK 超时 0。详见 `PERFORMANCE-60FPS.md`。

> 构建说明：`bgr565.pyd` 已随包提供，运行时不需要编译器。若要重编译，源码是 `bgr565.pyx`，
> 用 `python _build_bgr565.py`（需临时 pip 装 Cython + ziglang，本机无 MSVC）。重编译前需先
> `--quit` 停掉守护/服务，否则 pyd 被占用会导致链接失败。

音频链路：48 kHz 立体声环回 → 16 kHz 单声道 PCM16（soundcard 自动重采样）→ 每 100 ms 一块（3200 字节）
→ QDC1 type 9，回包逐块确认。静音段也持续发送以保持流不断。

本包只做扩展屏 + 独立声道，不含 Agent 看板、浏览器组件编辑器。官方 `QDisplay.exe`
托盘/守护如果还在跑会独占串口，需要先退出，否则守护会跳过并记录日志。

## 排障

先看 `~/.cs80_panel/auto_extend.log`、`~/.cs80_panel/cs80_sound.log`。

| 现象 | 处理 |
|---|---|
| 日志说找不到 800×1280 虚拟屏 | 管理员运行 `install-driver.bat`；或 `drivers\usbmmidd_v2\deviceinstaller64.exe enableidd 1` |
| 声音设置里没有 CABLE Input | 管理员运行 `install-audio-driver.bat`，装完重启 |
| 日志说找不到音频环回设备 | 确认 `CABLE Output` 出现在录音设备里；或用 `--audio-device` 指定 |
| 有声音但 CS80 不出声 | 检查设备音量（`--volume`）；确认应用输出设备选的是 CABLE Input |
| 日志说 COM 口被占用 | 退出官方 `QDisplay.exe` 或其它占用 CS80 串口的程序 |
| CS80 显示等待页 | 服务没跑；看 `cs80_sound.log` 里握手/错误行 |
| 画面方向不对 | 显示设置里把虚拟屏设为「纵向」；CS80 原生 800×1280 |
| 想恢复官方上位机 | 管理员运行 `restore_helper.ps1` |
| 换电脑后自启指向旧路径 | 在新位置双击 `start-auto.bat`，它会重写启动项 |
