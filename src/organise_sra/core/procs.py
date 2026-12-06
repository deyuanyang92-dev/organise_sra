"""下载子进程的统一入口与 Ctrl+C 处理 (零依赖).

- spawn / run: 所有下载子进程自成进程组 (start_new_session), 登记 pgid; 终端的 SIGINT 不再直接打到子进程,
  由 interrupt_guard 的处理器统一决定怎么停.
- 第一次 SIGINT/SIGTERM: 置位 STOP, 向全部活跃进程组发 SIGTERM (aria2c 等借此落盘控制文件, 保留断点).
- 第二次: 向全部进程组发 SIGKILL, 清理终端后 os._exit(130), 不打印 Traceback.
- STOP 置位后新启动的进程立即被杀, 堵住 "扫描之后才启动" 的竞态.
"""
import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import debug

STOP = threading.Event()
_LOCK = threading.Lock()
_PROCS = {}  # type: dict  # pid -> Popen


def reset():
    STOP.clear()


def _killpg(p, sig):
    try:
        os.killpg(os.getpgid(p.pid), sig)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            p.send_signal(sig)
        except (ProcessLookupError, OSError):
            pass


def kill_all(sig=signal.SIGTERM):
    """向全部登记的活跃进程组发信号 -> 已发送的进程组个数."""
    with _LOCK:
        procs = [p for p in _PROCS.values() if p.poll() is None]
    for p in procs:
        _killpg(p, sig)
    return len(procs)


def active():
    with _LOCK:
        return sum(1 for p in _PROCS.values() if p.poll() is None)


def spawn(cmd, **kw):
    """subprocess.Popen, 但自成进程组并登记. STOP 已置位则启动后立即 SIGKILL."""
    kw.setdefault("start_new_session", True)
    p = subprocess.Popen(cmd, **kw)
    with _LOCK:
        _PROCS[p.pid] = p
    if STOP.is_set():
        _killpg(p, signal.SIGKILL)
    return p


def _forget(p):
    with _LOCK:
        _PROCS.pop(p.pid, None)


def run(cmd, **kw):
    """subprocess.run 的替身 (只支持 stdout/stderr/env/cwd 等 Popen 参数) -> CompletedProcess."""
    debug.trace(f"child start path={cmd[0] if cmd else ''} argv={cmd}")
    output_log = kw.get("stdout")
    p = spawn(cmd, **kw)
    try:
        p.wait()
    except BaseException:
        _killpg(p, signal.SIGKILL)
        p.wait()
        raise
    finally:
        _forget(p)
    debug.trace(f"child exit path={cmd[0] if cmd else ''} code={p.returncode}")
    if debug.ENABLED and kw.get("stderr") is subprocess.STDOUT and getattr(output_log, "name", None):
        try:
            path = Path(output_log.name)
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 4096))
                summary = stream.read().decode("utf-8", errors="replace")[-500:]
            debug.trace(f"child stderr/log summary: {summary}")
        except OSError as exc:
            debug.trace(f"child stderr/log summary unavailable: {type(exc).__name__}: {exc}")
    return subprocess.CompletedProcess(cmd, p.returncode)


def capture(cmd, text=True, timeout=None, **kw):
    """跑一个短命令并取输出 -> CompletedProcess(stdout, stderr). 超时抛 subprocess.TimeoutExpired (进程组已杀);
    退出码非 0 不抛; env / cwd 等 Popen 参数照传."""
    start = time.monotonic()
    debug.trace(f"child start path={cmd[0] if cmd else ''} timeout={timeout}s argv={cmd}")
    kw["stdout"] = subprocess.PIPE
    kw["stderr"] = subprocess.PIPE
    kw["universal_newlines"] = bool(text)
    p = spawn(cmd, **kw)
    try:
        out, err = p.communicate(timeout=timeout)
    except BaseException:
        _killpg(p, signal.SIGKILL)
        p.communicate()
        debug.trace_exception(f"child failed path={cmd[0]} timeout={timeout}s elapsed={time.monotonic() - start:.3f}s")
        raise
    finally:
        _forget(p)
    debug.trace(f"child exit path={cmd[0] if cmd else ''} code={p.returncode} stderr={debug.sanitize((err or '')[-500:])}")
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


def wait_proc(p):
    """等一个 spawn 出来的进程结束并注销 (Popen 对象由调用方持有)."""
    try:
        return p.wait()
    finally:
        _forget(p)


@contextlib.contextmanager
def interrupt_guard(on_force=None, err=None):
    """池运行期间接管 SIGINT/SIGTERM (只在主线程安装; 其它线程只靠 STOP 事件). 退出时还原处理器."""
    reset()
    err = err or sys.stderr
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    count = [0]

    def handler(signum, frame):
        count[0] += 1
        if count[0] == 1:
            STOP.set()
            n = kill_all(signal.SIGTERM)
            print(f"[!] 收到 Ctrl+C: 已停止派发, 正在终止 {n} 个活跃下载 (再按一次强退)", file=err, flush=True)
            return
        n = kill_all(signal.SIGKILL)
        if on_force:
            try:
                on_force()
            except Exception:    # noqa: BLE001  强退路径上的清理不得再抛
                pass
        print(f"[!] 强退: 已 SIGKILL {n} 个进程组, 断点残留保留; 重跑同一命令即可续传", file=err, flush=True)
        os._exit(130)

    old = {s: signal.signal(s, handler) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for s, h in old.items():
            signal.signal(s, h)
        reset()                  # 退出后不留 STOP: 否则后续 spawn 会被当场杀掉
