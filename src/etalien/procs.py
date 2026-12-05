# -*- coding: utf-8 -*-
"""跑外部命令的统一封装。

pythonw.exe 是 GUI 子系统、没有控制台；它起的 adb / MuMuManager / tasklist
这些控制台程序，Windows 会给每个子进程新配一个控制台窗口 —— 一轮下来满屏闪。
CREATE_NO_WINDOW 抑制掉（第三方库 adbutils 内部也是这么做的）。

所有起子进程的地方都走这里，别直接调 subprocess.run —— 漏一处就闪一处。

收输出时不用管道，改用临时文件。原因：adb 会把自己 detach 成一个常驻 daemon，
daemon 继承了管道的写端，于是「子进程已退出但读端永远等不到 EOF」——
subprocess.run 在超时杀掉 adb 之后还会再 communicate() 一次，直接永久挂死。
文件句柄没有这个问题：子进程退不退出，读文件都不阻塞。

超时一律连进程树一起杀（taskkill /T），不留孤儿。
"""
import os
import subprocess
import tempfile

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_seq = [0]


class Result(object):
    """subprocess.CompletedProcess 的最小子集（returncode / stdout / stderr）。"""

    def __init__(self, returncode, stdout, stderr):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

    def __repr__(self):
        return "Result(rc=%r, out=%r, err=%r)" % (
            self.returncode, (self.stdout or b"")[:80], (self.stderr or b"")[:80])


def _tmpdir():
    """收输出用的目录：放仓库 output 下，不依赖系统临时目录。

    （Windows 上 %TEMP% 有时会继承奇怪的 ACL，写不进去；output 目录一定在。）
    """
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    d = os.path.join(root, "output", "_tmp")
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:
        return tempfile.gettempdir()


def _kill_tree(pid):
    """杀整个进程树 —— adb 会 detach 出 daemon，只杀父进程会留孤儿。"""
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=_NO_WINDOW, timeout=15)
    except Exception:
        try:
            os.kill(pid, 9)
        except Exception:
            pass


def run(cmd, timeout=None, capture_output=False, **kw):
    """跑外部命令并等它结束，一律不弹控制台窗口、一律不会挂死。

    超时返回 Result(returncode=-9, stderr=提示)，而不是抛 TimeoutExpired ——
    上层调用遍布「拿不到就降级继续」，抛异常只会把整轮流程带崩。
    """
    kw.setdefault("creationflags", _NO_WINDOW)

    if not capture_output:
        p = subprocess.Popen(cmd, **kw)
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(p.pid)
            raise
        return Result(p.returncode, b"", b"")

    d = _tmpdir()
    _seq[0] += 1
    tag = "%d_%d" % (os.getpid(), _seq[0])
    fo = os.path.join(d, "o%s.log" % tag)
    fe = os.path.join(d, "e%s.log" % tag)
    kw.setdefault("stdin", subprocess.DEVNULL)
    timed_out = False
    rc = -9
    try:
        with open(fo, "w+b") as f1, open(fe, "w+b") as f2:
            p = subprocess.Popen(cmd, stdout=f1, stderr=f2, **kw)
            try:
                rc = p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(p.pid)
                try:
                    rc = p.wait(timeout=2)
                except Exception:
                    # taskkill 被拦（沙箱 / 权限）时用 TerminateProcess 兜底；
                    # 还杀不掉就不再等了 —— 拿上已有输出返回，别把调用方拖住
                    try:
                        os.kill(p.pid, 9)
                    except Exception:
                        pass
                    rc = -9
            f1.seek(0)
            f2.seek(0)
            out = f1.read()
            err = f2.read()
        if timed_out:
            err = (err + ("\n[procs] 超时 %ss，已终止进程树" % timeout).encode("utf-8"))
        return Result(rc, out, err)
    finally:
        for f in (fo, fe):
            try:
                os.remove(f)
            except Exception:
                pass


def capture(cmd, timeout=30):
    """跑命令并收下输出，返回 (退出码, stdout, stderr)；起不来时退出码给 -1。"""
    try:
        r = run(cmd, capture_output=True, timeout=timeout)
        out = (r.stdout or b"").decode("utf-8", "ignore")
        err = (r.stderr or b"").decode("utf-8", "ignore")
        return r.returncode, out.strip(), err.strip()
    except Exception as e:
        return -1, "", str(e)