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
import platform
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

SECRET = ("api_key", "api-key", "email", "password", "token")
MD5_MAX = 300 * 1024 * 1024
_CUR = contextvars.ContextVar("runlog", default=None)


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
        self.write("=" * 78)
        self.write(f"organise-sra {version}   started {stamp()}")
        self.write(f"command : organise-sra {' '.join(redact_argv(argv))}")
        self.write(f"cwd     : {Path.cwd()}")
        self.write(f"outdir  : {outdir.resolve()}")
        self.write(f"python  : {platform.python_version()} on {platform.platform()}")
        self.write("=" * 78)

    def write(self, text):
        text = text if text.endswith("\n") else text + "\n"
        with self.lock:
            if self.fh:
                self.fh.write(text)
                self.fh.flush()
            if self.verbose:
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
    step, nreq, params_done = None, 0, True

    def write(self, text):
        pass

    def finish(self, rc):
        pass


NULL = NullLogger()


def current():
    return _CUR.get() or NULL


def active():
    return _CUR.get() is not None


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
            out.append("***")
            hide = False
        elif x in ("--api-key", "--email"):
            out.append(x)
            hide = True
        elif x.startswith(("--api-key=", "--email=")):
            out.append(x.split("=", 1)[0] + "=***")
        else:
            out.append(x)
    return out


def params(ns):
    """Log the final value of every parsed argument (defaults included) once per step."""
    lg = current()
    if not active() or lg.params_done:
        return
    lg.params_done = True
    lg.write("parameters (final values, defaults included):")
    for k, v in sorted(vars(ns).items()):
        if k == "cmd":
            continue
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
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in d.iterdir() if p.is_file() and p.name != "run.log"}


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
        lg.step, lg.nreq, lg.params_done = self.name, 0, False
        self.t = time.time()
        self.before = _snap(self.d) if self.d and self.d.exists() else {}
        current().write("")
        current().write(f"### step: {self.name}   {stamp()}")
        current().write(f"args    : {' '.join(redact_argv(self.argv))}")
        if self.before:
            current().write("files in output dir before this step:")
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
        for n in new:
            p = self.d / n
            current().write(f"    {n}  ({_lines(p)}{after[n][0]} B, md5 {_md5(p)})")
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
