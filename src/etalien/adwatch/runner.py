# -*- coding: utf-8 -*-
"""单轮流程与主流程。

一轮 = 点「看广告 领时长」→ 等广告 Activity → 原地停留 → 拉回主界面 → 回接口核对。
发了奖由服务端按播放时长算，脚本不做任何识别。
"""
import argparse
import json
import os
import random
import re
import subprocess
import sys
import time

from .. import config as cfg
from . import emulator, progress, state, ui, update
from .adb import connect, devices as adb_devices, ensure_keep_alive_off, ensure_ready
from .config import CONFIG, log

RUN_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "EtalienDailyCheckin"

# 本次运行到底拿到过广告没有。没拿到（入口一直「加载中」/ 点了没反应）
# 说明是广告联盟限流，不该算进「今天试了 6 次就别试了」的额度 —— 否则
# 半夜连着试几次无填充，白天有广告了反而被锁死（12-05 上午就踩了这个）。
_seen_ad = {"v": False, "nofill": False}


class _Stop(Exception):
    """收到「停止」请求：从等待里钻出来，走到正常收尾（写状态、关模拟器）。"""


def _stop_requested():
    return os.path.exists(CONFIG["stop_file"])


def _request_stop():
    try:
        with open(CONFIG["stop_file"], "w", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S"))
        return True
    except Exception:
        return False


def _clear_stop():
    try:
        os.remove(CONFIG["stop_file"])
    except Exception:
        pass


def _sleep(sec):
    """可打断的等待：菜单 6 / --stop 不必等一整轮跑完。"""
    t0 = time.time()
    while time.time() - t0 < sec:
        if _stop_requested():
            raise _Stop()
        time.sleep(0.5)


def _pid_alive(pid):
    """进程探活：只用 Win32 API。

    不用 tasklist / Get-CimInstance —— 受限权限下这两样都可能被拒（实测
    Get-CimInstance Win32_Process 直接「拒绝访问」），而 OpenProcess 通常还在。
    """
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if k.GetExitCodeProcess(h, ctypes.byref(code)):
                return code.value == 259             # STILL_ACTIVE
            return True
        finally:
            k.CloseHandle(h)
    except Exception:
        return True


def _lock_release():
    try:
        with open(CONFIG["lock_file"], "r", encoding="utf-8") as f:
            if f.read().strip() == str(os.getpid()):
                os.remove(CONFIG["lock_file"])
    except Exception:
        pass


def acquire_lock():
    """单实例锁。返回 False 表示已经有窗口在跑。

    实测（12-05 00:53）：同时开两个窗口，双方都在 adb 连不上时执行
    kill-server，把对面刚拉起来的 server 一起掐掉，于是两边都永远
    「devices 为空」，看起来就像模拟器起不来。
    """
    import atexit
    pid = 0
    try:
        with open(CONFIG["lock_file"], "r", encoding="utf-8") as f:
            pid = int((f.read() or "0").strip())
    except Exception:
        pid = 0
    if pid and pid != os.getpid() and _pid_alive(pid):
        return False
    try:
        with open(CONFIG["lock_file"], "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        return True
    atexit.register(_lock_release)
    return True


def app_display_ids(d):
    """外星仔的任务开在哪几块屏上（Android 的 displayId）。

    12-06 实测：MuMu 12 的「标签页/分屏」模式会给每个 App 新建一块**虚拟屏幕**
    （dumpsys activity 里 displayId=2/3/4…，每启动一次就多一块），而 adb 的
    uiautomator 只能看到 displayId=0（MuMu 游戏中心桌面）——于是脚本永远
    找不到「看广告」。这个函数只用来在开跑前把话说清楚，而不是让用户等 5 分钟。
    """
    pkg = CONFIG["package"]
    try:
        out = d.shell(
            "dumpsys activity activities | grep -E 'displayId=|ActivityRecord.*%s'" % pkg
        ).output
    except Exception:
        return set()
    ids, cur = set(), None
    for line in (out or "").splitlines():
        m = re.search(r"displayId=(\d+)", line)
        if m:
            cur = int(m.group(1))
            continue
        if cur is not None and pkg in line and "ActivityRecord" in line:
            ids.add(cur)
    return ids


def _warn_off_screen(d):
    """App 被 MuMu 开到了非 0 号屏时，给出能直接照做的提示。

    12-06 实测：MuMu 开着「应用保活」时，会给每个 App 新建一块虚拟屏幕
    （mumuscreenNNN，displayId=2/3/4…），adb 的 uiautomator 只看得到
    displayId=0（MuMu 桌面），于是点不到任何控件。
    """
    ids = app_display_ids(d)
    if not ids or ids == {0}:
        return
    log("⚠ 外星仔被开在了 %s 号屏上，而 adb 只能操作 0 号屏（MuMu 桌面）。" %
        "、".join(str(i) for i in sorted(ids)))
    log("  这是 MuMu 的「应用保活」造成的：它会把 App 挪到独立虚拟屏上继续跑。")
    log("  脚本已经会尝试自动关掉这个开关（MuMuManager setting -k app_keptlive -val false），")
    log("  但关完必须重启一次模拟器才生效 —— 请把 MuMu 完全退出后重新打开，再跑菜单 1。")


def enter_app(d, tries=3):
    """把外星仔拉到主界面 —— 不管它现在是没启动、在广告页、还是在桌面。
    12-06 实测（用户「每次自己启动都出问题」的场景之一）：冷启动模拟器后
    `d.app_start()` 要 6~10 秒才真正上前台，而脚本只等 4 秒就判定「没上来」，
    接着按返回键想退回主界面 —— 结果按在 App 的「确定要退出吗？」上，
    点「取消」反而把 App 关掉，前台只剩 Lawnchair 桌面，后面必然
    「✗ 未找到「看广告」入口」。所以这里必须：
    起 → **轮询等它真的到前台** → 清弹窗 → 前台是本 App 才敢按返回键穿透。
    """
    pkg = CONFIG["package"]
    for i in range(1, tries + 1):
        try:
            d.app_start(pkg)
        except Exception:
            pass

        # 等它真的上前台（冷启动第一次最慢），别用固定 sleep 猜
        appeared = False
        cur = {}
        t0 = time.time()
        while time.time() - t0 < 15:
            time.sleep(1)
            try:
                cur = d.app_current()
            except Exception:
                cur = {}
            if (cur.get("package") or "") == pkg:
                appeared = True
                break
        act = (cur.get("activity") or "").split(".")[-1]

        ui.dismiss_popups(d)
        if ui.is_main(d):
            return True

        if appeared:
            # 前台是本 App 但停在广告页 / 落地页 / 任务页 → 穿透回主界面
            log("  前台停在 %s，先退回主界面" % (act or "未知页"))
            ui.close_landing(d)
            ui.punch_home(d)
            ui.dismiss_popups(d)
            if ui.is_main(d):
                return True
        else:
            fg = (cur.get("package") or "") or "?"
            log("  外星仔 15 秒没上前台（前台是 %s），再拉起一次（第 %d 次）" % (fg, i))
            try:
                d.shell("monkey -p %s -c android.intent.category.LAUNCHER 1" % pkg)
            except Exception:
                pass
    return ui.is_main(d)


def run_round(d, adb, serial):
    """跑一轮，返回 (状态, 快照)。状态：ok 成功 / done 已刷满 / fail 失败 / error 接口不通。"""
    ui.dismiss_popups(d)

    # 先读进度再点 —— 接口不通就别点，点了也不知道成没成，白扣广告额度
    before = progress.fetch(adb, serial)
    if not before["ok"]:
        return "error", before

    if not ui.ensure_on_ads_page(d, timeout=12):
        if progress.all_done(before["stages"]):
            return "done", before
        log("  ✗ 不在「看广告」页面")
        return "fail", before

    # 1) 找入口：老版是「看广告」文案，新版「可暂停时长」页只剩 id（UIADSubmit*）
    el, label = ui.find_entry(d, timeout=5)
    if not el:
        if ui.quota_done(d):
            log("  界面提示「今日广告已看完」")
            return "done", before
        log("  ✗ 找不到「看广告」入口")
        return "fail", before

    # 1.5) 新版入口有自己的状态机：卡在「广告加载中，请稍等」时是没有广告填充，
    #      这种情况点下去也只会空转，先等一下再看，超时就干净地收工。
    if ui.ad_loading(d):
        log("  入口显示「广告加载中，请稍等」，等广告填充（最多 %ds）…"
            % CONFIG["ad_load_timeout"])
        t0 = time.time()
        while time.time() - t0 < CONFIG["ad_load_timeout"]:
            time.sleep(2)
            if ui.quota_done(d) or not ui.ad_loading(d):
                break
            el, label = ui.find_entry(d, timeout=0) or (None, None)
        if ui.quota_done(d):
            log("  界面提示「今日广告已看完」")
            return "done", before
        if ui.ad_loading(d) or not el:
            log("  ✗ 一直没有广告填充（无填充 / 今日额度已用尽），本轮不点")
            _seen_ad["nofill"] = True
            return "fail", before

    try:
        el.click()
    except Exception as e:
        log("  ✗ 点击失败: %s" % e)
        return "fail", before
    log("  已点击「%s」" % label)

    # 2) 等广告 Activity 起来
    t0 = time.time()
    while time.time() - t0 < CONFIG["ad_appear_timeout"]:
        if ui.ad_showing(d):
            break
        time.sleep(1)
    else:
        if ui.quota_done(d):
            return "done", before
        if progress.all_done(before["stages"]):
            return "done", before
        log("  ✗ 广告未出现（无填充 or 额度已用尽）")
        _seen_ad["nofill"] = True
        return "fail", before

    try:
        act = d.app_current().get("activity", "")
    except Exception:
        act = "?"
    log("  广告已出现 (%.0fs): %s" % (time.time() - t0, act.split(".")[-1]))
    _seen_ad["v"] = True

    # 3) 核心：盯着广告页。实测两个坑：
    #    ①「限时福利」可玩广告卡片会把倒计时冻住 → 必须点掉它的关闭按钮；
    #    ② 倒计时走完（左上角变礼物图标）后才会出现可点的「跳过」。
    #    所以不能再「盲等 15 秒」，要按倒计时/跳过按钮这两个信号来推进。
    log("  观看中（自动关浮层、等倒计时走完，最多 %ds）…" % CONFIG["ad_watch_timeout"])
    tw = time.time()
    t_start = tw
    finished = False
    saw_countdown = False
    while time.time() - tw < CONFIG["ad_watch_timeout"]:
        # 「点进别的应用看看」的广告：还没看够 25 秒就已经跳出宿主（应用商店 /
        # 浏览器 / 淘宝），或者页面直接写着「打开应用看看」—— 这种硬看也拿不到，
        # 退出广告、回到宿主重新点一次，换一条（12-05 用户建议，实测换一条更快）。
        if (time.time() - t_start) < CONFIG["ad_min_stay"]:
            foreign, pkg = ui.ad_foreign(d)
            hit, text = (False, "") if foreign else ui.ad_clickout(d)
            if foreign or hit:
                log("  这条广告要%s，退出换一条" % (
                    "跳到 %s" % pkg if foreign else "「%s」" % text))
                ui.leave_ad(d)
                return "skip", before
        if not ui.ad_showing(d):
            finished = True
            break
        if ui.close_ad_overlay(d):
            time.sleep(1.5)
        # 联盟自带的退出按钮（BeiZi 的「残忍离开」）：待够最短时长后就点，
        # 不点只能白等到 120 秒超时 —— 每轮多花 90 秒（12-05 实测）。
        if (time.time() - t_start) >= CONFIG["ad_min_stay"] and ui.ad_exit(d):
            log("  已点「残忍离开」退出广告（已观看 %ds）"
                % (time.time() - t_start))
            time.sleep(2.5)
            finished = True
            break
        # 落地页一出现就说明视频已经播完（哪怕落地页自己加载失败）。
        # 以前这里会一直等「倒计时消失」，白等到超时 —— 一轮多花 100 秒。
        if ui.ad_landing(d) and (time.time() - t_start) >= CONFIG["ad_min_stay"]:
            log("  已跳到落地页（播完信号），关掉它")
            ui.close_landing(d)
            finished = True
            time.sleep(2)
            break
        if ui.ad_countdown(d):
            saw_countdown = True
        else:
            # 跳过的前提是「待够了 ad_min_stay」——以前只要见过倒计时就立刻点，
            # 结果 WMPortraitActivity 这类一进页面就闪一下数字的广告 3 秒就被跳过，
            # 服务端直接不记奖励（实测连败 3 次）。没见过倒计时的联盟再多等 15 秒。
            waited = time.time() - t_start
            if saw_countdown and waited >= CONFIG["ad_min_stay"]:
                ok_to_skip = True
            elif not saw_countdown and waited >= CONFIG["ad_min_stay"] + 15:
                ok_to_skip = True
            else:
                ok_to_skip = False
            if ok_to_skip and ui.click_skip(d):
                log("  广告已放完，点「跳过」退出（已观看 %ds）" % waited)
                finished = True
                time.sleep(2)
                break
        time.sleep(1.5)
    if not finished:
        log("  ! 观看超过 %ds 仍未结束，强制退回主界面" % CONFIG["ad_watch_timeout"])

    # 4) 万能穿透回主界面
    if not ui.punch_home(d):
        log("  ! 穿透失败，改按返回键")
        for _ in range(4):
            try:
                d.press("back")
            except Exception:
                pass
            time.sleep(1.5)
            ui.dismiss_popups(d)
            if ui.is_main(d):
                break
    time.sleep(2)
    ui.dismiss_popups(d)

    # 5) 校验：全看接口。界面提示不算数（实测有「提示失败、时长确实增加」，
    #    也有「文案说看完了、其实还差几次」）。
    after = progress.fetch(adb, serial)
    if not after["ok"]:
        log("  ✗ 读不到进度，本轮结果未知：%s" % after["reason"])
        return "error", before
    got = progress.delta(before, after)
    if got:
        log("  ✓ 成功  %s   （%s）" % (got, progress.fmt(after)))
        return "ok", after
    if progress.all_done(after["stages"]):
        return "done", after
    # 接口档位没满、但界面明说看完了 —— 以界面为准收工，免得空转一整天
    if ui.quota_done(d):
        log("  界面提示「今日广告已看完」，今天不再重试")
        return "done", after
    log("  ✗ 未生效  %s → %s" % (progress.fmt(before), progress.fmt(after)))
    return "fail", after


def cmd_renew_token():
    """只把凭据续一份新的：启模拟器 → 读 App 的 token 存进 cred.json → 关模拟器。

    给 timeguard 当退路用 —— 它那边补凭据是先 etapi.py scan（提权重抓 PC
    客户端，不启模拟器、约 1 秒），走不通才调这里。因为 PC 端凭据过期后没法
    自愈（客户端自己也不刷新），能续期的只有 App（它带 refresh/token 逻辑）。

    这里只借 App 的手刷新凭据，不刷广告、不动每日状态，所以不受 attempts 上限影响。
    """
    adb = cfg.adb_path()
    try:
        ensure_ready(adb)
    except SystemExit as e:
        log("✗ 续期失败：%s" % e)
        return 1
    r = progress.fetch(adb, cfg.serial(), tries=1)
    try:
        emulator.shutdown()
    except Exception:
        pass
    if r["ok"]:
        log("✓ 凭据已续到最新：%s" % progress.fmt(r))
        return 0
    log("✗ 续期失败：%s" % r["reason"])
    return 1


def cmd_install():
    """写进 HKCU 的 Run 键 → 每次登录自动跑一趟。

    触发多次是安全的：状态文件里记了 date + all_done，刷满了秒退，
    没刷满（中途关机 / 上次失败）就接着补。
    """
    import winreg

    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pyw):
        pyw = sys.executable
    # 登录后等 30 秒再开跑：够 explorer 把自启项都拉起来、网络/磁盘稳定下来，
    # 又不至于把整个流程拖太久。
    cmdline = '"%s" "%s" --delay 30' % (pyw, os.path.abspath(sys.argv[0]))

    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
    winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, cmdline)
    winreg.CloseKey(key)

    print("已安装开机自启（注册表 Run 项）：")
    print("  HKCU\\%s\\%s" % (RUN_KEY, RUN_NAME))
    print("  启动命令:", cmdline)


def cmd_uninstall():
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
        winreg.DeleteValue(key, RUN_NAME)
        winreg.CloseKey(key)
        print("已移除注册表自启项:", RUN_NAME)
    except FileNotFoundError:
        print("注册表里没有该项，无需移除")
    except Exception as e:
        print("移除失败:", e)


def _looks_like_python(pid):
    """确认这个 pid 真的是 python/pythonw —— 锁文件可能是旧的，pid 会被系统复用。

    只靠 _pid_alive 判断，有可能把一个恰好复用了同号 pid 的无关进程杀掉，
    所以这里再核一遍映像名；拿不到进程列表时按「是」处理（宁可停不掉，别误杀）。
    """
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH", "/FO", "CSV"],
                             capture_output=True, timeout=10)
        text = (out.stdout or b"").decode("gbk", "replace").strip()
        if not text:
            return True
        # 沙箱/受限权限下 tasklist 会直接回「拒绝访问」，那不是「没有这个进程」
        m = re.search(r'"([^"]+\.exe)"', text)
        if not m:
            return True
        return "python" in m.group(1).lower()
    except Exception:
        return True


def cmd_stop():
    """中途停止正在跑的「刷时长」（菜单 6 / --stop）。

    先写停止文件让它在下一次等待/下一轮之前自己收工（会正常写状态、关模拟器），
    8 秒还不退再 taskkill /F /T 强杀 —— 每轮结束都存过分，强杀也不丢已刷到的额度。
    """
    pid = 0
    try:
        with open(CONFIG["lock_file"], "r", encoding="utf-8") as f:
            pid = int((f.read() or "0").strip())
    except Exception:
        pid = 0

    if not pid or not _pid_alive(pid) or not _looks_like_python(pid):
        _clear_stop()
        try:
            os.remove(CONFIG["lock_file"])
        except Exception:
            pass
        log("没有正在跑的「刷时长」（当前没有活动实例）。")
        return 0

    log("发现正在跑的实例 pid=%d，正在让它收工…" % pid)
    _request_stop()
    for _ in range(16):
        time.sleep(0.5)
        if not _pid_alive(pid):
            break
    else:
        log("  8 秒没退，强制结束进程树 pid=%d" % pid)
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=20)
        except Exception:
            pass
        time.sleep(1)

    if _pid_alive(pid):
        log("✗ 没能结束 pid=%d，请到任务管理器里结束 python.exe。" % pid)
        return 1
    try:
        os.remove(CONFIG["lock_file"])
    except Exception:
        pass
    _clear_stop()
    log("已停止（pid=%d）。已刷到的额度不会丢，下次接着补。" % pid)
    return 0


def cmd_diagnose():
    """打印一份现场报告（纯只读：不连模拟器、不点任何东西、不写状态）。

    用户报「卡住」时第一步就跑这个 —— 它把 adb 路径、端口、devices、凭据、
    模拟器进程、最近的日志一次性摊开，不用再猜。
    """
    from .. import ROOT
    from .adb import _host_port, _port_open

    print("== 版本 ==")
    print("  python : %s" % sys.version.split()[0])
    print("  解释器 : %s" % sys.executable)

    print("== 配置 ==")
    adb = cfg.get("adb_path") or ""
    mumu = cfg.get("mumu_manager") or ""
    for name, p in (("adb_path", adb), ("mumu_manager", mumu)):
        if not p:
            print("  %-10s: （未配置）" % name)
        else:
            print("  %-10s: %s  %s" % (name, p, "✓ 存在" if os.path.exists(p) else "✗ 路径不存在"))
    serial = cfg.get("serial") or "（未配置）"
    print("  %-10s: %s" % ("serial", serial))
    print("  %-10s: %s" % ("vmindex", cfg.get("mumu_vmindex")))
    print("  %-10s: %s" % ("oaid", cfg.get("oaid")))
    print("  %-10s: %s 秒" % ("boot超时", CONFIG["mumu_boot_timeout"]))

    print("== 模拟器 ==")
    for label, fn in (("实例在跑", emulator.started), ("主程序就绪", emulator.main_ready)):
        try:
            print("  %s: %s" % (label, "是" if fn() else "否"))
        except Exception as e:
            print("  %s: 查询失败（%s）" % (label, e))

    print("== adb ==")
    if adb and os.path.exists(adb) and serial != "（未配置）":
        from .adb import start_private_server, effective_port
        start_private_server(adb)          # 诊断也要走同一个专属端口，否则看到的是假现场
        devs = adb_devices(adb)
        print("  server端口 : %d%s" % (effective_port(),
                                     "（专属）" if effective_port() != 5037
                                     else "（已退回默认，说明专属端口起不来）"))
        print("  devices    : %s" % (
            ", ".join("%s=%s" % (k, v) for k, v in sorted(devs.items())) or "（空）"))
        host, port = _host_port(serial)
        if port:
            print("  端口 %-6d: %s" % (port, "在监听" if _port_open(host, port) else "没人监听"))
        print("  本次可用   : %s" % ("是" if devs.get(serial) == "device" else
                                     ("是（换用 %s）" % next((s for s in sorted(devs) if devs[s] == "device"), "")
                                      if any(v == "device" for v in devs.values()) else "否")))
        slog = os.path.join(ROOT, "output", "adb_server.log")
        if os.path.exists(slog):
            print("  adb 服务日志: %s（最后 5 行）" % slog)
            try:
                for line in open(slog, encoding="utf-8", errors="replace").read().splitlines()[-5:]:
                    print("    " + line)
            except Exception:
                pass
    else:
        print("  （adb_path / serial 没配好，跳过）")

    print("== 凭据 ==")
    for name in ("cred.json", "device.txt"):
        p = os.path.join(ROOT, "output", name)
        if os.path.exists(p):
            try:
                txt = open(p, encoding="utf-8").read().strip()
                print("  %-10s: 有（%d 字节）%s" % (name, len(txt), txt[:70].replace("\n", " ")))
            except Exception as e:
                print("  %-10s: 有，但读不出来（%s）" % (name, e))
        else:
            print("  %-10s: 没有 —— 跑一次 adwatch 会自动生成" % name)

    print("== 今日状态 ==")
    try:
        st = state.today()
        print("  日期 %s  尝试 %s 次  看完 %s  进度 %s"
              % (st["date"], st["attempts"], "是" if st["all_done"] else "否",
                 st.get("progress") or "未知"))
    except Exception as e:
        print("  读取失败（%s）" % e)

    print("== 最近日志（最后 15 行）==")
    logpath = os.path.join(ROOT, "output", "adwatch.log")
    try:
        lines = open(logpath, encoding="utf-8", errors="replace").read().splitlines()
        for line in lines[-15:]:
            print("  " + line)
        print("  完整日志: %s" % logpath)
    except Exception as e:
        print("  读不到（%s）" % e)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只探测界面，不点击")
    ap.add_argument("--rounds", type=int, default=CONFIG["max_rounds"])
    ap.add_argument("--force", action="store_true", help="无视「今天已看完」和尝试上限，强制跑")
    ap.add_argument("--keep-emulator", action="store_true", help="跑完不关模拟器")
    ap.add_argument("--no-update", action="store_true",
                    help="遇到「发现新版本」弹窗时只关掉、不安装")
    ap.add_argument("--delay", type=int, default=0,
                    help="启动前先等这么多秒（自启时让系统先稳定下来）")
    ap.add_argument("--state", action="store_true", help="打印每日状态后退出（不连模拟器）")
    ap.add_argument("--install", action="store_true", help="安装开机自启（注册表 Run 项）")
    ap.add_argument("--uninstall", action="store_true", help="移除开机自启")
    ap.add_argument("--renew-token", action="store_true",
                    help="只续凭据（启模拟器读 App token），不刷广告 —— 供 timeguard 调用")
    ap.add_argument("--diagnose", action="store_true",
                    help="打印现场报告（配置/adb/端口/凭据/日志），不连模拟器、不点击")
    ap.add_argument("--manual", action="store_true",
                    help="手动运行（菜单/双击图标）：无视「今天已试过 N 次」的上限。"
                         "上限只用来挡住自动补跑的无限重试，不该挡住用户自己点。")
    ap.add_argument("--stop", action="store_true",
                    help="中途停止正在跑的实例（菜单 6）。不会丢已刷到的额度。")
    args = ap.parse_args()

    if args.stop:
        return cmd_stop()

    if args.diagnose:
        return cmd_diagnose()

    if args.renew_token:
        return cmd_renew_token()
    if args.install:
        return cmd_install()
    if args.uninstall:
        return cmd_uninstall()
    if args.state:
        st = state.today()
        print(json.dumps(st, ensure_ascii=False, indent=2))
        print("#%s 已尝试 %d 次，全部看完：%s"
              % (st["date"], st["attempts"], "是" if st["all_done"] else "否"))
        return

    today = state.date_str()

    # 去重（两个维度，缺一不可）：
    #   今天 + 已全部看完   → 跳过
    #   今天 + 没看完       → 继续补跑（电脑中途关机 / 上次失败）
    #   不是今天            → 必跑（额度 0 点重置）
    if not args.dry_run and not args.force:
        st = state.today()
        if st["all_done"]:
            log("今天（%s）额度已全部看完，跳过。要强制重跑请加 --force。" % today)
            return
        if st["attempts"] >= CONFIG["max_attempts_per_day"]:
            if args.manual:
                log("今天（%s）已试过 %d 次，但你是手动点的 → 继续跑（上次：%s）"
                    % (today, st["attempts"], st.get("progress") or "进度未知"))
            else:
                log("今天（%s）已尝试 %d 次仍未看完（上次：%s），今日不再自动重试"
                    "（点菜单 1 手动跑仍会继续）。"
                    % (today, st["attempts"], st.get("progress") or "进度未知"))
                return
        if st["attempts"]:
            log("今天（%s）已跑过 %d 次但未全部看完（上次：%s），接着补完剩余额度…"
                % (today, st["attempts"], st.get("progress") or "进度未知"))

    if args.delay > 0 and not args.dry_run:
        log("等待 %d 秒后开始（让系统先稳定下来）…" % args.delay)
        time.sleep(args.delay)

    if not args.dry_run and not args.diagnose and not acquire_lock():
        log("✗ 已经有一个「刷时长」窗口在跑了 —— 同时开两个会互相抢 adb，")
        log("  两边都会显示连不上模拟器。等那个跑完，或先关掉它再开这个。")
        return 1

    ensure_keep_alive_off()
    _clear_stop()          # 上一次点「停止」留下的标记，别让这次一开局就收工

    d, adb = connect()

    if args.dry_run:
        ui.dump_ui(d)
        return

    log("启动 app…")
    if not enter_app(d):
        _warn_off_screen(d)
        log("✗ 三次都没能把外星仔拉到主界面")
        return

    done_today = False     # 今天额度是否已全部看完 → 决定以后还要不要补跑
    snapshot = None        # 进度快照，便于知道上次停在哪
    started = False        # 是否「有效尝试」：决定要不要把今天记进状态
    hold_emu = False       # 更新没做完时保住模拟器，别把下载/安装一起关掉
    try:
        # 自更新放在最前面：弹窗压在最上层，不处理的话后面每一步都点不到，
        # 流程收工会顺手关掉模拟器，这次下载就白下了。
        if args.no_update:
            update.skip(d, adb)
        else:
            res = update.handle(d, adb)
            if res == "stuck":
                hold_emu = True
                log("✗ 更新没做完，本轮就此打住（模拟器保持运行，否则下载/安装全丢）")
                return
        ui.dismiss_popups(d)

        # 登录状态以接口为准（能读到进度就是已登录）。界面文案只用来补充提示 ——
        # UI 会漏渲染、也会出现同名字样，拿它当判定条件会误退。
        cur = progress.fetch(adb, cfg.serial())
        if not cur["ok"]:
            hint = "界面显示需要登录，请手动登录一次。" if not ui.is_logged_in(d) else ""
            log("✗ 接口读不到进度（%s）%s本轮不写状态。"
                "（想留着模拟器排查，加 --keep-emulator）" % (cur["reason"], hint))
            return

        if progress.all_done(cur["stages"]):
            log("启动时接口已显示三档刷满：%s" % progress.fmt(cur))
            started = True
            done_today = True
            snapshot = progress.fmt(cur)      # 让 --state 能看到停在哪
            return

        if not ui.ensure_on_ads_page(d):
            log("✗ 未找到「看广告 领时长」入口，dump 当前界面。本轮不写状态。")
            ui.dump_ui(d)
            return

        started = True
        _seen_ad["v"] = False
        log("起始：%s" % progress.fmt(cur))

        ok = fail = error = 0
        loop_t0 = time.time()
        for i in range(1, args.rounds + 1):
            # 看门狗：整轮流程再拖也不许无限跑（接口半死、页面卡住都可能让单轮变长）。
            # 已完成的额度会落盘，超时收工不会白跑。
            used = time.time() - loop_t0
            if used > CONFIG["run_budget"]:
                log("✗ 已跑 %.0f 分钟，超过总时长上限 %d 分钟，收工（已完成的额度不会丢）"
                    % (used / 60.0, CONFIG["run_budget"] // 60))
                break
            log("--- 第 %d 轮 ---" % i)
            if _stop_requested():
                log("✗ 收到停止请求（菜单 6 / --stop），收工（已完成的额度不会丢）")
                break
            _seen_ad["nofill"] = False
            skips = 0
            status, snap = "fail", cur
            for attempt in range(1 + CONFIG["retry_per_round"]):
                if attempt:
                    # 无填充是联盟的 150 秒请求窗口（logcat: mUsableTime=150，code=1010），
                    # 40 秒一次猛点只会一路 1010 —— 按窗口等够再试。
                    if _seen_ad["nofill"]:
                        wait = CONFIG["ad_no_fill_wait"]
                        log("  联盟还没放量，等 %ds 再请求…" % wait)
                        _sleep(wait)
                        _seen_ad["nofill"] = False
                    else:
                        log("  重试 #%d" % attempt)
                        _sleep(3)
                    ui.punch_home(d)
                status, snap = run_round(d, adb, cfg.serial())
                if status == "skip" and skips < CONFIG["bad_ad_max_skip"]:
                    skips += 1
                    log("  换一条广告再试（本次已跳过 %d 条）" % skips)
                    _seen_ad["nofill"] = False
                    continue
                if status != "fail":
                    break
            if status == "ok":
                ok += 1
                fail = error = 0
            elif status == "done":
                log("接口显示三档已全部看完，收工（%s）" % progress.fmt(snap))
                done_today = True
                break
            elif status == "error":
                # 接口不通时不推断结果：既不算成功也不算失败，重试几次还不行就收工
                error += 1
                if error >= 2:
                    log("接口一直读不到进度，停止（不猜、不误判；已完成的额度不会丢）")
                    break
                _sleep(5)
                continue
            else:
                fail += 1
                if fail >= CONFIG["max_consecutive_fail"]:
                    log("连续 %d 轮失败，停止（已完成的额度不会丢，下次登录接着补）" % fail)
                    break

            # 每轮都刷一次进度快照：万一接下来被关机，也能看出停在哪
            snapshot = progress.fmt(snap)
            state.save(date=today, progress=snapshot)

            if i < args.rounds:
                gap = random.uniform(*CONFIG["round_gap"])
                log("  间隔 %.0fs（模拟真人节奏）" % gap)
                _sleep(gap)

        # 只有真的拿到过广告才算「今天试过一次」；全程无填充不算 —— 那是联盟限流，
        # 拿它去顶每日上限，会让白天有广告的时候反而跑不了（12-05 上午踩过）。
        if _seen_ad["v"]:
            state.bump_attempt()
        else:
            log("  这次一个广告都没拿到（疑似被限流），不计入今日尝试次数；"
                "过十几分钟再跑就行。")

        final = progress.fetch(adb, cfg.serial())
        snapshot = progress.fmt(final)
        if not done_today and final["ok"]:
            done_today = progress.all_done(final["stages"])
        log("===== 结束：成功 %d 轮，失败 %d 轮，%s，%s ====="
            % (ok, fail, snapshot, "已全部看完" if done_today else "未看完"))
    except _Stop:
        # 菜单 6 / --stop：不必等一整轮跑完，下一轮或下一次等待就收工。
        log("✗ 收到停止请求，按当前进度收工 …")
        try:
            snap2 = progress.fetch(adb, cfg.serial())
            snapshot = progress.fmt(snap2)
            if snap2["ok"] and not done_today:
                done_today = progress.all_done(snap2["stages"])
            log("===== 已停止：当前 %s，%s ====="
                % (snapshot, "已全部看完" if done_today else "未看完，下次接着补"))
        except Exception:
            pass
    finally:
        if started:
            state.save(date=today, all_done=done_today, progress=snapshot)
        # 退出即彻底关掉模拟器（用户明确要求）。要留着现场排查/手动登录，加 --keep-emulator；
        # 更新没做完时也得留着 —— 关掉会把正在走的下载/安装打断，下次还得重来一遍。
        if args.keep_emulator:
            pass
        elif hold_emu:
            log("  模拟器保持运行（更新未完成，下次启动接着来）")
        else:
            emulator.shutdown()
