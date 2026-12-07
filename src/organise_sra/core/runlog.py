"""run.log: a plain-text record of one organise-sra invocation, in the spirit of GetOrganelle / Trinity logs.

Written to <outdir>/run.log (appended; one block per invocation). Contents:
  header   software + Python version, full command line, working dir, start time
  step     name, start/end time, elapsed, parsed parameters (secrets redacted), files in the output dir
           before the step, files created or changed by the step (size, lines, md5), everything the step printed
  network  every NCBI E-utilities / WoRMS request (endpoint, parameters without email/api_key, HTTP size,
           retries and errors) and a per-step request count
  footer   exit code, total elapsed
No JSON sidecar on purpose: the log is for people. Nothing here changes any result.
"""
import contextvars
import hashlib
import os
import platform
import shlex
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .debug import redact_command, sanitize

SECRET = ("api_key", "api-key", "email", "password", "token")
MD5_MAX = 300 * 1024 * 1024
LIST_MAX = 50                                  # 非 verbose 时 "created or changed" 最多列出的文件数
INTERNAL = ("ena_cache",)                      # 步骤内部塞进 Namespace 的字段, 不是命令行参数
OPTION_DEST: dict = {}                             # 选项串 -> dest, 由 StrictParser 登记
_CUR = contextvars.ContextVar("runlog", default=None)
TOOL_OPTIONS = ("--backend-args", "--fasterq-args")


def stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class RunLogger:
    """一次调用的日志; 实例放在 ContextVar 里, 线程池任务经 copy_context 继承它."""

    def __init__(self, outdir, argv, version, verbose=False):
        outdir = Path(outdir)
        outdir.mkdir(parents=True, exist_ok=True)
        self.fh = open(outdir / "run.log", "a", encoding="utf-8")
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.step, self.nreq, self.params_done, self.verbose = None, 0, False, verbose
        self.argv = []
        self.write("=" * 78)
        self.write(f"organise-sra {version}   started {stamp()}")
        self.write(f"command : organise-sra {' '.join(redact_argv(argv))}")
        self.write(f"cwd     : {Path.cwd()}")
        self.write(f"outdir  : {outdir.resolve()}")
        self.write(f"python  : {platform.python_version()} on {platform.platform()}")
        self.write("=" * 78)

    def write(self, text, echo=True):
        text = sanitize(text)
        text = text if text.endswith("\n") else text + "\n"
        with self.lock:
            if self.fh:
                self.fh.write(text)
                self.fh.flush()
            if self.verbose and echo:
                sys.stderr.write(text)

    def finish(self, rc):
        if self.fh:
            self.write("-" * 78)
            self.write(f"[{stamp()}] finished  exit code {rc}  total elapsed {time.time() - self.t0:.1f} s")
            with self.lock:
                self.fh.close()
                self.fh = None


class NullLogger:
    """没有打开日志 (--no-log、解析阶段、直接调用步骤) 时的占位."""
    step, nreq, params_done, verbose, argv = None, 0, True, False, ()

    def write(self, text):
        pass

    def finish(self, rc):
        pass


NULL = NullLogger()


def current():
    return _CUR.get() or NULL


def active():
    return _CUR.get() is not None


def terminal_stream(stream):
    """Bypass the plain-text log tee for terminal redraws."""
    return stream.real if isinstance(stream, _Tee) else stream


def start(outdir, argv, version, verbose=False):
    """打开 <outdir>/run.log (追加) 并写页眉; 日志实例存进 ContextVar."""
    lg = RunLogger(outdir, argv, version, verbose)
    _CUR.set(lg)
    return lg


def finish(rc):
    lg = _CUR.get()
    if lg:
        lg.finish(rc)
        _CUR.set(None)


def info(msg):
    if active():
        current().write(f"[{stamp()}] {msg}")


def redact_argv(argv):
    out, hide = [], False
    for x in argv:
        if hide:
            out.append(sanitize(x) if hide == "proxy" else _tool_args(x) if hide == "tool" else "***")
            hide = False
        elif x in ("--api-key", "--email"):
            out.append(x)
            hide = True
        elif x == "--proxy":
            out.append(x)
            hide = "proxy"
        elif x in TOOL_OPTIONS:
            out.append(x)
            hide = "tool"
        elif x.split("=", 1)[0] in TOOL_OPTIONS and "=" in x:
            option, value = x.split("=", 1)
            out.append(f"{option}={_tool_args(value)}")
        elif x.startswith(("--api-key=", "--email=")):
            out.append(x.split("=", 1)[0] + "=***")
        elif x.startswith(("--proxy=http://", "--proxy=https://")):
            out.append(sanitize(x))
        else:
            out.append(sanitize(x))
    return out


def _tool_args(value):
    try:
        return shlex.join(redact_command(shlex.split(value)))
    except ValueError:
        return "***"


def explicit_dests(argv):
    """argv 里出现的选项对应的 dest 集合 (用户显式传入的参数)."""
    out = set()
    for tok in argv:
        if tok.startswith("-"):
            d = OPTION_DEST.get(tok.split("=", 1)[0])
            if d:
                out.add(d)
    return out


def params(ns):
    """Log the parameters once per step: only those the user passed explicitly (all of them with --verbose)."""
    lg = current()
    if not active() or lg.params_done:
        return
    lg.params_done = True
    given = explicit_dests(lg.argv)
    lg.write("parameters (final values, defaults included):" if lg.verbose else "parameters (explicitly given):")
    for k, v in sorted(vars(ns).items()):
        if k == "cmd":
            continue
        if not lg.verbose and (k not in given or k in INTERNAL or k.endswith("_list")):
            continue
        if k in ("backend_args", "fasterq_args") and v:
            v = [_tool_args(item) for item in v]
        if k in ("backend_args_list", "fasterq_args_list") and v:
            v = redact_command(v)
        lg.write(f"    {k:<14} = {'***' if k in ('api_key', 'email') and v else v!r}")


def request(kind, target, params_, nbytes=None, err=None, attempt=1):
    """One network request. params_: dict; secrets are dropped."""
    if not active():
        return
    lg = current()
    lg.nreq += 1
    q = " ".join(f"{k}={str(v)[:120]}" for k, v in params_.items() if k not in SECRET and k != "tool")
    tail = f"{nbytes} B" if err is None else f"FAILED (attempt {attempt}): {err}"
    lg.write(f"[{stamp()}] {kind} {target} {q} -> {tail}")


def _snap(d):
    """相对路径 -> (size, mtime_ns); 递归, 跳过隐藏文件/目录 (含锁文件 .*) 和 run.log, 不跟随符号链接目录."""
    out = {}
    for root, dirs, files in os.walk(d, followlinks=False):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        for f in files:
            if f.startswith(".") or (f == "run.log" and Path(root) == d):
                continue
            p = Path(root) / f
            try:
                st = p.stat()
            except OSError:
                continue
            out[p.relative_to(d).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def _md5(p):
    if p.stat().st_size > MD5_MAX:
        return "(skipped, >300 MB)"
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _lines(p):
    if p.suffix not in (".tsv", ".txt", ".csv", ".log", ".json"):
        return ""
    with open(p, "rb") as f:
        return f"{sum(1 for _ in f)} lines, "


class Step:
    """Context manager around one pipeline step; also tees stdout into the log."""

    def __init__(self, name, argv, outdir):
        self.name, self.argv, self.d = name, argv, Path(outdir) if outdir else None

    def __enter__(self):
        if not active():
            return self
        lg = current()
        lg.step, lg.nreq, lg.params_done, lg.argv = self.name, 0, False, list(self.argv)
        self.t = time.time()
        self.before = _snap(self.d) if self.d and self.d.exists() else {}
        current().write("")
        current().write(f"### step: {self.name}   {stamp()}")
        current().write(f"args    : {' '.join(redact_argv(self.argv))}")
        if self.before:
            current().write(f"files in output dir before this step: {len(self.before)}")
            if lg.verbose:
                for n, (s, _) in sorted(self.before.items()):
                    current().write(f"    {n}  ({s} B)")
        self.old = sys.stdout
        sys.stdout = _Tee(self.old)
        return self

    def __exit__(self, et, ev, tb):
        if not active():
            return False
        sys.stdout = self.old
        if et:
            current().write(f"step {self.name} raised {et.__name__}: {ev}")
        after = _snap(self.d) if self.d and self.d.exists() else {}
        new = [n for n in sorted(after) if self.before.get(n) != after[n]]
        current().write("files created or changed by this step:" if new else "files created or changed by this step: none")
        shown = new if current().verbose else new[:LIST_MAX]
        for n in shown:
            p = self.d / n
            current().write(f"    {n}  ({_lines(p)}{after[n][0]} B, md5 {_md5(p)})")
        if len(shown) < len(new):
            current().write(f"    ... (+{len(new) - len(shown)} more)")
        current().write(f"network requests in this step: {current().nreq}")
        current().write(f"step {self.name} elapsed {time.time() - self.t:.1f} s")
        return False


class _Tee:
    def __init__(self, real):
        self.real, self.buf = real, ""
        self.lg = current()

    def write(self, s):
        self.real.write(s)
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self.lg.write("    | " + line)
        return len(s)

    def flush(self):
        self.real.flush()

    def __getattr__(self, k):
        return getattr(self.real, k)
