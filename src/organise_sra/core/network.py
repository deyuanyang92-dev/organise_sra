"""Process-local proxy policy for urllib and child processes; never changes os.environ."""
import os
import socket
import sys
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

_POLICY = "auto"
_PROBED = False
_PROBE = "not checked"
_WARNED = False


def configure(policy="auto"):
    """Set process-local policy (auto/direct/env or an HTTP(S) proxy URL)."""
    global _POLICY, _PROBED, _PROBE, _WARNED
    _POLICY = policy or "auto"
    _PROBED, _PROBE, _WARNED = False, "not checked", False


def current_policy():
    return _POLICY


def _proxy_items(env=None):
    source = os.environ if env is None else env
    return {k: v for k, v in source.items() if k.lower() in ("http_proxy", "https_proxy", "all_proxy") and v}


def _effective():
    if _POLICY == "direct":
        return {}
    if _POLICY not in ("auto", "env"):
        return {"http": _POLICY, "https": _POLICY}
    items = _proxy_items()
    out = {}
    for key, value in items.items():
        if key.lower() in ("http_proxy", "https_proxy") and value.lower().startswith(("http://", "https://")):
            out[key.lower().replace("_proxy", "")] = value
    if not out:
        for key, value in items.items():
            if key.lower() == "all_proxy" and value.lower().startswith(("http://", "https://")):
                out.update(http=value, https=value)
    return out


def _preflight():
    global _PROBED, _PROBE, _POLICY, _WARNED
    if _PROBED or _POLICY == "direct":
        return
    _PROBED = True
    proxy = next(iter(_effective().values()), "")
    if not proxy:
        _PROBE = "no HTTP proxy"
        return
    parsed = urlsplit(proxy)
    if not parsed.hostname or parsed.port is None:
        _PROBE = "proxy has no host/port"
        return
    start = time.monotonic()
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=0.5):
            _PROBE = f"reachable {time.monotonic()-start:.3f}s"
    except OSError as exc:
        _PROBE = f"unreachable {type(exc).__name__}: {exc} ({time.monotonic()-start:.3f}s)"
        if _POLICY == "auto":
            _POLICY = "direct"
            if not _WARNED:
                print(f"[network] auto proxy unavailable at {parsed.hostname}:{parsed.port}; using direct for this process ({exc})",
                      file=sys.stderr)
                _WARNED = True
        else:
            raise OSError(f"proxy unavailable: {_PROBE}") from exc


def opener():
    """Return a local urllib opener governed by current policy."""
    _preflight()
    return build_opener(ProxyHandler(_effective()))


def child_env(env=None):
    """Copy environment and apply policy to that copy; parent environment stays untouched."""
    _preflight()
    child = dict(os.environ if env is None else env)
    keys = [k for k in child if k.lower() in ("http_proxy", "https_proxy", "all_proxy")]
    if _POLICY == "direct":
        for key in keys:
            child.pop(key, None)
    elif _POLICY not in ("auto", "env"):
        for key in keys:
            if key.lower() in ("http_proxy", "https_proxy", "all_proxy"):
                child.pop(key, None)
        child.update(HTTP_PROXY=_POLICY, HTTPS_PROXY=_POLICY, http_proxy=_POLICY, https_proxy=_POLICY)
    else:
        for key in keys:
            if key.lower() == "all_proxy" and child[key].lower().startswith("socks"):
                child.pop(key, None)
    return child


def external_args(name):
    """Tool-specific switches that enforce direct mode without touching global configuration."""
    if _POLICY != "direct":
        return []
    return {"aria2": ["--all-proxy="], "curl": ["--noproxy", "*"], "wget": ["--no-proxy"]}.get(name, [])


def status():
    """Safe process policy snapshot."""
    try:
        _preflight()
    except OSError:
        pass
    return {"policy": _POLICY, "probe": _PROBE, "variables": dict(_proxy_items())}
