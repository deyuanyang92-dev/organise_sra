"""下载 / 查询阶段的终端进度与报错输出 (离线)."""
import io

from organise_sra.acquire import engine
from organise_sra.acquire.reporter import STREAK, Reporter, split_method
from organise_sra.core import progress


class Out(io.StringIO):
    def __init__(self, tty):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


ARIA_404 = (
    "[#a1b2c3 1.0MiB/10GiB(0%) CN:1 DL:2.0MiB]\n"
    "02/12 10:00:01 [ERROR] CUID#7 - Download aborted. URI=https://x/y.fastq.gz\n"
    "Exception: [AbstractCommand.cc:351] errorCode=3 URI=https://x/y.fastq.gz -> "
    "[HttpSkipResponseCommand.cc:239] errorCode=3 Resource not found\n"
    "\nDownload Results:\ngid   |stat|avg speed  |path/URI\n======+====+===========+====\n"
    "a1b2c3|ERR |      0B/s|/data/y.fastq.gz\n\nStatus Legend:\n(ERR):error occurred.\n")
CURL_22 = ("  % Total    % Received % Xferd  Average Speed   Time\n"
           "  0     0    0     0    0     0      0      0 --:--:-- --:--:-- --:--:--     0\n"
           "curl: (22) The requested URL returned error: 404\n")
KF = ("12:00:01 INFO: Attempting download method ena-ascp\n"
      "12:00:09 ERROR: Command ['ascp'] failed with exit status 1\n"
      "12:00:10 INFO: Method ena-ascp failed\n\n")
PYERR = ("Traceback (most recent call last):\n  File \"x.py\", line 3, in <module>\n    f()\n"
         "urllib.error.HTTPError: HTTP Error 404: Not Found\n")


def test_summarize_aria2():
    assert progress.summarize_error(ARIA_404) == "aria2 errorCode=3 Resource not found"


def test_summarize_curl():
    assert progress.summarize_error(CURL_22) == "curl: (22) The requested URL returned error: 404"


def test_summarize_kingfisher_strips_timestamp_level():
    assert progress.summarize_error(KF) == "Command ['ascp'] failed with exit status 1"


def test_summarize_python_exception():
    assert progress.summarize_error(PYERR) == "urllib.error.HTTPError: HTTP Error 404: Not Found"


def test_summarize_truncates_and_ignores_pure_noise():
    long = "ERROR: " + "x" * 400
    assert len(progress.summarize_error(long, 120)) <= 120
    assert progress.summarize_error("\n\n[#a1b2c3 1MiB/2MiB(50%) CN:1 DL:1MiB]\n\n") == ""


def test_parse_progress_aria2_curl_wget():
    p = progress.parse_progress("junk\r[#a1 5.0GiB/10GiB(50%) CN:4 DL:18MiB ETA:5m]")
    assert p["pct"] == 50 and p["speed"] == 18 * 1024 ** 2 and p["total"] == 10 * 1024 ** 3
    c = progress.parse_progress("  5  1000M    5 50.0M    0     0  18.4M      0 --:--:--  0:00:03 --:--:-- 18.4M")
    assert c["pct"] == 5 and abs(c["speed"] - 18.4 * 1024 ** 2) < 1 and c["total"] == 1000 * 1024 ** 2
    w = progress.parse_progress("   50K .......... .......... 12% 18.4M 5s")
    assert w["pct"] == 12 and abs(w["speed"] - 18.4 * 1024 ** 2) < 1
    assert progress.parse_progress("nothing here") is None


def test_formatters():
    assert progress.fmt_size(10.7 * 1024 ** 3) == "10.7 GiB"
    assert progress.fmt_size(None) == "?"
    assert progress.fmt_speed(18.4 * 1024 ** 2) == "18.4 MB/s"
    assert progress.fmt_time(592) == "09:52" and progress.fmt_time(3700) == "1:01:40"


def test_step_progress_tty_overwrites_in_place():
    o = Out(True)
    sp = progress.StepProgress("查询 RunInfo", 3, out=o, quiet=False)
    for i, a in enumerate(["PRJ1", "PRJ2", "PRJ3"], 1):
        sp.tick(i, a)
    sp.close()
    t = o.getvalue()
    assert "\r" in t and "[3/3] 查询 RunInfo: PRJ3..." in t and t.endswith("\n")


def test_step_progress_non_tty_stride_and_no_control_chars():
    o = Out(False)
    sp = progress.StepProgress("查询 RunInfo", 40, out=o, quiet=False)
    for i in range(1, 41):
        sp.tick(i, f"PRJ{i}")
    sp.close()
    t = o.getvalue()
    assert "\r" not in t and "\x1b" not in t
    lines = t.splitlines()
    assert lines[0] == "[1/40] 查询 RunInfo: PRJ1...  已用 00:00" and lines[-1].startswith("[40/40]")
    assert len(lines) == 11                      # 第 1 条 + 每 4 条 (4,8,...,40)


def test_step_progress_quiet():
    o = Out(False)
    progress.StepProgress("x", 3, out=o, quiet=True).tick(1, "a")
    assert o.getvalue() == ""


def test_split_method():
    assert split_method("ena-aria2") == ("ena-fastq", "aria2")
    assert split_method("aws-http-aria2") == ("aws-http", "aria2")
    assert split_method("partial:ena-stream") == ("ena-stream", "python")
    assert split_method("ena-ascp") == ("ena-ascp", "kingfisher")


def mk(tmp_path, tty, jobs=1, runs=("ERR1", "ERR2"), **kw):
    (tmp_path / "logs").mkdir(exist_ok=True)
    o = Out(tty)
    return Reporter(runs, jobs, tmp_path, sizes={"ERR1": 10.7 * 1024 ** 3}, backend="aria2", source="auto",
                    out=o, tty=tty, quiet=False, **kw), o


def test_start_and_done_lines_show_source_downloader_size_speed(tmp_path):
    r, o = mk(tmp_path, False)
    r.start("ERR1")
    r.tool("ERR1", "ena-fastq", "aria2c", "aria2c (-x 4)", "DIRECT")
    r.finish("ERR1", {"Run": "ERR1", "status": "done", "method": "ena-aria2", "seconds": 592, "size_Gb": 11.489,
                      "verify": "md5 ok"})
    a, tool, b = o.getvalue().splitlines()
    assert a == "[1/2] ERR1 | File size: 10.7 GiB | Source: auto | 开始"
    assert "Source: ena-fastq | Tool: aria2c (-x 4) | Proxy: DIRECT" in tool
    assert "download successful | 10.7 GiB | ena-fastq / aria2c (-x 4) | 18.5 MB/s | 09:52 | md5 ok" in b
    assert "\r" not in o.getvalue()


def test_partial_done_line_has_target_and_gzip_ok(tmp_path):
    r, o = mk(tmp_path, False)
    r.finish("ERR1", {"Run": "ERR1", "status": "done", "method": "partial:ena-stream", "seconds": 4, "size_Gb": 0.01,
                      "partial_target": "0.05 Gb", "verify": "gzip ok", "note": "部分下载 83000 spots / 0.050 Gb"})
    t = o.getvalue()
    assert "ena-stream / python" in t and "目标 0.05 Gb" in t and "gzip ok" in t and "83000 spots" in t


def test_fallback_line(tmp_path):
    r, o = mk(tmp_path, False)
    r.start("ERR1")
    r.fallback("ERR1", "ena-fastq", "ENA 没有 ERR1 的 fastq 文件", "aws-http")
    assert "ena-fastq 无资源 -> 回退 aws-http" in o.getvalue()


def test_fallback_line_failed_uses_failure_wording(tmp_path):
    r, o = mk(tmp_path, False)
    r.start("ERR1")
    r.fallback("ERR1", "ena-fastq", "md5 不符", "aws-http", failed=True)
    t = o.getvalue()
    assert "ena-fastq 失败 -> 回退 aws-http (md5 不符)" in t and "无资源" not in t


def test_failed_line_has_reason_and_log_path(tmp_path):
    r, o = mk(tmp_path, False)
    r.finish("ERR1", {"Run": "ERR1", "status": "failed",
                      "note": "ena-fastq/aria2 (aria2 退出码 3: a.gz (Resource not found)) (见 logs/ERR1.log)"})
    t = o.getvalue()
    assert t.startswith("[1/2] ERR1 failed | ena-fastq/aria2 (aria2 退出码 3") and "| log: " in t
    assert "logs/ERR1.log" in t and "(见" not in t and "[Debug]" in t and "归类: notfound" in t


def test_quiet_failure_and_streak_lines_go_to_stderr(tmp_path, capsys):
    runs = [f"ERR{i}" for i in range(1, 7)]
    r, o = mk(tmp_path, False, runs=runs)
    r.quiet = True
    r.start("ERR1")
    for x in runs[:STREAK]:
        r.finish(x, {"Run": x, "status": "failed", "note": "aria2 退出码 3: a.gz (Resource not found)"})
    cap = capsys.readouterr()
    assert o.getvalue() == "" and cap.out == ""
    assert "ERR1 failed |" in cap.err and "!! 连续 5 个 run 失败" in cap.err


def test_streak_warning_after_five_failures_then_reset(tmp_path):
    runs = [f"ERR{i}" for i in range(1, 8)]
    r, o = mk(tmp_path, False, runs=runs)
    for x in runs[:STREAK]:
        r.finish(x, {"Run": x, "status": "failed", "note": f"aria2 退出码 3: {x}.gz (Resource not found)"})
    t = o.getvalue()
    assert t.count("!! 连续 5 个 run 失败") == 1
    assert "Resource not found" in t and "归类: notfound" in t
    r.finish("ERR6", {"Run": "ERR6", "status": "done", "method": "ena-aria2", "seconds": 1, "size_Gb": 1})
    r.finish("ERR7", {"Run": "ERR7", "status": "failed", "note": "x"})
    assert o.getvalue().count("!! 连续") == 1    # 中间成功过, 计数清零


def test_non_consecutive_failures_do_not_warn(tmp_path):
    runs = [f"ERR{i}" for i in range(1, 9)]
    r, o = mk(tmp_path, False, runs=runs)
    for i, x in enumerate(runs):
        ok = i % 2
        r.finish(x, {"Run": x, "status": "done" if ok else "failed", "note": "boom", "method": "ena-aria2",
                     "seconds": 1, "size_Gb": 1})
    assert "!! 连续" not in o.getvalue()


def test_tty_single_job_live_line_uses_cr_and_log_progress(tmp_path, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    r, o = mk(tmp_path, True)
    r.start("ERR1")
    log = tmp_path / "logs" / "ERR1.log"
    log.write_text("[#a1 5.0GiB/10GiB(50%) CN:4 DL:18MiB ETA:5m]\n")
    r.tick()
    t = o.getvalue()
    assert "\r\x1b[J" in t
    assert "50%[=" in t and "> " in t and "5.0 GiB/10.0 GiB" in t and "18.0 MB/s" in t
    r.finish("ERR1", {"Run": "ERR1", "status": "done", "method": "ena-aria2", "seconds": 5, "size_Gb": 1})
    assert "\x1b[32m" in o.getvalue()


def test_non_tty_single_job_has_no_live_output(tmp_path):
    r, o = mk(tmp_path, False)
    r.start("ERR1")
    before = o.getvalue()
    r.tick()
    assert o.getvalue() == before


def test_multi_job_status_line_non_tty_and_tty(tmp_path):
    clock = [1000.0]
    r, o = mk(tmp_path, False, jobs=4, now=lambda: clock[0])
    r.start("ERR1")
    r.start("ERR2")
    clock[0] += 31
    r.tick()
    assert "下载 done 0/2  活跃 2  合计" in o.getvalue() and "\r" not in o.getvalue()
    r2, o2 = mk(tmp_path, True, jobs=4)
    r2.start("ERR1")
    r2.tick()
    assert "下载 done 0/2  活跃 1" in o2.getvalue() and "  ERR1    0%[" in o2.getvalue()


def test_run_pool_uses_reporter_and_isolates_exceptions(tmp_path):
    r, o = mk(tmp_path, False)

    def work(run):
        if run == "ERR2":
            raise ValueError("boom")
        return {"Run": run, "status": "done", "method": "ena-aria2", "seconds": 1, "size_Gb": 1}
    rows, interrupted = engine.run_pool(["ERR1", "ERR2"], work, 1, r)
    assert not interrupted and [x["status"] for x in rows] == ["done", "failed"]
    t = o.getvalue()
    assert "[1/2] ERR1 |" in t and "[2/2] ERR2 failed | 异常 ValueError: boom" in t


def test_step_progress_shows_elapsed(tmp_path):
    clock = [100.0]
    o = Out(False)
    sp = progress.StepProgress("查询 RunInfo", 2, out=o, quiet=False, now=lambda: clock[0])
    sp.tick(1, "PRJ1")
    clock[0] += 42
    sp.tick(2, "PRJ2")
    assert "已用 00:00" in o.getvalue().splitlines()[0] and "已用 00:42" in o.getvalue().splitlines()[1]


def _log(tmp_path, run, done, total, speed_mib):
    (tmp_path / "logs" / f"{run}.log").write_text(
        f"[#a1 {done}MiB/{total}MiB({100 * done // total}%) CN:4 DL:{speed_mib}MiB]\n")


def test_panel_three_concurrent_runs_with_md5_failure(tmp_path, monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    clock = [1000.0]
    runs = ["ERR1", "ERR2", "ERR3"]
    (tmp_path / "logs").mkdir()
    o = Out(True)
    r = Reporter(runs, 3, tmp_path, sizes={"ERR1": 100 * 1024 ** 2, "ERR2": 200 * 1024 ** 2, "ERR3": 400 * 1024 ** 2},
                 backend="aria2", source="auto", out=o, tty=True, quiet=False, now=lambda: clock[0])
    for x in runs:
        r.start(x)
    _log(tmp_path, "ERR1", 50, 100, 10)
    _log(tmp_path, "ERR2", 100, 200, 20)
    _log(tmp_path, "ERR3", 40, 400, 4)
    clock[0] += 5
    o.truncate(0)
    o.seek(0)
    r.tick()
    t = o.getvalue()
    assert "下载 done 0/3  活跃 3  合计 34.0 MB/s  已用 00:05  ETA " in t
    assert "ERR1   50%[=" in t and "50.0 MiB/100.0 MiB  10.0 MB/s  in 00:05  ETA 00:05" in t
    assert "ERR3   10%[=" in t and "40.0 MiB/400.0 MiB  4.0 MB/s  in 00:05  ETA 01:30" in t
    assert t.count("\n") == 3                                  # 首行 + 3 个 run 共 4 行, 最后一行不换行
    o.truncate(0)
    o.seek(0)
    r.finish("ERR2", {"Run": "ERR2", "status": "failed",
                      "note": "ena-fastq/aria2 (md5 不符: 期望 abc 实得 def) (见 logs/ERR2.log)"})
    t = o.getvalue()
    assert "\x1b[3A\x1b[J" in t                               # 先擦掉上一次的 4 行面板
    fail_at = t.index("[2/3] ERR2 failed | ena-fastq/aria2 (md5 不符")
    assert t.index("下载 done 0/3  活跃 2  失败 1") > fail_at     # 异常行在前, 面板在后重画
    assert "| log: " in t and "\x1b[31m" in t and "ERR2   50%[" not in t


def test_eta_is_dashes_when_size_or_speed_unknown(tmp_path):
    clock = [0.0]
    (tmp_path / "logs").mkdir()
    r = Reporter(["A1", "A2"], 2, tmp_path, sizes={"A1": 1024 ** 2}, out=Out(True), tty=True, quiet=False,
                 now=lambda: clock[0])
    r.start("A1")
    r.start("A2")
    assert r.eta(None, 5.0) == "--" and r.eta(100, None) == "--" and r.eta(100, 0) == "--"
    r.tick()
    assert r.overall_eta() == "--"                 # A2 大小未知, 不编造
    assert "--%[" in r.live_text().splitlines()[2] and "ETA --" in r.live_text().splitlines()[2]


def test_no_color_keeps_progress_bar_and_plain_result(tmp_path, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "")
    r, o = mk(tmp_path, True)
    r.start("ERR1")
    r.finish("ERR1", {"status": "done", "size_Gb": 1, "seconds": 3})
    assert "0%[" in o.getvalue() and "\x1b[32m" not in o.getvalue()


def test_paired_files_use_run_total_for_progress(tmp_path):
    r, _ = mk(tmp_path, True)
    r.start("ERR1")
    mib = 1024 ** 2
    r.transfer_file("ERR1", 60 * mib, 100 * mib)
    _log(tmp_path, "ERR1", 20, 40, 4)
    r.sample()
    assert "80%[" in r.live_text() and "80.0 MiB/100.0 MiB" in r.live_text()


def test_fallback_and_stalled_log_do_not_keep_stale_speed(tmp_path):
    clock = [1000.0]
    (tmp_path / "logs").mkdir()
    log = tmp_path / "logs" / "A1.log"
    log.write_text("[#a1 1.0MiB/10MiB(10%) CN:1 DL:5.0MiB]\n")
    r = Reporter(["A1"], 2, tmp_path, sizes={"A1": 10 * 1024 ** 2}, out=Out(False), tty=False, quiet=False,
                 now=lambda: clock[0])
    r.active["A1"] = {"t0": clock[0], "source": "ena", "dl": "aria2", "pos": 0, "speed": None, "bytes": 0,
                      "pct": None, "total": None, "hist": __import__("collections").deque([(clock[0], 0)])}
    r.sample()
    assert r.active["A1"]["speed"] == 5 * 1024 ** 2
    # 1) 日志不再增长且无字节增量: 旧的 DL:5MiB 不能留着
    clock[0] += 10
    r.sample()
    assert r.active["A1"]["speed"] == 0
    assert r.eta(5 * 1024 ** 2, r.active["A1"]["speed"]) == "--"
    assert "合计 0" in r.status_text() or "0B/s" in r.status_text() or "0.0" in r.status_text()
    assert r.overall_eta() == "--"
    # 2) 回退到 kingfisher: 速率归零 (None), 旧日志里的速度不再被读到, ETA 为 --
    r.active["A1"]["speed"] = 5 * 1024 ** 2
    r.fallback("A1", "ena", "无资源", "kingfisher")
    st = r.active["A1"]
    assert st["speed"] is None and st["source"] == "kingfisher"
    clock[0] += 1
    r.sample()
    assert not st["speed"]
    assert r.eta(5 * 1024 ** 2, st["speed"]) == "--"
    assert r.overall_eta() == "--"


def test_rate_uses_sliding_window_when_log_has_no_speed(tmp_path):
    clock = [0.0]
    (tmp_path / "logs").mkdir()
    r = Reporter(["A1"], 2, tmp_path, sizes={"A1": 10 * 1024 ** 2}, out=Out(False), tty=False, quiet=False,
                 now=lambda: clock[0])
    r.start("A1")
    f = tmp_path / "A1_1.fastq.gz"
    for i in range(1, 9):                          # 每秒写 1 MiB (前 4 秒 0.5 MiB, 之后 1 MiB)
        clock[0] += 1
        f.write_bytes(b"x" * (i * 1024 ** 2))
        r.sample()
    assert abs(r.active["A1"]["speed"] - 1024 ** 2) < 1024
    assert len(r.active["A1"]["hist"]) <= 8


def test_no_live_and_dumb_term_have_no_ansi(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    o = Out(True)
    r = Reporter(["A1", "A2"], 2, tmp_path, out=o, tty=True, quiet=False, live=False)
    assert r.tty is False
    r.start("A1")
    r.tick()
    r.finish("A1", {"Run": "A1", "status": "failed", "note": "boom"})
    assert "\x1b" not in o.getvalue() and "\r" not in o.getvalue()
    monkeypatch.setenv("TERM", "dumb")
    assert Reporter(["A1"], 1, tmp_path, out=Out(True), quiet=False).tty is False
    monkeypatch.setenv("TERM", "xterm")
    assert Reporter(["A1"], 1, tmp_path, out=Out(True), quiet=False).tty is True


def test_non_tty_summary_every_30s_only_on_change(tmp_path):
    clock = [1000.0]
    (tmp_path / "logs").mkdir()
    o = Out(False)
    r = Reporter(["A1", "A2"], 2, tmp_path, out=o, tty=False, quiet=False, now=lambda: clock[0])
    r.start("A1")
    base = o.getvalue()
    clock[0] += 29
    r.tick()
    assert o.getvalue() == base                      # 不足 30 秒不打印
    clock[0] += 2
    r.tick()
    assert o.getvalue().count("下载 done 0/2") == 1


def test_download_has_no_live_flag():
    from organise_sra.cli.parser import build_parser
    ns = build_parser().parse_args(["download", "--no-live", "--runs", "x"])
    assert ns.no_live is True
