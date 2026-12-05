# -*- coding: utf-8 -*-
"""界面操作。

界面只用来「找到并点下去」，成没成一律回接口核对（见 progress）。
"""
import re
import time

from .config import CONFIG, log


def find_any(d, texts, timeout=0):
    """按顺序找第一个存在的控件；timeout > 0 时轮询等待。"""
    deadline = time.time() + timeout
    while True:
        for t in texts:
            try:
                el = d(textContains=t)
                if el.exists:
                    return el, t
            except Exception:
                pass
        if time.time() > deadline:
            return None, None
        time.sleep(1)


def is_main(d):
    """宿主主界面是否在前台。"""
    try:
        return d.app_current().get("activity", "").endswith(".ui.MainActivity")
    except Exception:
        return False


def punch_home(d, tries=3):
    """万能穿透：不管上层压着什么广告页 / 落地页，直接把宿主主界面拉到前台。

    比「找关闭按钮」稳得多：不依赖任何广告联盟的 UI，且 MainActivity 是
    singleTask，宿主状态完整保留，不会重走启动流程。
    """
    for _ in range(tries):
        try:
            d.shell("am start -n %s" % CONFIG["main_activity"])
        except Exception:
            pass
        time.sleep(3)
        if is_main(d):
            return True
    return is_main(d)


def dismiss_popups(d):
    """点掉挡路的弹窗。优先处理 app 的「确定要退出吗」。"""
    # 更新弹窗不能当普通弹窗点掉：关掉它等于放弃这次更新，下载一半的包也白扔。
    # 它由 update.handle 处理，这里原样留着。
    try:
        if d(textContains="发现新版本").exists:
            return False
    except Exception:
        pass

    try:
        if d(textContains="退出").exists and d(text="取消").exists:
            d(text="取消").click()
            log("  已取消「确定要退出吗」弹窗")
            time.sleep(1.5)
            return True
    except Exception:
        pass

    el, t = find_any(d, CONFIG["popup"], timeout=0)
    if el:
        try:
            el.click()
            log("  点掉弹窗「%s」" % t)
            time.sleep(1)
            return True
        except Exception:
            pass
    return False


def find_rid(d, rids, timeout=0):
    """按 resource-id 后缀找控件。

    2026-12 改版后「可暂停时长」任务页的主按钮没有稳定文案（状态会滚成
    「广告加载中，请稍等」/「领取」），只能靠 id 认。
    """
    deadline = time.time() + timeout
    while True:
        for rid in rids:
            try:
                el = d(resourceId=CONFIG["package"] + ":id/" + rid)
                if el.exists:
                    return el, rid
            except Exception:
                pass
            try:
                el = d(resourceIdMatches=r".*:id/" + rid + "$")
                if el.exists:
                    return el, rid
            except Exception:
                pass
        if time.time() > deadline:
            return None, None
        time.sleep(1)


def find_entry(d, timeout=0):
    """找「看广告」入口：先按文案，再按 id（新版任务页）。"""
    deadline = time.time() + timeout
    while True:
        el, t = find_any(d, CONFIG["watch_button"], timeout=0)
        if el:
            return el, t
        el, t = find_rid(d, CONFIG["entry_rids"], timeout=0)
        if el:
            return el, "id:" + t
        if time.time() > deadline:
            return None, None
        time.sleep(1)


def ad_showing(d):
    """当前前台是不是广告页（不在宿主主界面就算）。"""
    try:
        act = d.app_current().get("activity", "")
    except Exception:
        return False
    return bool(act) and not act.endswith(".ui.MainActivity")


def ad_countdown(d):
    """广告页顶部是否还有倒计时（快手是左上角纯数字文本）。"""
    try:
        for el in d(textMatches=r"^\d{1,2}$"):
            try:
                top = el.info.get("bounds", {}).get("top", 9999)
            except Exception:
                top = 9999
            if top < 260:
                return True
    except Exception:
        pass
    return False


def close_ad_overlay(d):
    """关掉广告页上的「限时福利 / 可玩广告」浮层。

    实测：这个卡片会把倒计时冻在 25 秒不动，不关掉广告永远走不完（更别说发奖）。
    """
    for desc in CONFIG["ad_overlay_descs"]:
        try:
            el = d(descriptionContains=desc)
            if el.exists:
                el.click()
                log("  已关闭广告浮层（%s），倒计时恢复" % desc)
                time.sleep(1)
                return True
        except Exception:
            pass
    return False


def click_skip(d):
    """广告放完后点「跳过」退出广告页。

    skip_button 本身 clickable=false，真正可点的是它的父容器，所以直接按
    bounds 中心点击，绕开 uiautomator2 的「不可点击」判断。
    """
    for sel in (lambda: d(description=CONFIG["ad_skip_html"]),
                lambda: d(textContains=CONFIG["ad_skip_text"][0])):
        try:
            el = sel()
            if not el.exists:
                continue
            b = el.info.get("bounds") or {}
            cx = (b.get("left", 0) + b.get("right", 0)) // 2
            cy = (b.get("top", 0) + b.get("bottom", 0)) // 2
            if cx and cy:
                d.click(cx, cy)
            else:
                el.click()
            return True
        except Exception:
            pass
    return False


def ad_landing(d):
    """广告页是否已经跳到「落地页」（WebView）。

    实测：视频放完会推开一个 WebView 落地页；网络被拦时它显示
    「网页无法打开 / net::ERR_CONNECTION_RESET」，但广告本身已经播完。
    这时候还按「等倒计时消失」判就会白等到超时（一轮多花 100 秒）。
    """
    for t in CONFIG["ad_landing_text"]:
        try:
            if d(textContains=t).exists:
                return True
        except Exception:
            pass
    return False


def ad_foreign(d):
    """广告把我们带进了别的应用（应用商店 / 浏览器 / 淘宝京东那种）。

    这类「点进别的应用看看」的广告，脚本没法在里面等倒计时，硬看往往
    什么也拿不到 —— 直接退出、重新点一次「看广告」换一条更划算。
    """
    try:
        cur = d.app_current()
    except Exception:
        return False, ""
    pkg = (cur or {}).get("package", "") or ""
    if not pkg or pkg.startswith("com.etalien"):
        return False, pkg
    for ok in CONFIG["ad_sdk_pkgs"]:
        if pkg.startswith(ok):
            return False, pkg
    return True, pkg


def ad_clickout(d):
    """页面上出现「点进应用才有奖」的引导文案。"""
    for t in CONFIG["ad_clickout_text"]:
        try:
            if d(textContains=t).exists:
                return True, t
        except Exception:
            pass
    return False, ""


def leave_ad(d):
    """从广告里退出来：连按返回，再穿透回宿主主界面。"""
    for _ in range(4):
        try:
            d.press("back")
        except Exception:
            pass
        time.sleep(1.2)
        if is_main(d):
            return True
    return punch_home(d)


def close_landing(d):
    """关掉落地页：优先点左上角那个可点的关闭按钮，其次返回键。"""
    try:
        for el in d(clickable=True):
            info = el.info or {}
            b = info.get("bounds") or {}
            if b.get("left", 9999) < 220 and b.get("top", 9999) < 160:
                cx = (b.get("left", 0) + b.get("right", 0)) // 2
                cy = (b.get("top", 0) + b.get("bottom", 0)) // 2
                if cx and cy:
                    d.click(cx, cy)
                    log("  已点掉落地页的关闭按钮（%d,%d）" % (cx, cy))
                    return True
    except Exception:
        pass
    try:
        d.press("back")
        log("  落地页改用返回键关闭")
        return True
    except Exception:
        return False


def ad_exit(d):
    """点掉「残忍离开」这类联盟自带的退出按钮。

    12-05 实测：BeiZi 的激励视频播完会盖一层「点击进入浏览5秒 提前领奖 /
    机会只有一次！」的弹窗，唯一的出口是底部灰按钮「残忍离开」。它不是
    「跳过」，靠 click_skip 永远点不到，只能白等到 120 秒超时。
    """
    for t in CONFIG["ad_exit_text"]:
        try:
            el = d(textContains=t)
            if el.exists:
                el.click()
                return True
        except Exception:
            pass
    # 保险公司常把「关闭/残忍离开」画成一张图片（无 text 节点）→ 按 id 再试
    for rid in CONFIG["ad_exit_rids"]:
        try:
            el = d(resourceId=rid)
            if el.exists:
                el.click()
                return True
        except Exception:
            pass
    return False


def quota_done(d):
    """界面上是否出现「今日广告已看完」——额度用尽。"""
    for t in CONFIG["quota_done_text"]:
        try:
            if d(textContains=t).exists:
                return True
        except Exception:
            pass
    return False


def ad_loading(d):
    """入口是否卡在「广告加载中」。"""
    for t in CONFIG["ad_loading_text"]:
        try:
            if d(textContains=t).exists:
                return True
        except Exception:
            pass
    return False


def ensure_on_ads_page(d, timeout=5):
    """确保停在「看广告 领时长」页面。

    竖屏手机分辨率下页面较长，主按钮会被挤到滚动区之外 —— 找不到就上滑几次。
    """
    el, _ = find_entry(d, timeout=timeout)
    if el:
        return True

    # 切到主页 tab（按钮在主页，不在充值中心）
    for t in ["个人中心", "主页"]:
        try:
            tab = d(textContains=t)
            if tab.exists:
                tab.click()
                time.sleep(2.5)
                el, _ = find_entry(d, timeout=3)
                if el:
                    return True
        except Exception:
            pass

    # 上滑找按钮（用相对坐标，不依赖分辨率）
    for _ in range(4):
        try:
            w, h = d.info["displayWidth"], d.info["displayHeight"]
            d.swipe(w // 2, int(h * 0.78), w // 2, int(h * 0.30), 0.25)
        except Exception:
            pass
        time.sleep(1.2)
        el, _ = find_entry(d, timeout=2)
        if el:
            return True
    return False


def is_logged_in(d):
    """界面上有没有「未登录」标志。只作提示，判定一律以接口为准。"""
    for t in CONFIG["login_flags"]:
        try:
            if d(textContains=t).exists:
                return False
        except Exception:
            pass
    return True


def dump_ui(d):
    """把当前界面的控件文本打到日志（排查界面改版用）。"""
    xml = d.dump_hierarchy()
    log("--- 当前界面文本节点 ---")
    for m in re.finditer(r"<node[^>]*>", xml):
        n = m.group(0)

        def g(k):
            r = re.search(k + r'="([^"]*)"', n)
            return r.group(1) if r else ""

        t = (g("text") or g("contentDescription")).strip()
        rid = g("resource-id").split("/")[-1]
        if t or rid:
            log("  %s  %-45s  %s" % (g("bounds"), rid[:45], t[:40]))
    log("前台: %s" % (d.app_current(),))
