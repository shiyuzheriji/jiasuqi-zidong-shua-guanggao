# -*- coding: utf-8 -*-
"""adb 连接、root 与机型属性注入。

走 adb 而不是 MuMuManager.exe sh：后者超时杀不掉子进程，会把调用它的 Python
一起拖死（实测卡住 10 分钟以上）。命令本身以什么身份执行由调用方保证 ——
要写系统属性就先调 ensure_root()。
"""
import os
import socket
import subprocess
import time

from .. import OUT_DIR
from .. import config as cfg
from ..procs import run
from . import emulator
from .config import CONFIG, log

_PRIVATE = {"ready": False, "port": None}
_SERVER_LOG = os.path.join(OUT_DIR, "adb_server.log")
_DAEMON_LOG = os.path.join(OUT_DIR, "adb_daemon.log")
_TMPDIR = os.path.join(OUT_DIR, "_tmp")
_DEFAULT_PORT = 5037


def _prepare_child_env():
    """给 adb 子进程准备「一定能写」的临时目录与 daemon 日志路径。

    12-06 实测（用户机器上每次自己点都复发的那个毛病）：
        F adb : main.cpp:55 cannot open C:\\Users\\ASUS\\AppData\\Local\\Temp\\adb.log
    adb daemon 启动时要把 stdout/stderr 重定向到 %TEMP%\\adb.log，打不开就
    FATAL 自杀 —— 客户端于是每次都打印「daemon not running; starting now at
    tcp:5037」、devices 永远为空，脚本只能空等 240 秒。原因可能是那个文件被
    残留进程占着、ACL 坏了，或被杀软锁了。

    对策两条，都做：
      ① ANDROID_ADB_LOG_PATH 把 daemon 日志指到仓库 output 目录（adb 36.0.0
         实测认这个变量，daemon 能正常起来）；
      ② 顺手探一下 %TEMP% 能不能写，不能写就整体换成 output\\_tmp。
    """
    os.makedirs(_TMPDIR, exist_ok=True)
    os.environ["ANDROID_ADB_LOG_PATH"] = _DAEMON_LOG
    temp = os.environ.get("TEMP") or ""
    writable = False
    if temp:
        probe = os.path.join(temp, "_adb_probe_%d.tmp" % os.getpid())
        try:
            with open(probe, "wb") as f:
                f.write(b"x")
            os.remove(probe)
            writable = True
        except Exception:
            writable = False
    if not writable:
        os.environ["TEMP"] = _TMPDIR
        os.environ["TMP"] = _TMPDIR
        log("⚠ 系统临时目录不可写（%s），改用 %s" % (temp or "未设置", _TMPDIR))


def _port_up(port, host="127.0.0.1", timeout=1.0):
    """端口上真的有东西在监听吗 —— 不靠「命令返回 0」猜，直接连一下。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _clear_adb_env():
    """启动前先清掉继承来的 adb 环境变量。

    12-05 13:44 用户自己点「刷时长」时的现场：进程刚起来 0 秒就报
    `cannot start server on remote host` —— 这是**外部环境**里残留了
    ADB_SERVER_SOCKET 才会出现的报错（设了它就只肯连、不肯起 server）。
    所以每次都由我们自己决定端口，不接受继承。
    """
    os.environ.pop("ADB_SERVER_SOCKET", None)
    os.environ.pop("ANDROID_ADB_SERVER_PORT", None)


def _adb_raw(adb, port, args, timeout=30):
    """用指定端口跑一条 adb 命令，输出落到**常驻**文件里。

    不能用 procs.run 的临时文件：daemon 会继承这个句柄，文件一删它下次写
    日志就崩（这正是「每次调用都 daemon not running」的老病根）。这里用
    output/adb_server.log，只追加、不删除，句柄永远有效，还顺便留下现场。
    """
    try:
        os.makedirs(os.path.dirname(_SERVER_LOG), exist_ok=True)
        with open(_SERVER_LOG, "ab") as f:
            f.write(("\n$ adb -P %d %s\n" % (port, " ".join(args))).encode("utf-8"))
            f.flush()
            return run([adb, "-P", str(port)] + list(args), timeout=timeout,
                       stdout=f, stderr=f)
    except Exception as e:
        log("  ! adb 调用失败：%s" % e)
        return None


def start_private_server(adb, force=False):
    """用自己的端口起 adb server，彻底绕开 5037 上的纷争。

    12-05 11:52 实测：MuMu 启动/重启实例的那几分钟里，5037 上的 adb server
    会被反复掐掉 —— 每次调用都打印「daemon not running; starting now at
    tcp:5037」，devices 永远是空的，等满 240 秒直接失败。

    12-05 15:38 又踩了一次：命令返回了，但 5038 上其实没人在听，于是后面
    每条 adb 都报 `cannot start server on remote host`。所以这里不信返回码，
    **起完必须连得上端口才算成功**；连不上就再起一次，仍不行就干脆退回
    5037（那里起码还能碰运气，总比一直空转 240 秒强）。
    """
    port = int(CONFIG["adb_server_port"])
    if _PRIVATE["ready"] and not force and _port_up(_PRIVATE["port"] or port):
        return
    if not force and _PRIVATE["ready"] and _PRIVATE["port"] == _DEFAULT_PORT:
        return

    _prepare_child_env()                  # 先保证 daemon 有地方写日志（这是真凶）
    _clear_adb_env()                      # 再清掉继承来的端口设定

    def _try_start(p, tries=2):
        """起 daemon 并确认端口真的在监听；成功返回 True。"""
        if _port_up(p):
            return True
        for attempt in range(1, tries + 1):
            _adb_raw(adb, p, ["kill-server"], timeout=20)
            time.sleep(0.6)
            _adb_raw(adb, p, ["start-server"], timeout=45)
            for _ in range(16):           # 最多等 8 秒让 daemon 把端口 bind 上
                if _port_up(p):
                    return True
                time.sleep(0.5)
            log("  ! 端口 %d 第 %d 次没起来，再试一次…" % (p, attempt))
        return _port_up(p)

    # 阶梯：专属端口 → 默认 5037（那边可能已经有 MuMu/别家起的健康 daemon）
    chosen = None
    if _try_start(port):
        chosen = port
    elif _try_start(_DEFAULT_PORT):
        chosen = _DEFAULT_PORT
        log("⚠ 专属端口 %d 起不来，改用 5037 —— 可能被别的工具（GlideX 等）干扰" % port)
    else:
        chosen = _DEFAULT_PORT
        log("✗ 5038 与 5037 都起不来。最后 10 行 daemon 日志：")
        try:
            lines = open(_DAEMON_LOG, encoding="utf-8", errors="replace").read().splitlines()
            for line in lines[-10:]:
                log("    " + line)
        except Exception:
            pass

    if chosen == port:
        os.environ["ADB_SERVER_SOCKET"] = "tcp:127.0.0.1:%d" % port
        # adbutils 只认 ANDROID_ADB_SERVER_PORT，而且是在 import 那一刻构造
        # 全局 AdbClient 时读的 —— 两个都要设，否则它仍去连 5037。
        os.environ["ANDROID_ADB_SERVER_PORT"] = str(port)
        log("adb server 用独立端口 %d（已确认在监听）" % port)
    else:
        os.environ["ANDROID_ADB_SERVER_PORT"] = str(_DEFAULT_PORT)
    _PRIVATE.update(ready=True, port=chosen)

    # adbutils 的全局实例在 import 时就定了端口，这里同步一次，省得它偷偷回 5037
    try:
        import adbutils
        adbutils.adb._BaseClient__port = _PRIVATE["port"] or port
    except Exception:
        pass


def effective_port():
    """当前实际在用的 adb 端口（测试与诊断用）。"""
    return _PRIVATE["port"] or int(CONFIG["adb_server_port"])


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
    """返回 {serial: state}，例如 {'127.0.0.1:16384': 'device'}。

    每次调用前顺手确认 server 还活着：daemon 被别的工具掐掉后，adb 只会
    一直报 `cannot start server on remote host`，devices 永远是空 —— 与其
    空转 240 秒，不如当场重起一个。
    """
    port = _PRIVATE["port"]
    if port and port != _DEFAULT_PORT and not _port_up(port):
        log("  adb server 掉了，重新拉起（端口 %d）…" % port)
        start_private_server(adb, force=True)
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


def _candidates(want, span=2):
    """MuMu 的 adb 端口会漂移：16384 被别的实例占走时会换到 16385/16383。

    这是从 AzurLaneAutoScript 抄来的思路（它的 adb_connect 里对 MuMu12
    做了 ±1/±2 的暴力 connect）。这里只挑**端口确实在监听**的候选，不做无脑扫。
    """
    host, port = _host_port(want)
    if not port:
        return []
    out = []
    for d in (1, -1, 2, -2):
        p = port + d
        if p <= 0 or p > 65535:
            continue
        if _port_open(host, p, timeout=0.3):
            out.append("%s:%d" % (host, p))
    return out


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
    shifted = False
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

        # 端口漂移：MuMu 发现 16384 被占会自己换端口，配置里的 serial 就永远连不上。
        # 45 秒还没设备时试一下邻近端口（只在真有人监听时才试）。
        if not shifted and elapsed > 45 and not devs:
            shifted = True
            cands = _candidates(want)
            if cands:
                for cand in cands:
                    run([adb, "connect", cand], capture_output=True, timeout=20)
                log("  配置的 %s 连不上，试了邻近端口：%s" % (want, ", ".join(cands)))

        # 上次运行留下的连接，实例已换、它起不来 —— 先掐掉再重连
        if devs.get(want) in ("offline", "unauthorized"):
            run([adb, "disconnect", want], capture_output=True, timeout=20)
        r = run([adb, "connect", want], capture_output=True, timeout=20)
        note = ((r.stdout or b"").decode("utf-8", "ignore")
                + (r.stderr or b"").decode("utf-8", "ignore")).strip()
        note = " ".join(note.split())          # 压掉 \r 与换行，日志才不会被截断成半句

        # adb server 自己可能已经僵了：连了 30 秒还没结果就重启一次 server。
        # 但**只在列表完全是空的时候**才动它 —— devices 里已经有东西（哪怕是
        # offline）说明 server 是活的、只是设备在握手，这时 kill-server 会把
        # 另一个正在跑的窗口刚连上的 server 一起掐掉（12-05 00:53 那次事故）。
        # 5037 上的 server 可能已经被别的工具掐了：只重启我们自己这个端口。
        # （以前这里跑的是默认端口的 kill-server，会把 MuMu 刚连上的 server 一起干掉。）
        if not killed and elapsed > 30 and not devs:
            killed = True
            log("  adb 30 秒没连上且列表为空，重启自己的 adb server 再试…")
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
            shown = note if len(note) <= 140 else note[:137] + "…"
            log("  [%.0fs] %s%s" % (elapsed, shown if note else "无输出",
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
        adbutils.adb._BaseClient__port = effective_port()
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


def ensure_keep_alive_off():
    """关掉 MuMu 的「应用保活」。

    12-06 实测（用户「每次自己启动都失败」的真凶之一）：app_keptlive=true 时，
    MuMu 会把**每个新启动的 App** 挪到一块独立的虚拟屏上（dumpsys 里
    displayId=2/3/4…，屏幕名 mumuscreenNNN），而 adb 的 uiautomator 只能看到
    displayId=0（MuMu 桌面）。于是脚本抓到的永远是桌面，必然
    「✗ 未找到「看广告」入口」；用明日方舟做对照也一样被分到新屏，说明不是
    外星仔特有。把 app_keptlive 设为 false 并重启模拟器后，App 立刻回到 0 号屏。

    返回 True 表示这次改过设置（调用方要提示用户重启模拟器）。
    """
    if os.name != "nt":
        return False
    try:
        mumu = cfg.mumu_manager()
    except Exception:
        return False
    idx = str(cfg.vmindex())
    r = run([mumu, "setting", "-v", idx, "-k", "app_keptlive"], timeout=20)
    out = (r.stdout or "") + (r.stderr or "")
    if '"true"' not in out.lower():
        return False
    run([mumu, "setting", "-v", idx, "-k", "app_keptlive", "-val", "false"], timeout=20)
    log("已关闭 MuMu 的「应用保活」—— 它会把 App 挪到独立虚拟屏上跑，"
        "adb 只能看 0 号屏，脚本就会一直找不到「看广告」。")
    log("  这个改动要重启一次模拟器才生效。")
    return True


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
