# -*- coding: utf-8 -*-
"""看广告领时长 · 常量、参数与日志。

分两类，别混：
    ① 应用自身的常量（包名、按钮文案、档位名称…）—— 写死在代码里，与机器无关
    ② 跟本机绑定的值（模拟器路径、adb 路径、OAID…）—— 一律放 config.json，
       见 etalien/config.py。config.json 已被 .gitignore 忽略，不会外泄。
"""
import os

from .. import OUT_DIR
from ..config import get
from ..logs import make

CONFIG = {
    "package": "com.etalien.booster",
    "main_activity": "com.etalien.booster/com.etalien.booster.ui.MainActivity",

    "fake_brand": "OnePlus",          # OnePlus → 广告SDK走OPPO路径 → 直接读 persist.oaid
    "brand_props": [
        "ro.product.manufacturer", "ro.product.brand",
        "ro.product.vendor.manufacturer", "ro.product.system.manufacturer",
        "ro.product.odm.manufacturer", "ro.product.vendor.brand",
        "ro.product.system.brand", "ro.product.odm.brand",
    ],

    # 自己的 adb server 端口。默认 5037 会被 MuMu 启动实例时的重启风暴反复
    # 掐掉（表现：每次调用都「daemon not running」，devices 一直为空），
    # 换一个没人用的端口，整条链路就稳了。
    "adb_server_port": 5038,

    # 「看广告 领时长」按钮文案（含广告加载失败后的重试态）
    # 2026-12 实测 App 版本按钮文案已简化为「看广告」，旧的整串只在老版本出现。
    "watch_button": ["看广告 领时长", "看广告领时长", "看广告", "点击重试"],

    # 2026-12 改版后的「可暂停时长」任务页：主按钮只剩 id、没有稳定文案，
    # 状态在 UIADSubmitText 里滚动（「广告加载中，请稍等」/「领取」/「看广告」）。
    "entry_rids": ["UIADSubmitButton", "UIADSubmit", "UIADSubmitText", "UIADGet"],
    "ad_loading_text": ["广告加载中", "请稍等"],
    "ad_load_timeout": 45,          # 等广告填充的最长秒数，超时判定「无填充」
    "ad_no_fill_wait": 160,         # 无填充后等联盟窗口过去再请求（logcat 实测 mUsableTime=150）
    "ad_watch_timeout": 120,        # 单条广告最长观看秒数（含浮层干扰），超时强制退出
    "ad_min_stay": 25,              # 读不到倒计时时的兜底观看秒数（快手倒计时 25s）

    # 「点进别的应用看看」类广告：检测到就退出、重新点一次换广告（实测比硬看划算）
    "ad_sdk_pkgs": ["com.beizi", "com.kwad", "com.sigmob", "com.bytedance",
                    "com.qq.e", "com.kuaishou", "com.tencent", "com.ss.android"],
    "ad_clickout_text": ["打开应用看看", "点击进入应用", "去应用内查看",
                         "立即打开", "下载并安装", "点击进店逛逛"],
    "bad_ad_max_skip": 3,           # 每轮最多跳掉几条「点进别的应用」的广告

    # 广告页上会冻住倒计时的浮层（「限时福利」可玩广告卡片）的关闭控件
    "ad_overlay_descs": ["playable_scene3_closeBtn", "closeBtn", "ad_close"],
    # 广告放完后的退出控件（快手的跳过按钮）
    "ad_skip_html": "skip_button",
    "ad_skip_text": ["跳过"],
    # 额度用尽时 App 自己给的文案，用来把「刷不动」判成「今天看完了」
    "quota_done_text": ["今日广告已看完", "请明日再来"],
    # 广告播完会跳「落地页」（WebView）。落地页自己加载失败也算播完 ——
    # 这时再干等没有意义，点掉左上角关闭/按返回即可。
    "ad_landing_text": ["网页无法打开", "网页无法加载", "ERR_CONNECTION", "net::ERR",
                        "无法访问此网站", "网页走丢了"],
    # 联盟广告页自带的退出按钮（不是「跳过」）：BeiZi 播完会盖一层
    # 「点击进入浏览5秒 提前领奖 / 机会只有一次！」的弹窗，只能点「残忍离开」。
    "ad_exit_text": ["残忍离开", "残忍关闭", "坚决离开", "狠心离开",
                     "残忍拒绝", "残忍跳过"],
    "ad_exit_rids": ["com.bytedance.sdk.openadsdk:id/tt_reward_btn_skip",
                     "com.beizi.fusion:id/iv_close"],

    # 核心参数：广告页停留秒数。实测 15 秒即可发奖，故基准 15 秒 + 0~2 秒抖动。
    # 这是广告端的行为，跟本机无关，所以写死在代码里而不是放 config.json。
    "ad_stay": 15,
    "ad_stay_jitter": 2,

    # 等广告 Activity 出现的最长秒数
    "ad_appear_timeout": 40,

    # 自更新：等 App 下完 APK / 设备端 pm install 的上限（秒）。安装走 pm，
    # 不走界面安装器 —— 模拟器里没有「未知来源」授权这一层，也不弹确认框。
    "update_download_timeout": 900,
    "update_install_timeout": 300,

    # 模拟器开机 / adb 就绪的上限（调优参数，config.json 可覆盖）
    "mumu_boot_timeout": get("mumu_boot_timeout"),

    # 弹窗关键词
    "popup": ["我知道了", "跳过", "关闭", "以后再说", "暂不更新"],

    # 未登录标志
    "login_flags": ["注册登录", "请输入手机号", "登录后开启加速"],

    # 轮次控制
    # 额度分三档：阶段一 9 次×20分 → 阶段二 3 次×30分 → 加油包 9 次×10分，
    # 单日 21 轮刷满约 6 小时可暂停时长。这里给足上限，实际由「接口显示刷满」
    # 或「连续失败」提前终止。
    "max_rounds": 25,
    "round_gap": (150, 210),     # 轮次间随机间隔：BeiZi 的请求窗口是 150 秒，快了必 1010 无填充
    "retry_per_round": 2,        # 单轮内失败重试次数
    "max_consecutive_fail": 3,   # 连续失败多少轮后停止
    # 整轮总时长上限（秒）。接口半死 / 页面卡住时单轮会被拉长，
    # 全靠它兜住，避免进程活着但什么都不干。
    "run_budget": get("run_budget", 5400),   # 21 轮 × 3 分钟 ≈ 65 分钟，留足余量

    # 每日状态：date（最后跑哪天）+ all_done（那天是否全部看完）+ attempts + progress
    "state_file": os.path.join(OUT_DIR, "adwatch_state.json"),
    # 同一天最多尝试几次。额度刷不满（广告无填充等）时避免反复拉起模拟器；
    # 正常情况 1~2 次就收工，--force 可无视上限强制再跑。
    "max_attempts_per_day": 6,
    # 运行日志（计划任务用 pythonw.exe 无控制台，必须落盘）
    "log_file": os.path.join(OUT_DIR, "adwatch.log"),
    # 单实例锁：两个窗口同时跑会互相 kill 掉对面的 adb server，
    # 两边都表现为「连不上模拟器」（实测 12-05 00:53 那次）。
    "lock_file": os.path.join(OUT_DIR, "adwatch.lock"),
    # 停止标记：菜单 6 / --stop 写这个文件，跑着的那个在下一次等待或下一轮
    # 之前自己收工（正常写状态、关模拟器），不用等一整轮跑完。
    "stop_file": os.path.join(OUT_DIR, "adwatch.stop"),
}

log = make(lambda: CONFIG["log_file"])
