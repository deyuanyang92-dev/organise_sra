"""doctor --benchmark: 本地 http.server (支持 Range) 实测、排序规则、--apply 写回、aria2c 缺失跳过 (全部离线)."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from organise_sra.acquire import benchmark
from organise_sra.acquire.sources.base import SOURCE_CHAIN, effective_chain
from organise_sra.cli.main import main
from organise_sra.core import config
from organise_sra.core.exceptions import UsageError

BODY = bytes(range(256)) * 4096  # 1 MiB


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        if self.path == "/missing":
            self.send_error(404)
            return
        if self.path == "/denied":
            self.send_error(403)
            return
        end = len(BODY) - 1
        rng = self.headers.get("Range", "")
        if rng.startswith("bytes="):
            end = min(int(rng.split("=")[1].split("-")[1]), end)
        self.send_response(206)
        self.send_header("Content-Length", str(end + 1))
        self.end_headers()
        self.wfile.write(BODY[: end + 1])


@pytest.fixture
def server(monkeypatch):
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    p = tmp_path / "config.json"
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(p))
    return p


def row(src, fmt, mbps, status="ok"):
    return {
        "source": src,
        "format": fmt,
        "url": "u",
        "status": status,
        "ttfb_ms": 5,
        "mbps": mbps,
        "bytes": 1,
        "note": "",
    }


def test_measure_ok_reads_only_requested_range(server):
    r = benchmark.measure(server + "/f", mb=0.5, timeout=5)
    assert r["status"] == "ok" and r["bytes"] == 512 * 1024 and r["mbps"] > 0 and r["ttfb_ms"] >= 0


def test_measure_status_classes(server):
    assert benchmark.measure(server + "/missing", 1, 5)["status"] == "unavailable"
    assert benchmark.measure(server + "/denied", 1, 5)["status"] == "blocked"
    assert benchmark.measure("http://127.0.0.1:1/x", 1, 2)["status"] == "blocked"  # 连接被拒


def test_rank_prefers_fastq_within_070_threshold():
    fq_slightly_slower = [row("ena-fastq", "fastq.gz", 8.0), row("aws-http", ".sra", 10.0), row("ena-sra", ".sra", 1.0)]
    assert benchmark.rank(fq_slightly_slower)[:3] == ["ena-fastq", "aws-http", "ena-sra"]  # 8 >= 0.7 x 10
    fq_much_slower = [row("ena-fastq", "fastq.gz", 6.0), row("aws-http", ".sra", 10.0), row("ena-sra", ".sra", 1.0)]
    assert benchmark.rank(fq_much_slower)[:3] == ["aws-http", "ena-fastq", "ena-sra"]  # 6 < 0.7 x 10
    assert benchmark.FASTQ_PREFERENCE == 0.70


def test_rank_failed_after_ok_and_sra_tools_last():
    rows = [
        row("ena-fastq", "fastq.gz", None, "timeout"),
        row("aws-http", ".sra", 3.0),
        row("ena-sra", ".sra", None, "blocked"),
    ]
    chain = benchmark.rank(rows)
    assert chain[0] == "aws-http" and chain[-1] == "sra-tools" and set(chain) == set(SOURCE_CHAIN)


def test_locate_and_run_sources_with_fake_fetch(server):
    sdl = json.dumps({"result": [{"files": [{"locations": [{"link": server + "/s3.sra", "service": "s3"}]}]}]})
    ena_fq = "run_accession\tfastq_ftp\tfastq_md5\tfastq_bytes\nSRR1\t127.0.0.1/fq.gz\tabc\t10\n"

    def fetch(url, *a, **k):
        return sdl if "sdl" in url or "locate" in url else ena_fq

    rows = benchmark.run_sources(
        "SRR1",
        1,
        5,
        fetch=fetch,
        measure_fn=lambda u, mb, t: {"status": "ok", "ttfb_ms": 1, "mbps": 2.0, "bytes": 1, "note": ""},
    )
    assert [r["source"] for r in rows] == list(benchmark.HTTP_SOURCES)


def test_compare_skipped_without_aria2c(monkeypatch):
    monkeypatch.setattr(benchmark.tool_env, "find_tool", lambda name: None)
    comp = benchmark.compare_connections([row("aws-http", ".sra", 3.0)])
    assert "aria2c" in comp["skipped"]
    assert "未实测" in " ".join(benchmark.recommend([row("aws-http", ".sra", 3.0)], comp)["why"])
    assert benchmark.recommend([row("aws-http", ".sra", 3.0)], comp)["downloader"] is None


def test_compare_and_recommend_gain_threshold():
    rows = [row("aws-http", ".sra", 3.0)]
    fake = lambda exe, url, n, s: 1e6 if n == 1 else 3e6  # noqa: E731
    comp = benchmark.compare_connections(rows, tool="/x/aria2c", timed=fake)
    assert comp["gain"] == pytest.approx(3.0) and benchmark.recommend(rows, comp)["downloader"] == "aria2"
    slow = benchmark.compare_connections(rows, tool="/x/aria2c", timed=lambda e, u, n, s: 1e6)
    assert benchmark.recommend(rows, slow)["downloader"] == "curl"


def test_format_report_prints_rule_and_chain():
    rows = [row("ena-fastq", "fastq.gz", 5.0), row("aws-http", ".sra", 6.0), row("ena-sra", ".sra", 1.0)]
    comp = {"skipped": "未找到 aria2c"}
    out = "\n".join(benchmark.format_report("SRR1", 8, 8, rows, comp, benchmark.recommend(rows, comp)))
    assert "0.7" in out and "推荐回退链: ena-fastq -> aws-http -> ena-sra -> sra-tools" in out and "跳过" in out


def test_apply_writes_config_backs_up_and_resets_pinned_source(cfg):
    cfg.write_text(json.dumps({"version": 2, "native": {"source": "aws-http"}}))
    rec = {
        "sources": ["aws-http", "ena-fastq", "ena-sra", "sra-tools"],
        "downloader": "aria2",
        "methods": ["aws-http", "ena-ftp", "prefetch"],
        "why": [],
    }
    notes = benchmark.apply_recommendation(rec)
    got = config.read()["download"]
    assert got["sources"] == rec["sources"] and got["methods"] == rec["methods"] and got["downloader"] == "aria2"
    assert got["source"] == "auto" and got["benchmark_at"] and any("重置为 auto" in n for n in notes)
    assert cfg.with_name("config.json.bak").exists()
    raw = json.loads(cfg.read_text())
    assert raw["native"]["sources"] == rec["sources"] and "benchmark_at" in raw["native"]


def test_effective_chain_priority():
    assert effective_chain(SimpleNamespace(source="auto")) == list(SOURCE_CHAIN)
    assert effective_chain(SimpleNamespace(source="auto", sources=["aws-http", "sra-tools"])) == [
        "aws-http",
        "sra-tools",
    ]
    assert effective_chain(SimpleNamespace(source="ena-sra", sources=["aws-http"])) == ["ena-sra"]


def test_config_validates_sources(cfg):
    config.save({"download": {"sources": ["aws-http", "ena-fastq"]}})
    assert config.read()["download"]["sources"] == ["aws-http", "ena-fastq"]
    for bad in (["nope"], ["aws-http", "aws-http"], ["auto"], []):
        with pytest.raises(UsageError):
            config.save({"download": {"sources": bad}})


def test_doctor_benchmark_cli_no_apply_leaves_config_untouched(cfg, monkeypatch, capsys):
    cfg.write_text(json.dumps({"version": 2, "native": {"source": "ena-sra"}}))
    before = cfg.read_bytes()
    rows = [row("ena-fastq", "fastq.gz", 5.0), row("aws-http", ".sra", 2.0), row("ena-sra", ".sra", None, "blocked")]
    monkeypatch.setattr(benchmark, "run_sources", lambda *a, **k: rows)
    monkeypatch.setattr(benchmark.tool_env, "find_tool", lambda name: None)
    assert main(["doctor", "--benchmark"]) == 0
    assert cfg.read_bytes() == before and "配置未改动" in capsys.readouterr().out
    assert main(["doctor", "--benchmark", "--apply"]) == 0
    assert config.read()["download"]["source"] == "auto"


def test_doctor_apply_requires_benchmark_and_all_fail_exit1(cfg, monkeypatch, capsys):
    with pytest.raises(UsageError):
        from organise_sra.acquire import doctor

        doctor.main(["--apply"])
    rows = [
        row("ena-fastq", "fastq.gz", None, "timeout"),
        row("aws-http", ".sra", None, "blocked"),
        row("ena-sra", ".sra", None, "unavailable"),
    ]
    monkeypatch.setattr(benchmark, "run_sources", lambda *a, **k: rows)
    assert main(["doctor", "--benchmark", "--apply"]) == 1
    assert not cfg.exists() and "不写配置" in capsys.readouterr().out
