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
import hashlib
import platform
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

_LOCK = threading.Lock()
_ST = {"fh": None, "t0": 0.0, "step": None, "nreq": 0, "params_done": False}
SECRET = ("api_key", "api-key", "email", "password", "token")
MD5_MAX = 300 * 1024 * 1024


def active():
    return _ST["fh"] is not None


def _w(text):
    with _LOCK:
        if _ST["fh"]:
            _ST["fh"].write(text if text.endswith("\n") else text + "\n")
            _ST["fh"].flush()


def stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def info(msg):
    if active():
        _w(f"[{stamp()}] {msg}")


def start(outdir, argv, version):
    """Open <outdir>/run.log for appending and write the header."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    _ST.update(fh=open(outdir / "run.log", "a", encoding="utf-8"), t0=time.time(), step=None, nreq=0)
    _w("=" * 78)
    _w(f"organise-sra {version}   started {stamp()}")
    _w(f"command : organise-sra {' '.join(redact_argv(argv))}")
    _w(f"cwd     : {Path.cwd()}")
    _w(f"outdir  : {outdir.resolve()}")
    _w(f"python  : {platform.python_version()} on {platform.platform()}")
    _w("=" * 78)


def finish(rc):
    if active():
        _w("-" * 78)
        _w(f"[{stamp()}] finished  exit code {rc}  total elapsed {time.time() - _ST['t0']:.1f} s")
        _ST["fh"].close()
        _ST["fh"] = None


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
    if not active() or _ST["params_done"]:
        return
    _ST["params_done"] = True
    _w("parameters (final values, defaults included):")
    for k, v in sorted(vars(ns).items()):
        _w(f"    {k:<14} = {'***' if k in ('api_key', 'email') and v else v!r}")


def request(kind, target, params_, nbytes=None, err=None, attempt=1):
    """One network request. params_: dict; secrets are dropped."""
    if not active():
        return
    _ST["nreq"] += 1
    q = " ".join(f"{k}={str(v)[:120]}" for k, v in params_.items() if k not in SECRET and k != "tool")
    tail = f"{nbytes} B" if err is None else f"FAILED (attempt {attempt}): {err}"
    _w(f"[{stamp()}] {kind} {target} {q} -> {tail}")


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
        _ST.update(step=self.name, nreq=0, params_done=False)
        self.t = time.time()
        self.before = _snap(self.d) if self.d and self.d.exists() else {}
        _w("")
        _w(f"### step: {self.name}   {stamp()}")
        _w(f"args    : {' '.join(redact_argv(self.argv))}")
        if self.before:
            _w("files in output dir before this step:")
            for n, (s, _) in sorted(self.before.items()):
                _w(f"    {n}  ({s} B)")
        self.old = sys.stdout
        sys.stdout = _Tee(self.old)
        return self

    def __exit__(self, et, ev, tb):
        if not active():
            return False
        sys.stdout = self.old
        if et:
            _w(f"step {self.name} raised {et.__name__}: {ev}")
        after = _snap(self.d) if self.d and self.d.exists() else {}
        new = [n for n in sorted(after) if self.before.get(n) != after[n]]
        _w("files created or changed by this step:" if new else "files created or changed by this step: none")
        for n in new:
            p = self.d / n
            _w(f"    {n}  ({_lines(p)}{after[n][0]} B, md5 {_md5(p)})")
        _w(f"network requests in this step: {_ST['nreq']}")
        _w(f"step {self.name} elapsed {time.time() - self.t:.1f} s")
        return False


class _Tee:
    def __init__(self, real):
        self.real, self.buf = real, ""

    def write(self, s):
        self.real.write(s)
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            _w("    | " + line)
        return len(s)

    def flush(self):
        self.real.flush()

    def __getattr__(self, k):
        return getattr(self.real, k)
