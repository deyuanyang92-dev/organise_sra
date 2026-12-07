"""Process-local proxy policy for urllib and child processes."""

import base64
import http.client
import os
import socket
import threading
import time
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPHandler, HTTPSHandler, ProxyHandler, Request, build_opener

from . import debug, progress
from .proxy_tls import HTTPSProxyConnection

_POLICY = "auto"
_IPV4 = "auto"
_DIRECT = False
_FALLBACK_DIRECT = False
_FALLBACK_NOTICE = ""
_PROBES: dict = {}
_LOCK = threading.Lock()
_IPV6 = None


def configure(policy="auto", ipv4="auto", fallback_direct=False, fallback_notice=""):
    global _POLICY, _IPV4, _DIRECT, _IPV6, _FALLBACK_DIRECT, _FALLBACK_NOTICE
    _POLICY, _IPV4, _FALLBACK_DIRECT = policy, ipv4, fallback_direct
    _FALLBACK_NOTICE = fallback_notice
    _DIRECT, _IPV6 = bool(fallback_notice), None
    _PROBES.clear()


def current_policy():
    return "direct" if _DIRECT else _POLICY


def settings():
    return _POLICY, _IPV4, _FALLBACK_DIRECT, _FALLBACK_NOTICE


def fallback_notice():
    return _FALLBACK_NOTICE


def _proxy_items(env=None):
    source = os.environ if env is None else env
    return {k: v for k, v in source.items() if k.lower() in ("http_proxy", "https_proxy", "all_proxy") and v}


def _effective(env=None):
    if current_policy() == "direct":
        return {}
    if _POLICY not in ("auto", "env"):
        return dict.fromkeys(("http", "https"), _POLICY)
    items = _proxy_items(env)
    values = {k.lower(): v for k, v in items.items() if k.isupper()}
    values.update({k.lower(): v for k, v in items.items() if not k.isupper()})
    proxies = {k[:-6]: v for k, v in values.items() if v.lower().startswith(("http://", "https://"))}
    common = proxies.get("all") or proxies.get("https") or proxies.get("http")
    if not common and (values or _POLICY == "env"):
        variables = ", ".join(f"{key}={debug.sanitize(value)}" for key, value in items.items())
        raise OSError(f"HTTP(S) proxy required: {variables or 'no proxy environment variables'}. "
                      "urllib / aria2c 需要 HTTP(S) 代理，请配置 HTTP 代理端口或显式使用 --no-proxy。")
    if common:
        return {scheme: proxies.get(scheme, common) for scheme in ("http", "https")}
    return {}


def _preflight(env=None, *, allow_unconfigured=False):
    global _DIRECT, _FALLBACK_NOTICE
    with _LOCK:
        proxies = _effective(env)
        if not proxies and current_policy() != "direct" and not allow_unconfigured:
            raise OSError("HTTP(S) proxy required: no proxy environment variables. "
                          "请用 --proxy http://host:port 指定代理，或用 --no-proxy 显式允许直连。")
        failures = []
        endpoints = set()
        for proxy in dict.fromkeys(proxies.values()):
            try:
                parsed = urlsplit(proxy)
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                if not parsed.hostname:
                    raise ValueError("missing host")
            except ValueError as exc:
                raise OSError(f"invalid HTTP proxy: {debug.sanitize(proxy)}") from exc
            endpoint = parsed.hostname, port
            endpoints.add(endpoint)
            if endpoint not in _PROBES:
                start = time.monotonic()
                try:
                    with socket.create_connection(endpoint, timeout=0.3):
                        pass
                    error = None
                except OSError as exc:
                    error = exc
                _PROBES[endpoint] = error, time.monotonic() - start
            error, _ = _PROBES[endpoint]
            if error:
                failures.append((endpoint, error))
        if not failures:
            return proxies
        if _POLICY == "auto" and _FALLBACK_DIRECT and len(failures) == len(endpoints) and all(
            isinstance(error, ConnectionRefusedError) for _, error in failures
        ):
            _DIRECT = True
            hosts = ", ".join(f"{host}:{port}" for (host, port), _ in failures)
            _FALLBACK_NOTICE = (f"!! proxy connection refused ({hosts}); using direct for this process "
                                "(--proxy-fallback-direct)")
            debug.emit(_FALLBACK_NOTICE)
            return {}
        endpoint, error = failures[0]
        hint = "请检查代理是否运行；如需直连请显式使用 --no-proxy。"
        if _POLICY == "auto" and isinstance(error, ConnectionRefusedError):
            hint += "也可使用 --proxy-fallback-direct 允许代理连接均被拒时回退直连。"
        raise OSError(f"proxy unavailable at {endpoint[0]}:{endpoint[1]}: {type(error).__name__}: "
                      f"{debug.sanitize(error)}. {hint}") from error


def ipv4_only(probe=True):
    global _IPV6
    if _IPV4 != "auto":
        return _IPV4
    if current_policy() != "direct":
        return False
    if _IPV6 is None and not probe:
        return None
    with _LOCK:
        if _IPV6 is None:
            try:
                with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
                    sock.bind(("::1", 0))
                _IPV6 = True
            except OSError:
                _IPV6 = False
                debug.trace("IPv6 loopback unavailable; using IPv4")
    return not _IPV6


def _connect_ipv4(address, timeout, source_address=None):
    error = None
    for family, kind, proto, _, target in socket.getaddrinfo(*address, socket.AF_INET, socket.SOCK_STREAM):
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(target)
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    raise OSError(f"IPv4 connection failed for {address[0]}") from error


class _HTTP4(http.client.HTTPConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_ipv4


class _HTTPS4(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_ipv4


class _HTTPSProxy4(HTTPSProxyConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect_ipv4


class _HTTPHandler(HTTPHandler):
    def __init__(self, force_ipv4):
        super().__init__()
        self.force_ipv4 = force_ipv4

    def http_open(self, req):
        if getattr(req, "tls_proxy", False):
            return self.do_open(_HTTPSProxy4 if self.force_ipv4 else HTTPSProxyConnection, req)
        return self.do_open(_HTTP4 if self.force_ipv4 else http.client.HTTPConnection, req)


class _HTTPSHandler(HTTPSHandler):
    def __init__(self, force_ipv4):
        super().__init__()
        self.force_ipv4 = force_ipv4

    def https_open(self, req):
        if getattr(req, "tls_proxy", False):
            connection = _HTTPSProxy4 if self.force_ipv4 else HTTPSProxyConnection
        else:
            connection = _HTTPS4 if self.force_ipv4 else http.client.HTTPSConnection
        return self.do_open(connection, req, context=self._context)


class _StrictProxyHandler(ProxyHandler):
    """An active route applies even when the inherited no_proxy matches the target."""

    def proxy_open(self, req, proxy, scheme):
        parsed = urlsplit(proxy)
        if parsed.username is not None:
            credentials = f"{unquote(parsed.username)}:{unquote(parsed.password or '')}"
            token = base64.b64encode(credentials.encode()).decode("ascii")
            req.add_unredirected_header("Proxy-Authorization", f"Basic {token}")
        req.tls_proxy = parsed.scheme == "https"
        port = parsed.port or (443 if req.tls_proxy else 80)
        host = parsed.netloc.rsplit("@", 1)[-1] if parsed.port is not None else f"{parsed.netloc.rsplit('@', 1)[-1]}:{port}"
        req.set_proxy(host, scheme)
        return None


def opener(proxies=None, force_ipv4=None):
    """Construct an opener without installing global urllib handlers."""
    if proxies is None:
        proxies = _preflight()
    if force_ipv4 is None:
        force_ipv4 = ipv4_only()
    handlers = [_HTTPHandler(force_ipv4), _HTTPSHandler(force_ipv4)]
    return build_opener(_StrictProxyHandler(proxies) if proxies else ProxyHandler({}), *handlers)


def inherited_opener(force_ipv4=False):
    """Build the transfer child's opener from its already-filtered environment."""
    return opener(_effective(), force_ipv4)


def open_url(url, data=None, timeout=60):
    if not debug.ENABLED:
        return opener().open(url, data=data, timeout=timeout)
    req = url if isinstance(url, Request) else Request(url, data=data)
    start = time.monotonic()
    try:
        client = opener()
        debug.trace(f"HTTP {req.get_method()} {req.full_url} policy={current_policy()} "
                    f"route={_effective().get(req.type) or 'direct'} timeout={timeout}s")
        response = client.open(req, data=data, timeout=timeout)
    except Exception:
        debug.trace_exception(f"HTTP {req.full_url} failed elapsed={time.monotonic() - start:.3f}s")
        raise
    debug.trace(f"HTTP {req.full_url} status={response.status} elapsed={time.monotonic() - start:.3f}s")
    return response


def child_env(env=None, *, allow_unconfigured=False):
    """Apply the current route to a copy of the child's environment."""
    proxies = _preflight(env, allow_unconfigured=allow_unconfigured)
    child = dict(os.environ if env is None else env)
    if current_policy() == "direct":
        child = {k: v for k, v in child.items() if not k.lower().endswith("_proxy")}
    else:
        for key in list(child):
            if key.lower().endswith("_proxy"):
                child.pop(key)
        for scheme, value in proxies.items():
            child[f"{scheme}_proxy"] = child[f"{scheme.upper()}_PROXY"] = value
    changed = {k: debug.sanitize(child[k]) if k in child else None for k in sorted(set(child) | set(os.environ))
               if k.lower().endswith("_proxy") and child.get(k) != os.environ.get(k)}
    debug.trace(f"child proxy environment diff: {changed or 'no changes'}")
    return child


def external_args(name):
    proxies = _preflight(allow_unconfigured=True)
    args = []
    if current_policy() == "direct":
        args += {"aria2": ["--all-proxy=", "--http-proxy=", "--https-proxy="],
                 "curl": ["--noproxy", "*"], "wget": ["--no-proxy"]}.get(name, [])
    elif proxies:
        args += {"aria2": ["--no-proxy="], "curl": ["--noproxy", ""],
                 "wget": ["-e", "use_proxy=yes", "-e", "no_proxy="]}.get(name, [])
    if ipv4_only():
        args += {"aria2": ["--disable-ipv6=true"], "curl": ["-4"], "wget": ["-4"]}.get(name, [])
    return args


def using_proxy():
    return bool(_preflight())


def require_route(*, allow_unconfigured=False):
    """Fail early for unavailable proxies before entering a fallback chain."""
    _preflight(allow_unconfigured=allow_unconfigured)


def proxy_description():
    """Describe the selected route without testing or changing it."""
    if current_policy() == "direct":
        return "DIRECT" + (" (代理回退)" if _DIRECT else " (已显式启用)")
    if _POLICY not in ("auto", "env"):
        return "ACTIVE (" + debug.sanitize(_POLICY) + ")"
    items = _proxy_items()
    if not items:
        return "UNCONFIGURED (未检测到代理环境变量)"
    return "ACTIVE (" + ", ".join(f"{key}={debug.sanitize(value)}" for key, value in items.items()) + ")"


def failure_debug_hint(why, backend="", source="", transport=""):
    """Explain a failure without probing or changing network settings."""
    return debug.failure_debug_hint(progress.classify_failure(None, why), backend, source, transport,
                                   route=proxy_description(), policy=current_policy(), ipv4=ipv4_only(probe=False))


def status():
    try:
        effective = _preflight()
    except OSError as exc:
        effective = {}
        probe = str(exc)
    else:
        probe = ", ".join(f"{host}:{port}: {'unreachable' if error else 'reachable'} ({elapsed:.3f}s)"
                          for (host, port), (error, elapsed) in _PROBES.items()) or "no HTTP proxy"
    return {"policy": current_policy(), "probe": probe, "variables": dict(_proxy_items()),
            "effective": effective, "ipv4_only": ipv4_only()}
