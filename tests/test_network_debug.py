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
    handler = next(h for h in opener.handlers if h.__class__.__name__ == "ProxyHandler")
    assert handler.proxies["http"] == "http://127.0.0.1:9001"
    assert network.status()["policy"] == "auto"
    assert dict(os.environ) == before


def test_dead_auto_proxy_degrades_without_environment_mutation(monkeypatch):
    before = dict(os.environ)
    monkeypatch.setattr(network, "_proxy_items", lambda env=None: {"http_proxy": "http://127.0.0.1:9001"})

    def refused(*args, **kwargs):
        raise ConnectionRefusedError("offline test")

    monkeypatch.setattr(network.socket, "create_connection", refused)
    network.configure("auto")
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
    policies = []
    configure = network.configure
    monkeypatch.setattr(network, "configure", lambda policy: (policies.append(policy), configure(policy))[1])
    assert cli.main(["doctor", "--no-proxy"]) == 0
    assert cli.main(["doctor"]) == 0
    assert policies[:3] == ["direct", "auto", "env"]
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

    def reject(ns):
        raise UsageError("fixture validation failure")

    monkeypatch.setattr(cli.tablemode, "prepare", reject)
    assert cli.main(["download", "-r", "SRR1", "--debug", "--no-proxy"]) == 2
    assert not debug.ENABLED
    assert network.current_policy() == "auto"
    assert "fixture validation failure" in capsys.readouterr().err
