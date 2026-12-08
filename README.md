# 加速器自动刷广告脚本

> 原名 `etalien-toolkit`。**只在外星仔加速器（ETAlien Booster）上测试过，仅供测试与学习使用。**

> 把「外星仔加速器」每天两个纯手动、纯重复的活儿交给脚本：
> **① 在 MuMu 模拟器里自动看完当天所有广告、把可暂停时长刷满；② 在 PC 端客户端退出/锁屏/关机/长时间不动时自动暂停计时。**
>
> Windows 10/11 · Python 3.10+ · 基于 uiautomator2 + adb 的界面自动化 · MIT

---

## ⚠️ 先读这一段：免责声明

- 本项目**不是**官方工具，与「外星仔加速器」及其运营方没有任何关系。
- **测试范围**：仅在外星仔加速器的 Windows 客户端 `1.27.11` + MuMu 模拟器 12 + App `3.18.11` 上实测通过。其它加速器、其它客户端版本、其它模拟器**都没有测试过**，不保证能用。
- **仅供测试与学习**：请只用自己的账号、在自己的机器上跑，不要拿去批量分发或当作产品使用。
- 自动化操作可能违反该产品的**用户协议（ToS）**，存在账号被风控、限制或封禁的可能；这一风险完全由使用者自己承担。
- 仅用于**个人学习、自动化测试与界面研究**。请勿用于商业用途、批量养号或任何形式的牟利。
- 代码依赖客户端/服务端的**非公开接口**，对方随时可能改版导致失效；本项目不保证任何时间点的可用性。
- 请使用**自己的账号**，不要分享 token、设备 ID（`dvc`）等凭据 —— 仓库里不包含任何凭据，`.gitignore` 已排除 `output/` 与 `config.json`。

---

## 这个项目能做什么

### 一、模拟器端：自动刷满当天的可暂停时长

App 的「免费时长」靠看激励视频广告兑换，档位是：

| 阶段 | 次数 | 每次奖励 | 小计 |
|---|---|---|---|
| 阶段一 | 9 次 | +20 分钟 | 3 小时 |
| 阶段二 | 3 次 | +30 分钟 | 1.5 小时 |
| 加油包 | 9 次 | +10 分钟 | 1.5 小时 |
| **合计** | **21 次** | — | **6 小时** |

脚本会：拉起模拟器 → 连 adb → 注入 OAID → 进 App → 找到「看广告」入口 → 点开广告 → 自动处理各种弹窗/浮层/落地页 → 到时间点「跳过」或「残忍离开」→ **回接口核对时长是否真的到账** → 间隔 2.5~3.5 分钟开始下一轮，直到三档全部刷满或连续失败。

全程无人值守，日志每几秒一行，卡在哪一步一眼能看出来。

### 二、PC 端：退出客户端时自动暂停计时

`guard.py` 是一个常驻小守护：检测到**客户端退出、关机/注销、锁屏、或空闲超过阈值（默认 15 分钟）**，就调用接口把计时暂停，避免「人不在电脑前，时长白白烧掉」。

---

## 相对上游版本改了什么

本仓库在上游基础上做了大量**实测驱动的加固**，每一条都对应一个真实踩过的坑：

| 改动 | 解决的问题 |
|---|---|
| **专属 adb server 端口 5038** | MuMu 启动实例时会重启 adb server；若与其它工具（如 ASUS GlideX 自带的旧版 adb）共用 5037，会互相杀 server，表现是「每次调用都 daemon not running、devices 永远为空」。改成专属端口 + 自己拉起 server 后彻底稳定。 |
| **`procs.run()` 改用临时文件收输出** | adb 会 fork 常驻 daemon 并继承管道写端；超时杀掉 adb 后 `subprocess.run` 再 `communicate()` 会**永久阻塞**，看起来像卡死。改为写临时文件 + `taskkill /F /T` 杀进程树。 |
| **就绪等待带心跳 + 自动回退设备** | 老版本等 adb 时 4 分钟零输出（用户以为死了）。现在每轮打印 `[N s] connected to ... (devices: ...)`，并且配置的 `127.0.0.1:16384` 连不上时自动退到已就绪的 `emulator-5554`。 |
| **识别并点「残忍离开」** | 广告播完后会盖一层「点击进入浏览 5 秒 / 机会只有一次」的弹窗，不点它就会一直挂着。现在 25 秒后自动点掉，单轮耗时从 120 秒降到 ~40 秒，**且照样计费**。 |
| **落地页自我了断** | 广告播完跳到 WebView 落地页，断网时显示「网页无法打开」且 Activity 永不退出。现在检测到落地页就点左上角关闭/按返回，立刻收工。 |
| **「点进别的应用看看」类广告跳过** | 见下文《特殊情况》第 3 条。 |
| **无填充（1010）不再干等** | 广告 SDK 有 150 秒请求频率窗口，请求太密会返回「无广告填充」。现在轮次间隔 150~210 秒，无填充时先等 30 秒再请求、等够 60 秒仍无才放弃。 |
| **无填充不计入每日尝试次数** | 老版本每轮开始就 +1 次尝试，6 次空跑就把当天名额用光。现在只有**真的看到广告**才计数。 |
| **单实例锁** | 两个窗口同时跑会互杀 adb server（实测过一次），现在第二个窗口直接提示退出。 |
| **`--diagnose` 一键现场** | 连不上/刷不动时跑一次，把 adb、端口、模拟器、凭据、今日状态、日志尾巴全打出来。 |
| **启动前退回主界面** | 上一轮异常退出会把前台留在广告页，导致下一轮找不到入口。现在启动后检查 Activity，不在主界面就先关落地页、再 `am start` 主界面。 |

---

## 环境要求

- **Windows 10 / 11**（用了 `taskkill`、`win32` 相关调用）
- **Python 3.10+**（开发与实测环境 3.12）
- **MuMu 模拟器**（实测 MuMu 12 / Android 15 内核，安装路径形如 `D:\游戏\MuMuPlayer\nx_main`）
- 模拟器内已安装并**登录**「外星仔加速器」App（包名 `com.etalien.booster`）
- 能连到 App 的接口（需要 App 能正常联网）

依赖只有两个：`uiautomator2`、`pywin32`（后者仅 PC 端守护需要）。

---

## 安装

```powershell
git clone <本仓库地址> etalien-toolkit
cd etalien-toolkit

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 国内网络慢可以换镜像
# .\.venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

> **首次运行会下载 `u2.apk`**（uiautomator2 的设备端 agent，约 3.7 MB）。如果卡住或失败，可手动下载后放到
> `.venv\Lib\site-packages\uiautomator2\assets\u2.apk`。

然后把 `config.example.json` 复制成 `config.json`，填上自己机器的路径（见下一节）。`config.json` 已被 `.gitignore` 忽略，不会误传。

---

## 配置 `config.json`

| 字段 | 必填 | 说明 |
|---|---|---|
| `mumu_manager` | ✅ | `MuMuManager.exe` 绝对路径，形如 `<MuMu 安装目录>\nx_main\MuMuManager.exe` |
| `adb_path` | ✅ | MuMu 自带的 `adb.exe`，形如 `<MuMu 安装目录>\nx_main\adb.exe` |
| `mumu_vmindex` | ✅ | MuMu 多开实例序号，主实例是 `"0"` |
| `venv` | ✅ | 本项目 `.venv` 的绝对路径（PC 端守护靠它加载 `pywin32`） |
| `serial` | ✅ | adb 设备序列号，MuMu 一般是 `127.0.0.1:16384`（也常见 `emulator-5554`，两者都可，脚本会自动回退） |
| `oaid` | ✅ | 任意 UUID，形如 `7f3c2a10-8d64-4b1e-9a57-2c6d1f0b4e83`。用来伪装成一台「干净」的 OPPO 系设备读 OAID |
| `mumu_boot_timeout` | ❌ | 等模拟器 adb 就绪的上限秒数，默认 240 |
| `idle_minutes` | ❌ | PC 端守护判定「人不在」的空闲分钟数，默认 15 |
| `run_budget` | ❌ | 单次运行总时长上限（秒），默认 5400（90 分钟） |
| `adb_server_port` | ❌ | 专属 adb server 端口，默认 5038。一般不用改 |

`serial` 用哪个？在 `adb devices` 里看到的、状态为 `device` 的那个就是。MuMu 同时暴露 `127.0.0.1:16384` 和 `emulator-5554`，配哪个都行。

---

## 用法

### 方式一：双击菜单（推荐）

仓库根目录的 **`外星仔一键工具.ps1`**：右键「使用 PowerShell 运行」，或给它建个快捷方式。

```
1  刷今天的加速时长（自动看广告，无人值守）
2  查看今天的进度和剩余时长
3  查看 PC 端「退出自动暂停」守护状态
4  诊断（卡住 / 连不上 / 报错时先跑这个）
5  打开运行日志
6  停止正在跑的刷时长（随时可停，进度不丢）
7  退出
```

也可以带参数直接执行，方便挂计划任务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\外星仔一键工具.ps1 -Action run
# 可选：run / state / guard / stop / diag
```

> ⚠️ 这个 `.ps1` 必须存为 **UTF-8 with BOM**，否则 Windows PowerShell 5.1 会按 GBK 解析，报「字符串缺少终止符」之类的语法错误。

### 方式二：命令行

```powershell
# 刷今天的额度（--keep-emulator 跑完不关模拟器；--manual 忽略每日尝试上限）
.\.venv\Scripts\python.exe src\scripts\adwatch.py --keep-emulator --manual

# 只看进度，不碰模拟器
.\.venv\Scripts\python.exe src\scripts\adwatch.py --state

# 只走流程不点广告（排查用）
.\.venv\Scripts\python.exe src\scripts\adwatch.py --dry-run

# 一键诊断
.\.venv\Scripts\python.exe src\scripts\adwatch.py --diagnose

# 查剩余时长（需要已抓到凭据）
.\.venv\Scripts\python.exe src\tools\etapi.py duration
```

`adwatch.py` 主要参数：

| 参数 | 作用 |
|---|---|
| `--rounds N` | 最多跑 N 轮（默认按三档总额度跑到满） |
| `--keep-emulator` | 结束后不关闭模拟器 |
| `--force` | 忽略「今天已跑过 N 次」的上限 |
| `--manual` | 同上，用于手动点击场景（启动器菜单 1 用的就是它） |
| `--dry-run` | 只连接、起 App、看界面，不点广告 |
| `--diagnose` | 打印环境现场，退出 |
| `--state` | 打印今日进度，退出 |
| `--stop` | **叫停正在跑的实例**：先让它自己收工（写状态、关模拟器），8 秒不退才强杀进程树 |
| `--no-update` | 跳过 App 自更新 |

---

## 特殊情况：脚本会怎么处理

1. **额度刷新时间** —— 每天 **0 点**刷新。
2. **广告播完盖一层「点击进入浏览 5 秒 / 机会只有一次」** —— 25 秒后自动点「残忍离开」，**实测照样计费**（每轮 +20 分钟）。
3. **「点进别的应用看看」类广告** —— 判定：前台跳到非本 App、且不在广告 SDK 白名单里；或 30 秒内出现「打开应用看看 / 立即打开 / 下载并安装」等文案。命中就连按返回退回主界面，本轮记为「跳过」，立刻重新点「看广告」换下一条素材（每轮最多跳 3 条，避免高频请求触发限流）。**25 秒之后才跳的不算**，因为曝光已经成立，退出反而可能不计量。
4. **「今日广告已看完，请明日再来」** —— 识别到这句就判定当天收工，不再空转。
5. **广告无填充（logcat 里 `respondBean.code = 1010`）** —— 联盟有 150 秒请求窗口；脚本先等 30 秒重试，仍无就等到 60 秒，再不行就结束本轮，**且不计入每日尝试次数**。
6. **上一轮异常退出，前台停在广告页** —— 下一轮启动后会先关落地页、`am start` 回主界面再找入口。

---

## 常见问题

**Q：一直「等待模拟器 adb 就绪」，是不是卡死了？**
不是。现在每轮都会打印心跳（`[30s] connected to ... (devices: ...)`）。如果 30 秒还没有设备，看输出里的诊断行：端口没人监听会自动 `MuMuManager control launch` 拉起模拟器；超过 240 秒才判定失败。

**Q：报 `AdbConnectionError: [WinError 10061] 目标计算机积极拒绝`？**
说明客户端连的 adb server 端口上没有服务。本仓库已把 adb server 固定到 5038 并自己拉起，且 `adbutils` 认的是环境变量 `ANDROID_ADB_SERVER_PORT`（不是 `ADB_SERVER_SOCKET`），代码里两个都设了。若仍出现，检查是否有别的工具在抢 5037（ASUS GlideX、手机助手、Scrcpy 等）。

**Q：`adb devices` 一直是空、日志里每次都是 `daemon not running; starting now`？**
两种原因，都已内置处理：
① **两套 adb 互杀** —— 不同版本的 adb 检测到 server 版本不一致就会杀掉对方（典型是 ASUS GlideX 31.x 与 MuMu 36.x 共存）。本项目固定用专属端口 5038，不碰公用的 5037。
② **adb 服务端启动时写不了 `%TEMP%\adb.log` 就自杀** —— 表现为客户端反复 `daemon not running`、`devices` 永远为空，等满 240 秒。本项目把 `ANDROID_ADB_LOG_PATH` 指向 `output\adb_daemon.log`，并在 `%TEMP%` 不可写时把 `TEMP/TMP` 换到 `output\_tmp`；起不来时还会打印 `output\adb_daemon.log` 最后 10 行。

**Q：一直提示「外星仔 15 秒没上前台（前台是 app.lawnchair）」/「✗ 三次都没能把外星仔拉到主界面」？**
这是 MuMu 的**「应用保活」**造成的：开着它时，MuMu 会给每个新启动的 App 分配一块独立虚拟屏（`mumuscreenNNN`，displayId 是 2、3、4…），而 adb 的 uiautomator 只能看到 displayId=0（MuMu 桌面），所以脚本怎么拉都「看不见」App。拿其它游戏做对照也会被分到新屏，不是本 App 的问题。
脚本现在开跑前会自动执行 `MuMuManager.exe setting -v 0 -k app_keptlive -val false`（注意 `-val` 只认 `false`，写 `0` 会报 `player setting value invalid`）。**改完必须把 MuMu 完全退出再打开**。也可以在 MuMu 里手动关：设置 → 其他 → 应用保活。
顺带一提：若 `resolution_mode` 是 `tablet.1`，冷启动会固定 1920×1080 横屏，建议改成 `phone.1`（1080×1920）。

**Q：模拟器要不要先手动打开？**
不用。脚本会自己拉起（也支持冷启动，冷启动时会有一段「MuMu 主程序 90s 内未就绪」的噪音警告，但实例通常 10 秒就起来了，可以直接忽略）。

**Q：为什么刷几轮后就没有广告了？**
两种可能：① 今天额度真的刷满了（`--state` 会显示三档进度）；② 请求太密被联盟限流（1010）。等十几分钟再跑即可。

**Q：跑完会自动关模拟器吗？**
默认会（`emulator.shutdown()`）；加 `--keep-emulator` 就保留。

**Q：需要管理员权限吗？**
刷广告不需要。PC 端守护如果要读客户端内存里的凭据（`etapi.py scan`），需要 UAC 提权。

**Q：会不会封号？**
见顶部免责声明。脚本刻意放慢了节奏（轮次间 150~210 秒随机、单轮内 25 秒真实观看、失败即退），但它终究是自动化，**风险自担**。

---

## 目录结构

```
.
├── 外星仔一键工具.ps1        # 控制台菜单启动器
├── config.example.json       # 配置模板（复制为 config.json）
├── requirements.txt
├── docs/                     # 方案说明、PC 端守护、模拟器安装指南、使用说明
└── src/
    ├── etalien/
    │   ├── adwatch/          # 看广告刷时长：adb / ui / runner / state / emulator
    │   ├── api/              # 接口：凭据、传输、设备信息、内存扫描
    │   ├── timeguard/        # PC 端退出自动暂停守护
    │   ├── config.py         # 配置读取（config.json）
    │   ├── logs.py           # 日志
    │   └── procs.py          # 子进程封装（防管道死锁）
    ├── scripts/              # adwatch.py / guard.py 入口
    ├── tools/                # etapi.py（接口调试）/ probe.py（界面探针）
    └── test/                 # 单元测试（python -m unittest discover -s src/test -t src）
```

---

## 更新日志

### v1.1.2（2026-12-08）
- 新增 **中途停止**：菜单 6 或 `--stop`，先写停止标记让实例在下一个等待点收工（状态落盘、按需关模拟器），8 秒不退才 `taskkill /F /T` 强杀；每轮都存过进度，强杀也不丢额度。
- 所有长等待（无填充 160 秒、轮次间隔、重试前）都改成可打断的 `_sleep()`，不再出现「点了停止还要等两分钟」。
- `--stop` 的 pid 校验加严：锁文件里的 pid 必须「活着 + 映像名是 python」才动手，避免 pid 复用误杀；`tasklist` 被权限拒绝时宁可不动手。
- `--stop` 结束会清掉停止标记与锁文件，不会留下「下次一开就自己停」的坑。

### v1.1.1（2026-12-06）
- 修复 adb 服务端因写不了 `%TEMP%\adb.log` 而自杀的问题：改用 `ANDROID_ADB_LOG_PATH` → `output\adb_daemon.log`，`%TEMP%` 不可写时切换 `TEMP/TMP`。
- 新增 `ensure_keep_alive_off()`：自动关掉 MuMu「应用保活」，避免 App 被挪到 adb 看不见的虚拟屏（这是「永远找不到入口」的真因）。
- 启动 App 改为最多 15 秒每秒轮询前台包名，不再因冷启动慢而误按返回键关掉 App。
- 新增「App 不在 0 号屏」的显式告警，并提示需完全重启 MuMu。

### v1.1（2026-12）
- 修复 adb 反复被重启导致的「devices 永远为空」：专属 server 端口 5038，并同步 `ANDROID_ADB_SERVER_PORT`。
- `procs.run()` 改为临时文件收输出，杜绝超时后的管道死锁；超时杀进程树。
- 就绪等待新增心跳日志、设备自动回退、端口探测、模拟器自动拉起。
- 新增「残忍离开」自动点击（单轮 120s → ~40s，仍计费）。
- 新增落地页识别与自动退出、「点进别的应用」类广告跳过重试。
- 无填充按 150 秒窗口节流；无填充不再计入每日尝试次数；新增 `--manual`。
- 新增单实例锁、`--diagnose`、启动前回主界面、整轮预算 `run_budget`。
- 新增控制台菜单启动器与 `使用说明.md`。

### v1.0（2026-03）
- 上游初始版本：模拟器端刷时长 + PC 端守护骨架。

---

## 致谢与许可

- 上游作者：[Sumter39/etalien-toolkit](https://github.com/Sumter39/etalien-toolkit)（MIT）
- 自动化能力基于 [uiautomator2](https://github.com/openatx/uiautomator2) 与 [adbutils](https://github.com/openatx/adbutils)
- 本项目沿用 **MIT License**，见 [LICENSE](LICENSE)

如果这个项目帮到了你，点个 ⭐ 就好；遇到问题欢迎开 issue（请附上 `--diagnose` 的输出，**记得先把路径、OAID、token 打码**）。