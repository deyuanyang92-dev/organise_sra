"""Small, opt-in diagnostics that never write to stdout."""

import os
import re
import sys
import time
import traceback
from pathlib import Path

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SECRET = re.compile(r"(https?://)[^/?#@\s'\"]+@", re.I)
_STARTED = time.monotonic()
ENABLED = False


def enable(enabled=True):
    global ENABLED
    ENABLED = enabled


def sanitize(value):
    """Remove proxy userinfo, API-key values and terminal control sequences."""
    value = _ANSI.sub("", str(value))
    value = _SECRET.sub(r"\1***@", value)
    value = re.sub(r"(?i)(api[_-]?key[=: ]+)[^&\s,;]+", r"\1***", value)
    value = re.sub(r"(?i)(--api-key(?:['\", ]+|=))(['\"]?)[^'\",\s\]]+", r"\1\2***", value)
    value = re.sub(
        r"(?i)([?&](?:email|token|access_token|signature|sig|x-amz-[^=&]+)=)[^&#\s'\"]*",
        r"\1***",
        value,
    )
    return value


def emit(message, logfile=None):
    """Write a timestamped, sanitized diagnostic to stderr and optional log."""
    stamp = time.strftime("%H:%M:%S") + f".{int((time.time() % 1) * 1000):03d}"
    line = f"[DEBUG {stamp}] {sanitize(message)}"
    print(line, file=sys.stderr, flush=True)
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
    state["variables"] = {k: sanitize(v) for k, v in state["variables"].items()}
    return {"proxy_variables": variables, **state, "elapsed": round(time.monotonic() - _STARTED, 3)}


def proxy_diff(before, after):
    left, right = before.get("proxy_variables", {}), after.get("proxy_variables", {})
    keys = sorted(set(left) | set(right))
    changes = {
        key: {"before": left.get(key), "after": right.get(key)} for key in keys if left.get(key) != right.get(key)
    }
    return changes or "no proxy environment changes"


def sratoolkit_proxy_setting():
    path = Path.home() / ".ncbi" / "user-settings.mkfg"
    if not path.is_file():
        return "not present"
    try:
        match = re.search(r"/http/proxy/enabled\s*=\s*(\S+)", path.read_text(encoding="utf-8", errors="replace"))
    except OSError as exc:
        return f"read failed ({type(exc).__name__})"
    return match.group(1).strip("\"'") if match else "not set"
