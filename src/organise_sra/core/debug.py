"""Small, opt-in diagnostics that never write to stdout."""

import contextvars
import os
import re
import sys
import time
import traceback
from pathlib import Path

_ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-?]*[ -/]*[@-~]|[@-_])")
_SECRET = re.compile(r"([a-z][a-z0-9+.-]*://)[^/?#@\s'\"]+@", re.I)
_CREDENTIAL_OPTIONS = frozenset({
    "-u", "-U", "--user", "--proxy-user", "--http-user", "--http-passwd", "--http-password",
    "--https-user", "--https-passwd", "--https-password", "--all-proxy-user", "--all-proxy-passwd",
    "--all-proxy-password", "--http-proxy-user", "--http-proxy-passwd", "--http-proxy-password",
    "--https-proxy-user", "--https-proxy-passwd", "--https-proxy-password", "--proxy-password",
    "--password", "--api-key", "--token", "--access-token", "--email", "--bearer", "--oauth2-bearer",
    "-H", "--header", "--proxy-header", "--cookie", "-b",
})
_STARTED = time.monotonic()
ENABLED = False
log_sink = contextvars.ContextVar("debug log sink", default=None)


def enable(enabled=True):
    global ENABLED
    ENABLED = enabled


def sanitize(value):
    """Remove proxy userinfo, API-key values and terminal control sequences."""
    value = _ANSI.sub("", str(value))
    value = _SECRET.sub(r"\1***@", value)
    value = re.sub(r"""(?i)(api[_-]?key['"]?\s*[=:]\s*['"]?)[^&\s,;'"]+""", r"\1***", value)
    value = re.sub(r"(?i)(--api-key(?:['\", ]+|=))(['\"]?)[^'\",\s\]]+", r"\1\2***", value)
    value = re.sub(
        r"(?i)([?&](?:email|token|access_token|signature|sig|x-amz-[^=&]+)=)[^&#\s'\"]*",
        r"\1***",
        value,
    )
    return value


def redact_command(argv):
    """Copy a subprocess argv for logging and hide credentials passed as options."""
    safe = []
    hide = False
    for value in argv:
        arg = str(value)
        option, equals, _ = arg.partition("=")
        if hide:
            safe.append("***")
            hide = False
        elif option in _CREDENTIAL_OPTIONS:
            safe.append(option + ("=***" if equals else ""))
            hide = not equals
        elif arg.startswith(("-u", "-U", "-H")) and not arg.startswith("--"):
            safe.append(arg[:2] + "***")
        else:
            safe.append(sanitize(arg))
    return safe


def emit(message, logfile=None):
    """Write a timestamped, sanitized diagnostic to stderr and optional log."""
    now = time.time()
    stamp = time.strftime("%H:%M:%S", time.localtime(now)) + f".{int((now % 1) * 1000):03d}"
    line = "\n".join(f"[DEBUG {stamp}] {row}" for row in sanitize(message).splitlines())
    print(line, file=sys.stderr, flush=True)
    sink = log_sink.get()
    if sink:
        sink(line)
    if logfile:
        path = Path(logfile)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(_ANSI.sub("", line) + "\n")


def trace(message, logfile=None):
    if ENABLED:
        emit(message, logfile)


def trace_exception(message):
    if ENABLED:
        emit(f"{message}\n{traceback.format_exc()}")


def proxy_snapshot(state):
    """Return safe diagnostic snapshot without changing inherited variables."""
    variables = {
        k: sanitize(v)
        for k, v in os.environ.items()
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
    }
    state["policy"] = sanitize(state["policy"])
    state["probe"] = sanitize(state["probe"])
    state["effective"] = {k: sanitize(v) for k, v in state.get("effective", {}).items()}
    state["variables"] = {k: sanitize(v) for k, v in state["variables"].items()}
    return {"proxy_variables": variables, **state, "elapsed": round(time.monotonic() - _STARTED, 3)}


def proxy_diff(before, after):
    left, right = before.get("proxy_variables", {}), after.get("proxy_variables", {})
    keys = sorted(set(left) | set(right))
    changes = {
        key: {"before": left.get(key), "after": right.get(key)} for key in keys if left.get(key) != right.get(key)
    }
    return changes or "no proxy environment changes"


def failure_debug_hint(kind, backend="", source="", transport="", *, route, policy, ipv4):
    """Format a download failure from a read-only network snapshot."""
    lines = [f"[Debug] 代理: {route} | policy={policy} | "
             f"ipv4_only={ipv4 if ipv4 is not None else 'auto'} | 归类: {kind}"]
    details = " / ".join(filter(None, (backend, source, transport)))
    if details:
        lines.append(f"[Debug] 下载路径: {details}")
    if kind in ("network", "slow_speed"):
        lines.append("[Debug] " + ("检查代理连通性，或显式使用 --no-proxy 测试直连。" if route.startswith("ACTIVE")
                                   else "用 --proxy http://host:port 指定代理，或用 --no-proxy 显式允许直连。"
                                   if route.startswith("UNCONFIGURED")
                                   else "检查当前网络，或用 --proxy http://host:port 指定代理。"))
    if "aria2" in (backend + " " + transport).lower() and "socks" in route.lower():
        lines.append("[Debug] aria2c 需要 HTTP(S) 代理；请配置 HTTP 代理端口，或使用 curl 并配置其 SOCKS 代理。")
    if kind == "notfound":
        lines.append("[Debug] 数据源没有该资源，请核对 Run 编号和数据源。")
    if kind == "disk":
        lines.append("[Debug] 检查下载目录和临时目录的磁盘空间或配额。")
    return sanitize("\n".join(lines))


def sratoolkit_proxy_setting():
    path = Path.home() / ".ncbi" / "user-settings.mkfg"
    if not path.is_file():
        return "not present"
    try:
        match = re.search(r"/http/proxy/enabled\s*=\s*(\S+)", path.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        return f"read failed ({type(exc).__name__})"
    return match.group(1).strip("\"'") if match else "not set"
