# -*- coding: utf-8 -*-
"""adb 连接、root 与机型属性注入。

走 adb 而不是 MuMuManager.exe sh：后者超时杀不掉子进程，会把调用它的 Python
一起拖死（实测卡住 10 分钟以上）。命令本身以什么身份执行由调用方保证 ——
要写系统属性就先调 ensure_root()。
"""
import os
import subprocess
import time

from .. import config as cfg
from ..procs import run
from . import emulator
from .config import CONFIG, log

_PRIVATE = {"ready": False}


def start_private_server(adb, force=False):
    """用自己的端口起 adb server，彻底绕开 5037 上的纷争。

    12-05 11:52 实测：MuMu 启动/重启实例的那几分钟里，5037 上的 adb server
    会被反复掐掉 —— 每次调用都打印「daemon not running; starting now at
    tcp:5037」，devices 永远是空的，等满 240 秒直接失败（用户每次自己点都
    是这样，而我 11:57 那次又好了）。换到 5038 后，同一时刻一切正常。

    设置 ADB_SERVER_SOCKET 后 adbutils / uiautomator2 也会走这个端口
    （实测 import 之后再设也生效），所以整条链路只有我们一个 server。
    """
    if _PRIVATE["ready"] and not force:
        return
    port = CONFIG["adb_server_port"]
    try:
        # 必须自己起：设了 ADB_SERVER_SOCKET 的客户端只肯「连」，不肯「起」
        # （会报 cannot start server on remote host）。
        # 输出必须丢给 NUL：daemon 会继承这里的句柄，如果继承我们收输出的
        # 临时文件（用完就删），它下一次写日志就会崩 —— 那正是「每次调用都
        # daemon not running」的成因。
        run([adb, "-P", str(port), "start-server"], timeout=60,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    os.environ["ADB_SERVER_SOCKET"] = "tcp:127.0.0.1:%d" % port
    # adbutils 只认 ANDROID_ADB_SERVER_PORT，而且是在 import 那一刻构造全局
    # AdbClient 时读的 —— 两个都要设，否则它仍去连 5037（那边没人监听，
    # 报 10061 拒绝连接）。
    os.environ["ANDROID_ADB_SERVER_PORT"] = str(port)
    _PRIVATE["ready"] = True
    log("adb server 用独立端口 %d（避开 5037 上被反复重启的那个）" % port)


def shell(adb, cmd, timeout=30):
    """在模拟器里执行 shell 命令，返回 stdout 文本。"""
    try:
        r = run([adb, "-s", cfg.serial(), "shell", cmd],
                capture_output=True, timeout=timeout)
        return (r.stdout or b"").decode("utf-8", "ignore").strip()
    except Exception:
        return ""


def ensure_root(adb):
    """让 adb shell 拿到 root 身份 —— 注入 ro.product.* 需要它。

    MuMu 的 adbd 支持 adb root（回 restarting adbd as root），重启后 id
    就是 uid=0。不要改用 MuMuManager.exe sh：那条通道虽然天生是 root，
    但请求超时杀不掉子进程，会把调用方一起拖死（实测卡 10 分钟以上）。

    adbd 重启会断开连接，所以必须在「adb 已就绪」之后调。
    """
    if shell(adb, "id").startswith("uid=0"):
        return True
    try:
        run([adb, "-s", cfg.serial(), "root"], capture_output=True, timeout=30)
        run([adb, "-s", cfg.serial(), "wait-for-device"],
            capture_output=True, timeout=60)
    except Exception:
        pass
    for _ in range(8):
        if shell(adb, "id").startswith("uid=0"):
            log("adb 已切到 root")
            return True
        time.sleep(3)
    return False


def devices(adb, timeout=20):
    """返回 {serial: state}，例如 {'127.0.0.1:16384': 'device'}。"""
    try:
        out = run([adb, "devices"], capture_output=True, timeout=timeout).stdout
    except Exception:
        return {}
    res = {}
    for line in (out or b"").decode("utf-8", "ignore").splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            res[parts[0]] = parts[1]
    return res


def _pick(devs, want):
    """优先用配置里的 serial；它不在或不是 device，就退到任意一台已就绪的设备。"""
    if devs.get(want) == "device":
        return want, False
    for s in sorted(devs):
        if devs[s] == "device":
            return s, True
    return None, False


def _port_open(host, port, timeout=1.0):
    """端口通不通（只看 TCP 能不能握手，不依赖 adb）。"""
    import socket
    s = socket.socket()
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, port)) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _host_port(serial):
    """把 127.0.0.1:16384 拆成 (host, port)；不是这种形式就返回 (None, None)。"""
    if ":" in serial:
        try:
            h, p = serial.rsplit(":", 1)
            return h, int(p)
        except Exception:
            return None, None
    return None, None


def ensure_ready(adb):
    """确保：模拟器在跑 → adb 可连 → OAID / 品牌属性已注入。

    等 adb 的这几分钟里必须一直有输出 —— 否则界面静止不动，用户只会以为卡死
    （实测：20:26 那次等了 240 秒什么都没打印，用户报「程序卡住」）。
    """
    want = cfg.serial()
    start_private_server(adb)

    # 1) 模拟器实例
    if not emulator.started() and not emulator.start():
        raise SystemExit(1)

    # 2) 等 adb 可连。只认 state==device —— 刚启动时列表里可能已经有这个串号，
    #    但状态是 offline，那时 adb root 会全部落空，品牌属性也刷不进去。
    log("等待模拟器 adb 就绪：%s（最多 %ds）"
        % (want, CONFIG["mumu_boot_timeout"]))
    t0 = time.time()
    note_prev = ""
    killed = False
    recovered = False
    adopted = None
    while time.time() - t0 < CONFIG["mumu_boot_timeout"]:
        elapsed = time.time() - t0
        devs = devices(adb)
        serial, switched = _pick(devs, want)
        if serial:
            if switched:
                cfg.set_runtime("serial", serial)
                adopted = serial
                log("⚠ 配置的 %s 连不上，改用已就绪的 %s" % (want, serial))
            log("adb 已就绪（%.0fs，%s）" % (elapsed, serial))
            break

        # 上次运行留下的连接，实例已换、它起不来 —— 先掐掉再重连
        if devs.get(want) in ("offline", "unauthorized"):
            run([adb, "disconnect", want], capture_output=True, timeout=20)
        r = run([adb, "connect", want], capture_output=True, timeout=20)
        note = ((r.stdout or b"").decode("utf-8", "ignore")
                + (r.stderr or b"").decode("utf-8", "ignore")).strip().replace("\n", " ")

        # adb server 自己可能已经僵了：连了 30 秒还没结果就重启一次 server。
        # 但**只在列表完全是空的时候**才动它 —— devices 里已经有东西（哪怕是
        # offline）说明 server 是活的、只是设备在握手，这时 kill-server 会把
        # 另一个正在跑的窗口刚连上的 server 一起掐掉（12-05 00:53 那次事故）。
        # 5037 上的 server 可能已经被别的工具掐了：只重启我们自己这个端口。
        # （以前这里跑的是默认端口的 kill-server，会把 MuMu 刚连上的 server 一起干掉。）
        if not killed and elapsed > 30 and not devs:
            killed = True
            log("  adb 30 秒没连上且列表为空，重启自己的 adb server 再试…")
            try:
                run([adb, "-P", str(CONFIG["adb_server_port"]), "kill-server"],
                    capture_output=True, timeout=20)
            except Exception:
                pass
            _PRIVATE["ready"] = False
            start_private_server(adb, force=True)

        # 端口一直没人监听，说明实例卡在「MuMu 以为已启动、Android 其实没起来」
        # 的半死状态（实测见过一次：等满 240 秒也连不上）。再拉一次实例。
        host, port = _host_port(want)
        if recovered is False and port and elapsed > 90 and not _port_open(host, port):
            recovered = True
            log("  端口 %d 一直没人监听，重新拉起实例一次…" % port)
            try:
                run([cfg.mumu_manager(), "control", "-v", cfg.vmindex(), "launch"],
                    capture_output=True, timeout=180)
            except Exception as e:
                log("  ! 重新拉起失败：%s" % e)

        # 心跳：前 3 次每次都报，之后每 5 次或内容有变化时报，避免刷屏又不至于静止
        idx = int(elapsed / 3) + 1
        if idx <= 3 or idx % 5 == 0 or note != note_prev:
            log("  [%.0fs] %s%s" % (elapsed, note[:90] if note else "无输出",
                                    "（devices 为空）" if not devs else
                                    "（devices: %s）" % ", ".join(
                                        "%s=%s" % (k, v) for k, v in sorted(devs.items()))))
            note_prev = note
        time.sleep(3)
    else:
        # 超时：把能查的都查一遍打出来，用户可以直接复制给我 / 自己判断
        log("✗ 等不到模拟器 adb 就绪（%ds）" % CONFIG["mumu_boot_timeout"])
        log("  配置 serial : %s" % want)
        devs = devices(adb)
        log("  adb devices : %s" % (
            ", ".join("%s=%s" % (k, v) for k, v in sorted(devs.items())) or "（空）"))
        host, port = _host_port(want)
        if port:
            log("  端口 %d    : %s" % (port, "在监听" if _port_open(host, port) else "没人监听"))
        log("  模拟器进程 : %s" % ("在跑" if emulator.started() else "没跑"))
        log("  adb.exe    : %s" % ("存在" if os.path.exists(adb) else "路径不存在"))
        log("  → 可先跑「诊断」项看完整现场；或在 MuMu 里手动重启实例后重试")
        raise SystemExit(1)
    if adopted:
        log("  本次运行使用 %s" % adopted)

    # 3) 注入 OAID 与品牌属性（MuMu 每次重启都会还原 ro.*），带重试验证。
    #    冷启动时系统可能还没就绪，命令会返回空 → 靠重试兜住。
    if not ensure_root(adb):
        log("⚠ 拿不到 adb root，品牌属性刷不进去 —— 广告多半无填充")
    oaid_value = cfg.oaid()
    brand = oaid = ""
    for i in range(8):
        shell(adb, "setprop persist.oaid %s" % oaid_value)
        for k in CONFIG["brand_props"]:
            shell(adb, "/data/adb/ksud resetprop %s %s" % (k, CONFIG["fake_brand"]))
        brand = shell(adb, "getprop ro.product.manufacturer")
        oaid = shell(adb, "getprop persist.oaid")
        if CONFIG["fake_brand"].lower() in brand.lower() and oaid_value in oaid:
            log("OAID 环境已就绪（brand=%s, oaid=%s…）" % (brand, oaid[:8]))
            return
        log("  属性未生效（brand=%r），重试 %d/8…" % (brand, i + 1))
        time.sleep(4)
    log("⚠ OAID 环境异常（brand=%r, oaid=%r）—— 广告可能无填充" % (brand, oaid[:12]))

    # 3) 注入 OAID 与品牌属性（MuMu 每次重启都会还原 ro.*），带重试验证。
    #    冷启动时系统可能还没就绪，命令会返回空 → 靠重试兜住。
    if not ensure_root(adb):
        log("⚠ 拿不到 adb root，品牌属性刷不进去 —— 广告多半无填充")
    oaid_value = cfg.oaid()
    brand = oaid = ""
    for i in range(8):
        shell(adb, "setprop persist.oaid %s" % oaid_value)
        for k in CONFIG["brand_props"]:
            shell(adb, "/data/adb/ksud resetprop %s %s" % (k, CONFIG["fake_brand"]))
        brand = shell(adb, "getprop ro.product.manufacturer")
        oaid = shell(adb, "getprop persist.oaid")
        if CONFIG["fake_brand"].lower() in brand.lower() and oaid_value in oaid:
            log("OAID 环境已就绪（brand=%s, oaid=%s…）" % (brand, oaid[:8]))
            return
        log("  属性未生效（brand=%r），重试 %d/8…" % (brand, i + 1))
        time.sleep(4)
    log("⚠ OAID 环境异常（brand=%r, oaid=%r）—— 广告可能无填充" % (brand, oaid[:12]))


def _u2_connect(adb):
    """uiautomator2 连设备；server 抽风（10061 拒绝连接）就重启专属 server 再试。

    12-05 实测：ensure_ready 里 server 明明是好的，过一两秒 u2.connect 却报
    「由于目标计算机积极拒绝，无法连接」—— 5038 上的 daemon 被别的东西连带
    杀掉了。重起一次 server 就能连上，不必整个窗口重来。
    """
    import uiautomator2 as u2
    # 万一 adbutils 已经先被别的模块 import 过（全局 AdbClient 已经按 5037
    # 建好），这里直接把端口掰到我们的专属端口上。
    try:
        import adbutils
        adbutils.adb._BaseClient__port = CONFIG["adb_server_port"]
    except Exception:
        pass
    last = None
    for i in range(3):
        for serial in (cfg.serial(), None):
            try:
                d = u2.connect(serial) if serial else u2.connect()
                return d
            except Exception as e:
                last = e
        log("  uiautomator2 连不上 adb server，重启专属 server 再试（%d/3）" % (i + 1))
        try:
            start_private_server(adb, force=True)
        except Exception:
            pass
        time.sleep(3)
    raise last


def connect():
    """连上模拟器，返回 (uiautomator2 设备, adb 路径)。"""
    adb = cfg.adb_path()
    os.environ["ADBUTILS_ADB_PATH"] = adb
    os.environ["PATH"] = os.path.dirname(adb) + os.pathsep + os.environ.get("PATH", "")
    log("adb: %s" % adb)

    ensure_ready(adb)

    d = _u2_connect(adb)
    info = d.info
    w, h = info.get("displayWidth") or 0, info.get("displayHeight") or 0
    log("已连接 %s  %dx%d" % (d.serial, w, h))
    if w > h:
        log("⚠ 当前是横屏。App 为竖屏设计，建议固定为竖屏：")
        log("  MuMuManager.exe setting -v %s -k resolution_mode -val phone.1" % cfg.vmindex())
    return d, adb
