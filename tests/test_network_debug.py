import os
from pathlib import Path

import pytest

from organise_sra.acquire import benchmark, doctor
from organise_sra.acquire.sources.ena import row_files
from organise_sra.acquire.transports.external import engine_cmd
from organise_sra.core import config, debug, network
from organise_sra.core.exceptions import UsageError
from organise_sra.core.io.intable import read_ids
from organise_sra.ncbi.eutils import Eutils


def test_proxy_validation_and_socks_child_environment():
    assert config.check_proxy("https://proxy.example:8443") == "https://proxy.example:8443"
    assert config.check_proxy("env") == "env"
    original = {"all_proxy": "socks5://127.0.0.1:1080", "PATH": "/bin"}
    network.configure("direct")
    child = network.child_env(original)
    assert "all_proxy" not in child
    assert original["all_proxy"].startswith("socks5://")
    network.configure("auto")


def test_network_proxy_is_in_v2_config_allowlist(tmp_path):
    data = config.validate({"version": 2, "network": {"proxy": "https://proxy.example:8443"}}, tmp_path / "cfg")
    assert data["network"] == {"proxy": "https://proxy.example:8443"}
    assert config.to_v2(data)["network"] == data["network"]


def test_network_policy_does_not_change_process_environment(monkeypatch):
    before = dict(os.environ)
    monkeypatch.setattr(network, "_proxy_items", lambda env=None: {"http_proxy": "http://127.0.0.1:9001"})
    monkeypatch.setattr(network.socket, "create_connection", lambda *a, **k: _SocketContext())
    network.configure("auto")
    opener = network.opener()
    handler = next(h for h in opener.handlers if getattr(h, "proxies", None))
    assert handler.proxies["http"] == "http://127.0.0.1:9001"
    assert network.status()["policy"] == "auto"
    assert dict(os.environ) == before


def test_dead_auto_proxy_requires_opt_in_without_environment_mutation(monkeypatch):
    before = dict(os.environ)
    monkeypatch.setattr(network, "_proxy_items", lambda env=None: {"http_proxy": "http://127.0.0.1:9001"})

    def refused(*args, **kwargs):
        raise ConnectionRefusedError("offline test")

    monkeypatch.setattr(network.socket, "create_connection", refused)
    network.configure("auto")
    with pytest.raises(OSError, match="--proxy-fallback-direct"):
        network.require_route()
    assert network.current_policy() == "auto"
    network.configure("auto", fallback_direct=True)
    assert network.status()["policy"] == "direct"
    assert dict(os.environ) == before


class _SocketContext:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_no_proxy_external_switches_are_explicit():
    network.configure("direct")
    assert "--all-proxy=" in engine_cmd("aria2", "https://example/x", Path("x"), 1)
    assert "*" in engine_cmd("curl", "https://example/x", Path("x"), 1)
    assert "--no-proxy" in engine_cmd("wget", "https://example/x", Path("x"), 1)
    network.configure("auto")


def test_ena_submitted_fastq_fallback_pairs_md5():
    got = row_files(
        {
            "fastq_ftp": "",
            "fastq_md5": "",
            "fastq_bytes": "",
            "submitted_ftp": "ftp://host/a.fastq.gz;ftp://host/read.fq.gz;ftp://host/a.txt",
            "submitted_md5": "aaa;bbb;ccc",
        }
    )
    assert got == [("https://host/a.fastq.gz", "aaa", 0), ("https://host/read.fq.gz", "bbb", 0)]


def test_plain_text_list_splits_semicolon_comma_skips_header_and_deduplicates(tmp_path):
    path = tmp_path / "runs.txt"
    path.write_text("Run\nERR12015740;SRR123456,ERR12015740\n", encoding="utf-8")
    ids = read_ids(path)
    assert ids.runs == ["ERR12015740", "SRR123456"]
    assert ids.invalid == []


def test_cli_debug_writes_only_sanitized_stderr(monkeypatch, capsys):
    from organise_sra.cli import main as cli

    monkeypatch.setattr(cli.MODULES["doctor"], "run", lambda args: 0)
    monkeypatch.setattr(network.socket, "create_connection", lambda *a, **k: _SocketContext())
    assert cli.main(["doctor", "--network-debug", "--proxy", "http://user:secret@127.0.0.1:8888"]) == 0
    out, err = capsys.readouterr()
    assert out == ""
    assert "[DEBUG " in err
    assert "secret" not in err
    network.configure("auto")


def test_cli_proxy_overrides_config_and_config_overrides_auto(monkeypatch):
    from organise_sra.cli import main as cli

    monkeypatch.setattr(cli.MODULES["doctor"], "run", lambda args: 0)
    monkeypatch.setattr(config, "read", lambda: {"download": {}, "tools": {}, "ncbi": {}, "network": {"proxy": "env"}})
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:8000")
    monkeypatch.setattr(network.socket, "create_connection", lambda *a, **k: _SocketContext())
    policies = []
    configure = network.configure
    def track(policy, *args):
        policies.append(policy)
        return configure(policy, *args)

    monkeypatch.setattr(network, "configure", track)
    assert cli.main(["doctor", "--no-proxy"]) == 0
    assert cli.main(["doctor"]) == 0
    assert policies[:3] == ["direct", "direct", "env"]
    network.configure("auto")


def test_metadata_retry_debug_redacts_credentials(capsys):
    attempts = []

    def transport(url):
        attempts.append(url)
        if len(attempts) == 1:
            raise TimeoutError("fixture timeout")
        return "{}"

    debug.enable()
    client = Eutils(transport=transport, sleep=lambda _: None, api_key="private-key", email="me@example.test")
    assert client.get("esearch.fcgi", {"db": "sra"}, expect="json") == "{}"
    out, err = capsys.readouterr()
    assert len(attempts) == 2
    assert not out
    assert "GET https://" in err and "attempt=2/" in err
    assert "retry delay=1s" in err and "elapsed=" in err
    assert "Traceback" in err and "TimeoutError: fixture timeout" in err
    assert "private-key" not in err and "me%40example.test" not in err


def test_benchmark_timeout_uses_network_policy_and_redacts_url(monkeypatch, capsys):
    def fail(req, **kwargs):
        assert req.get_header("Range") == "bytes=0-0"
        assert kwargs["timeout"] == 0.1
        raise TimeoutError("fixture timeout")

    class Opener:
        open = staticmethod(fail)

    monkeypatch.setattr(network, "opener", Opener)
    network.configure("direct")
    debug.enable()
    result = benchmark.measure("https://example.test/object?X-Amz-Signature=secret", 1e-9, 0.1)
    assert result["status"] == "timeout"
    assert result["bytes"] == 0
    out, err = capsys.readouterr()
    assert not out
    assert "route=direct timeout=0.1s" in err
    assert "elapsed=" in err and "Traceback" in err
    assert "secret" not in err


@pytest.mark.parametrize(
    "args",
    [
        ["--mb", "nan"],
        ["--timeout", "inf"],
        ["--mb", "0"],
        ["--timeout", "-1"],
    ],
)
def test_benchmark_rejects_invalid_limits_before_network(args, monkeypatch):
    monkeypatch.setattr(benchmark, "run_sources", lambda *a: pytest.fail("unexpected benchmark"))
    with pytest.raises(UsageError, match="有限正数"):
        doctor.main(["--benchmark", *args])


def test_debug_state_is_restored_when_download_validation_fails(monkeypatch, capsys):
    from organise_sra.cli import main as cli

    network.configure("auto", fallback_direct=True)
    before = network.settings()

    def reject(ns):
        raise UsageError("fixture validation failure")

    monkeypatch.setattr(cli.tablemode, "prepare", reject)
    assert cli.main(["download", "-r", "SRR1", "--debug", "--no-proxy"]) == 2
    assert not debug.ENABLED
    assert network.settings() == before and network.current_policy() == "auto"
    assert "fixture validation failure" in capsys.readouterr().err


@pytest.fixture
def local_http():
    from contextlib import ExitStack
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.server.requests.append(self.path)
            body = self.server.body
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ExitStack() as stack:
        def start(body):
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
            server.requests, server.body = [], body
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            stack.callback(worker.join)
            stack.callback(server.shutdown)
            return f"http://127.0.0.1:{server.server_port}", server.requests

        yield start


def test_live_proxy_routes_urllib_and_cleans_child_env(monkeypatch, local_http):
    target, origin_requests = local_http(b"origin")
    proxy, proxy_requests = local_http(b"proxy")
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("https_proxy", proxy)
    monkeypatch.setenv("all_proxy", "socks://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    network.configure("auto")
    before = dict(os.environ)
    bind = network.socket.socket.bind

    def reject_ipv6(sock, address):
        assert address[0] != "::1", "unexpected IPv6 probe with a live proxy"
        return bind(sock, address)

    monkeypatch.setattr(network.socket.socket, "bind", reject_ipv6)
    with network.open_url(target + "/object") as response:
        assert response.read() == b"proxy"
    child = network.child_env()
    assert child["http_proxy"] == child["https_proxy"] == proxy
    assert "no_proxy" not in child
    assert "all_proxy" not in child and "ALL_PROXY" not in child
    assert proxy_requests == [target + "/object"] and not origin_requests
    assert dict(os.environ) == before


def test_closed_proxy_and_explicit_direct_are_loopback_only(monkeypatch, local_http, capsys):
    import socket
    import time

    target, requests = local_http(b"origin")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
        network.configure("auto")
        start = time.monotonic()
        with pytest.raises(OSError, match="ConnectionRefusedError"):
            network.open_url(target)
        assert network.current_policy() == "auto"
        assert not requests
        network.configure("auto", fallback_direct=True)
        network.require_route()
        assert time.monotonic() - start <= 0.5
        assert network.current_policy() == "direct"
        assert "connection refused" in capsys.readouterr().err

        for policy in ("env", f"http://127.0.0.1:{port}"):
            network.configure(policy, fallback_direct=True)
            with pytest.raises(OSError, match="ConnectionRefusedError"):
                network.open_url(target)
            assert network.current_policy() == policy

    network.configure("direct", True)
    monkeypatch.setenv("ftp_proxy", "fixture")
    monkeypatch.setenv("no_proxy", "fixture")
    assert not any(k.lower().endswith("_proxy") for k in network.child_env())
    with network.open_url(target) as response:
        assert response.read() == b"origin"
    assert requests == ["/"]
    assert "-4" in engine_cmd("curl", target, Path("x"), 1)
    assert "-4" in engine_cmd("wget", target + "/file", Path("x"), 1)
    assert "--disable-ipv6=true" in engine_cmd("aria2", target, Path("x"), 1)


@pytest.mark.parametrize("error", [TimeoutError("timeout"), PermissionError("denied")])
def test_auto_proxy_only_falls_back_on_refused(monkeypatch, error):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:8000")

    def fail(*args, **kwargs):
        assert kwargs["timeout"] == 0.3
        raise error

    monkeypatch.setattr(network.socket, "create_connection", fail)
    network.configure("auto", fallback_direct=True)
    with pytest.raises(OSError, match="proxy unavailable"):
        network.require_route()
    assert network.current_policy() == "auto"


def test_socks_diagnostics_are_read_only_and_redacted(monkeypatch):
    monkeypatch.setenv("ALL_PROXY", "socks5://user:secret@127.0.0.1:8080")
    network.configure("auto")
    before = dict(os.environ)
    with pytest.raises(OSError, match=r"ALL_PROXY=socks5://\*\*\*@127"):
        network.require_route()
    monkeypatch.setattr(network.socket, "create_connection", lambda *a, **k: pytest.fail("unexpected probe"))

    hint = network.failure_debug_hint("HTTP(S) proxy required", transport="aria2")
    assert "ACTIVE" in hint and "归类: network" in hint and "aria2c" in hint
    assert "secret" not in hint
    assert dict(os.environ) == before and network.current_policy() == "auto"


def test_unconfigured_auto_requires_explicit_route(monkeypatch):
    network.configure("auto", fallback_direct=True)
    monkeypatch.setattr(network.socket, "create_connection", lambda *a, **k: pytest.fail("unexpected probe"))
    with pytest.raises(OSError, match="--no-proxy"):
        network.open_url("https://example.test")
    with pytest.raises(OSError, match="--no-proxy"):
        network.child_env()
    assert network.current_policy() == "auto"


def test_auto_ipv4_with_unavailable_ipv6(monkeypatch, local_http):
    target, _ = local_http(b"origin")
    bind = network.socket.socket.bind

    def unsupported(sock, address):
        if address[0] == "::1":
            raise OSError("IPv6 unavailable")
        return bind(sock, address)

    monkeypatch.setattr(network.socket.socket, "bind", unsupported)
    network.configure("direct")
    assert network.ipv4_only()
    with network.open_url(target) as response:
        assert response.read() == b"origin"


def test_aria2_allocation_clamp_and_source_connection_limit(capsys):
    from types import SimpleNamespace

    from organise_sra.acquire.backends.native import connections_for

    cmd = engine_cmd("aria2", "https://fixture.test/run", Path("x"), 100, extra=["--file-allocation=prealloc"])
    assert cmd[cmd.index("-x") + 1] == cmd[cmd.index("-s") + 1] == "16"
    assert [arg for arg in cmd if arg.startswith("--file-allocation=")][-1] == "--file-allocation=none"
    assert "--connections 100 adjusted to 16" in capsys.readouterr().err
    args = SimpleNamespace(connections=8)
    assert connections_for(args, "aria2", "ena-fastq") == 4
    assert connections_for(args, "aria2", "ena-sra") == 4
    assert connections_for(args, "aria2", "aws-http") == 8
    args.connections_forced = True
    assert connections_for(args, "aria2", "ena-fastq") == 8


def test_debug_file_has_no_ansi_or_secrets(tmp_path, capsys):
    log = tmp_path / "diagnostics.log"
    debug.emit("\x1b[31mhttp://user:secret@127.0.0.1\x1b[0m\napi_key=private", log)
    out, err = capsys.readouterr()
    assert not out
    assert err == log.read_text()
    assert all(line.startswith("[DEBUG ") for line in err.splitlines())
    assert all(secret not in err for secret in ("\x1b", "secret", "private"))


def test_https_proxy_carries_https_connect(tmp_path, monkeypatch):
    import select
    import shutil
    import socket
    import ssl
    from contextlib import ExitStack
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from organise_sra.core import procs

    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("openssl is needed to generate a loopback-only test certificate")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    result = procs.capture([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                            "-keyout", str(key), "-out", str(cert)])
    assert result.returncode == 0, result.stderr
    monkeypatch.setenv("SSL_CERT_FILE", str(cert))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    tunnels = []

    class Origin(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "7")
            self.end_headers()
            self.wfile.write(b"payload")

        def log_message(self, *args):
            pass

    class Proxy(Origin):
        def do_CONNECT(self):
            assert self.path == f"127.0.0.1:{origin_port}"
            tunnels.append(self.path)
            with socket.create_connection(("127.0.0.1", origin_port), 2) as upstream:
                self.send_response(200)
                self.end_headers()
                peers = {self.connection: upstream, upstream: self.connection}
                while True:
                    readable = [self.connection] if self.connection.pending() else select.select(list(peers), [], [], 2)[0]
                    if not readable:
                        return
                    for peer in readable:
                        data = peer.recv(65536)
                        if not data:
                            return
                        peers[peer].sendall(data)

    with ExitStack() as stack:
        def serve(handler):
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), handler))
            server.socket = tls.wrap_socket(server.socket, server_side=True)
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            stack.callback(worker.join)
            stack.callback(server.shutdown)
            return server.server_port

        origin_port = serve(Origin)
        proxy_port = serve(Proxy)
        network.configure(f"https://127.0.0.1:{proxy_port}")
        with network.open_url(f"https://127.0.0.1:{origin_port}/object", timeout=2) as response:
            assert response.read() == b"payload"
        assert tunnels == [f"127.0.0.1:{origin_port}"]


def test_sparse_aria2_control_file_is_not_reported_as_payload(tmp_path):
    from organise_sra.acquire.reporter import Reporter

    run = "SRR123"
    data = tmp_path / f"{run}.fastq.gz"
    with data.open("wb") as stream:
        stream.truncate(1 << 30)
    data.with_suffix(".gz.aria2").write_bytes(b"control")
    (tmp_path / "SRR1234.fastq.gz").write_bytes(b"another run")
    reporter = Reporter([run], 1, tmp_path, {run: 1 << 29}, tty=False)
    assert reporter._run_bytes(run) == 0


def test_submitted_fastq_name_is_discoverable_by_download_verifier():
    from organise_sra.acquire.backends.native import ena_output_names

    files = [("https://fixture.test/m64000.ccs.fq.gz", "md5", 0)]
    assert ena_output_names("ERR12015740", files) == ["ERR12015740.fastq.gz"]
