"""慢速熔断: speed.parse、传输层参数、urllib 滑动窗口 (限速 http.server)、slow_speed 分类、SourceState 降级、
run_http 换源、config 键 (全部离线)."""

import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from organise_sra.acquire import sourcestate
from organise_sra.acquire.backends import native
from organise_sra.acquire.backends.base import Outcome
from organise_sra.acquire.sourcestate import SourceState
from organise_sra.acquire.transports.base import hit_slow
from organise_sra.acquire.transports.external import engine_cmd
from organise_sra.acquire.transports.urllib import URLGET
from organise_sra.core import config, debug, progress, speed
from organise_sra.core.exceptions import UsageError


class Slow(BaseHTTPRequestHandler):
    """/slow: 每 0.1 s 送 50 B (约 500 B/s), 共 2 s; /fast: 一次送完 1 MiB."""

    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        n = 1 << 20 if self.path == "/fast" else 1000
        self.send_response(200)
        self.send_header("Content-Length", str(n))
        self.end_headers()
        try:
            if self.path == "/fast":
                self.wfile.write(b"x" * n)
                return
            for _ in range(20):
                self.wfile.write(b"y" * 50)
                self.wfile.flush()
                time.sleep(0.1)
        except OSError:
            pass


@pytest.fixture
def server(monkeypatch):
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    s = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_address[1]}"
    s.shutdown()


def urlget(url, dest, low, win):
    return subprocess.run(
        [sys.executable, "-c", URLGET, url, str(dest), "0", str(low), str(win)],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_speed_parse():
    assert speed.parse("200K") == 200 * 1024 and speed.parse("1M") == 1 << 20 and speed.parse("1500") == 1500
    assert speed.parse("") is None and speed.parse(None) is None
    assert speed.parse("0", "--min-speed") is None
    assert speed.parse("off", "--min-speed") is None
    assert speed.parse("10K", "--min-speed") == 10240
    for bad in ("fast", "-1", "0K"):
        with pytest.raises(UsageError):
            speed.parse(bad, "--min-speed")


def test_urllib_fuse_trips_on_slow_server(server, tmp_path):
    r = urlget(server + "/slow", tmp_path / "f", low=100_000, win=1)  # ~500 B/s << 100 KB/s, 窗口 1 s
    assert r.returncode != 0 and "Too slow" in r.stderr
    assert progress.classify_failure(r.returncode, r.stderr) == "slow_speed"


def test_urllib_fuse_off_or_fast_ok(server, tmp_path):
    assert urlget(server + "/slow", tmp_path / "a", low=0, win=1).returncode == 0  # 不设阈值: 慢也下完
    assert (tmp_path / "a").stat().st_size == 1000
    assert urlget(server + "/fast", tmp_path / "b", low=100_000, win=1).returncode == 0
    assert (tmp_path / "b").stat().st_size == 1 << 20


def test_engine_cmd_slow_args(tmp_path):
    d = tmp_path / "f"
    aria = engine_cmd("aria2", "http://h/u", d, 4, min_speed=400_000, min_time=30)
    assert "--lowest-speed-limit=100000" in aria  # 按连接数均分
    curl = engine_cmd("curl", "http://h/u", d, 4, min_speed=400_000, min_time=20)
    assert curl[curl.index("--speed-limit") + 1] == "400000" and curl[curl.index("--speed-time") + 1] == "20"
    ul = engine_cmd("urllib", "http://h/u", d, 4, min_speed=400_000, min_time=20)
    assert ul[-3:] == ["400000", "20", "auto"]
    for name in ("wget", "axel"):  # 无原生支持: 不传任何慢速参数
        assert engine_cmd(name, "http://h/u", d, 4, min_speed=400_000) == engine_cmd(name, "http://h/u", d, 4)
    for name in ("aria2", "curl"):
        assert not any("speed" in x for x in engine_cmd(name, "http://h/u", d, 4))  # 未设置时不带


def test_classify_slow_speed_before_network():
    assert progress.classify_failure(28, "curl: (28) Operation too slow. Less than 1 bytes/sec") == "slow_speed"
    assert progress.classify_failure(1, "Too slow: 10 B/s < 100 B/s over 5s") == "slow_speed"
    assert progress.classify_failure(28, "curl: (28) Connection timed out") == "network"  # 真超时仍是 network
    assert hit_slow("curl", 28) and hit_slow("aria2", 5) and not hit_slow("curl", 6) and not hit_slow("wget", 5)


def test_sourcestate_demotes_after_two_runs_in_memory():
    msgs = []
    st = SourceState(emit=msgs.append)
    chain = ["ena-fastq", "aws-http", "ena-sra", "sra-tools"]
    st.record("ena-fastq", "SRR1", True)
    st.record("ena-fastq", "SRR1", True)  # 同一 Run 重试只算一次
    assert st.order(chain) == chain and not msgs
    st.record("ena-fastq", "SRR2", True)
    assert st.order(chain) == ["aws-http", "ena-sra", "sra-tools", "ena-fastq"]
    assert len(msgs) == 1 and "ena-fastq" in msgs[0] and "不改 config.json" in msgs[0]
    st.record("ena-fastq", "SRR3", True)
    assert len(msgs) == 1  # 只提示一次


def test_sourcestate_success_resets_streak():
    st = SourceState(emit=lambda m: None)
    st.record("aws-http", "SRR1", True)
    st.record("aws-http", "SRR2", False)
    st.record("aws-http", "SRR3", True)
    assert st.order(["aws-http", "x"]) == ["aws-http", "x"]


def test_is_slow_or_timeout():
    assert sourcestate.is_slow_or_timeout("slow_speed: curl ...") and sourcestate.is_slow_or_timeout(
        "Connection timed out"
    )
    assert sourcestate.is_slow_or_timeout("下载超时")
    assert not sourcestate.is_slow_or_timeout("md5 不符") and not sourcestate.is_slow_or_timeout("")


def test_run_http_switches_source_on_slow_and_demotes(monkeypatch, capsys):
    calls = []
    debug.enable()

    def fake_ena(name, run, a, tools, fq, log, gz, fetch, runner, dry, extra):
        calls.append(("ena-fastq", run))
        return Outcome(False, "slow_speed: curl 低于 204800 B/s 持续 30s: x.fastq.gz")

    def fake_sra(src, *args, **kw):
        calls.append((src, args[1]))
        return Outcome(True, "")

    monkeypatch.setattr(native, "run_ena", fake_ena)
    monkeypatch.setattr(native, "run_sra_http", fake_sra)
    monkeypatch.setattr(native, "plain_fastq", lambda a: False)
    msgs = []
    a = SimpleNamespace(source="auto", sources=["ena-fastq", "aws-http"], source_state=SourceState(emit=msgs.append))
    for run in ("SRR1", "SRR2", "SRR3"):
        out = native.run_http("curl", run, a, {}, None, None, None, fetch=lambda u: "", runner=None)
        assert out.ok
    # SRR1/SRR2 先试 ena-fastq (慢) 立刻换 aws-http; 降级后 SRR3 直接走 aws-http
    assert calls == [
        ("ena-fastq", "SRR1"),
        ("aws-http", "SRR1"),
        ("ena-fastq", "SRR2"),
        ("aws-http", "SRR2"),
        ("aws-http", "SRR3"),
    ]
    assert len(msgs) == 1
    err = capsys.readouterr().err
    assert "source fallback SRR1: ena-fastq: slow_speed" in err
    assert "download route run=SRR3 transport=curl sources=['aws-http', 'ena-fastq']" in err


def test_config_min_speed_keys(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ORGANISE_SRA_CONFIG", str(tmp_path / "c.json"))
    config.save({"download": {"min_speed": "200K", "min_speed_time": 20}})
    assert config.read()["download"]["min_speed"] == "200K"
    for bad in ({"min_speed": "fast"}, {"min_speed_time": 0}):
        with pytest.raises(UsageError):
            config.save({"download": bad})


def test_default_fuse_and_external_file_watchdog(tmp_path):
    from organise_sra.cli.commands.download import add_arguments
    from organise_sra.core import procs
    from organise_sra.core.args import parse_strict

    args = parse_strict(["SRR1"], add_arguments, "download")
    assert (args.min_speed, args.min_speed_time) == ("10K", 60)
    with (tmp_path / "child.log").open("w+") as log:
        result = procs.run([sys.executable, "-c", "import time; time.sleep(10)"],
                           stdout=log, transfer_watch=(lambda: 0, 0.1, 10_240))
        log.seek(0)
        assert result.returncode == 124 and "slow_speed" in log.read()
