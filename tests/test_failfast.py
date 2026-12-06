"""1.8: 连续失败熔断 (--max-consecutive-failures) 与失败分类. 离线."""
import threading
from pathlib import Path

from test_backends import RUN, fake, fq  # noqa: F401
from test_progress import mk

from organise_sra.acquire import engine
from organise_sra.cli.commands import download
from organise_sra.core import progress


def row(r, status, sec=1):
    return {"Run": r, "status": status, "method": "m", "seconds": sec, "size_Gb": "", "files": "", "note": f"{r} 错误 timed out"}


def test_classify_failure_kinds():
    c = progress.classify_failure
    assert c(-15, "") == "interrupted" and c(130, "") == "interrupted"
    assert c(1, "write: No space left on device") == "disk"
    assert c(1, "SRR1_1.fastq.gz md5 不符, 已删除") == "checksum"
    assert c(22, "curl: (22) The requested URL returned error: 404 Not Found") == "notfound"
    assert c(1, "ENA 没有 SRR1 的 fastq") == "notfound"
    assert c(1, "curl: (28) Operation timed out") == "network"
    assert c(1, "Could not resolve host: ftp.sra.ebi.ac.uk") == "network"
    assert c(1, "something odd") == "other" and c(None, "") == "other"


def test_breaker_stops_dispatch_at_threshold():
    st = {}
    rows, intr = engine.run_pool([f"R{i}" for i in range(8)], lambda r: row(r, "failed"), 1, max_fail=3, state=st)
    assert [x["status"] for x in rows] == ["failed"] * 3 + ["not_started"] * 5 and not intr
    assert st["breaker"]["n"] == 3 and st["breaker"]["last"] == "R2" and st["breaker"]["kind"] == "network"


def test_success_resets_counter():
    seq = {"R0": "failed", "R1": "failed", "R2": "done", "R3": "failed", "R4": "failed", "R5": "done"}
    st = {}
    rows, _ = engine.run_pool(list(seq), lambda r: row(r, seq[r]), 1, max_fail=3, state=st)
    assert "breaker" not in st and [x["status"] for x in rows] == list(seq.values())


def test_done_skip_neither_counts_nor_resets():
    seq = [("R0", "failed", 1), ("R1", "failed", 1), ("R2", "done", ""), ("R3", "failed", 1), ("R4", "done", 1)]
    st = {}
    rows, _ = engine.run_pool([s[0] for s in seq], lambda r: row(*next(s for s in seq if s[0] == r)), 1, max_fail=3, state=st)
    assert st["breaker"]["last"] == "R3" and rows[-1]["status"] == "not_started"      # .done 跳过没把计数清零


def test_zero_disables_breaker():
    st = {}
    rows, _ = engine.run_pool([f"R{i}" for i in range(12)], lambda r: row(r, "failed"), 2, max_fail=0, state=st)
    assert "breaker" not in st and {x["status"] for x in rows} == {"failed"}


def test_breaker_counting_is_locked_under_concurrency():
    started, lock = [], threading.Lock()

    def work(r):
        with lock:
            started.append(r)
        return row(r, "failed")
    st = {}
    rows, _ = engine.run_pool([f"R{i}" for i in range(200)], work, 8, max_fail=5, state=st)
    assert st["breaker"]["n"] == 5
    assert 5 <= len(started) <= 5 + 8 - 1                      # 熔断后最多再放过其余 jobs-1 个已在跑的
    assert sum(x["status"] == "not_started" for x in rows) == 200 - len(started)


def test_exception_in_work_counts_as_failure():
    def work(r):
        raise RuntimeError("x")
    st = {}
    engine.run_pool(["A", "B", "C"], work, 1, max_fail=2, state=st)
    assert st["breaker"]["n"] == 2


def test_cli_breaker_exit_code_message_and_resume_list(project, fake, capsys, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine, "download_one", lambda r, *a, **k: {**row(r, "failed"), "seconds": 1})
    rc = download.main(["--name", "x", "-r", "SRR1", "SRR2", "SRR3", "SRR4", "SRR5", "--min-free-gb", "0", "-j", "1",
                        "--max-consecutive-failures", "2"])
    out = capsys.readouterr().out
    assert rc == 4 and "熔断: 连续 2 个" in out and "未开始 3 个" in out and "[network]" in out and "failed_runs.txt" in out
    bad = Path("failed_runs.txt").read_text().split()
    assert bad == ["SRR1", "SRR2", "SRR3", "SRR4", "SRR5"]          # 失败 + 未开始都进续传清单
    assert "not_started" in Path("download_status.tsv").read_text()


def test_negative_threshold_is_usage_error(project, fake, capsys):  # noqa: F811
    import pytest

    from organise_sra.core.exceptions import UsageError
    with pytest.raises(UsageError):
        download.main(["--name", "x", "-r", RUN, "--min-free-gb", "0", "--max-consecutive-failures", "-1"])


def test_reporter_restores_cursor_on_tty(tmp_path):
    r, o = mk(tmp_path, True)
    with r:
        pass
    assert o.getvalue().endswith("\x1b[?25h")
