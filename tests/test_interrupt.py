"""1.9: 两段式 Ctrl+C. 真实子进程 + 真实 SIGINT (进程组 / 无 Traceback / 无残留 / 退出码 130)."""
import os
import signal
import stat
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from test_backends import RUN, fake, go  # noqa: F401

from organise_sra.acquire import engine
from organise_sra.core import procs

SRC = str(Path(__file__).resolve().parents[1] / "src")


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        return Path(f"/proc/{pid}/stat").read_text().split(") ")[1][0] != "Z"
    except OSError:
        return False


def sigint_later(delay, n=1, gap=0.4):
    def go_():
        time.sleep(delay)
        for _ in range(n):
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(gap)
    t = threading.Thread(target=go_, daemon=True)
    t.start()
    return t


def test_procs_children_get_own_process_group():
    p = procs.spawn(["sleep", "30"])
    try:
        assert os.getpgid(p.pid) == p.pid != os.getpgid(0)
        assert procs.active() == 1
    finally:
        procs.kill_all(signal.SIGKILL)
        procs.wait_proc(p)
    assert procs.active() == 0


def test_spawn_after_stop_is_killed_immediately():
    procs.STOP.set()
    try:
        p = procs.spawn(["sleep", "30"])
        assert p.wait(timeout=5) == -signal.SIGKILL
    finally:
        procs.reset()
        procs.wait_proc(p)


def test_first_sigint_stops_dispatch_and_terminates_children(capfd):
    def work(r):
        rc = procs.run(["sleep", "30"]).returncode
        return {"Run": r, "status": "done" if rc == 0 else "failed", "method": "", "seconds": 1, "size_Gb": "", "files": "",
                "note": f"rc {rc}"}
    sigint_later(0.5)
    t0 = time.time()
    rows, intr = engine.run_pool(["A", "B", "C", "D", "E"], work, 2)
    assert intr and time.time() - t0 < 10
    assert [r["status"] for r in rows] == ["interrupted"] * 5          # 在跑的 2 个因 SIGTERM 失败 -> interrupted; 其余未派发
    assert procs.active() == 0 and not procs.STOP.is_set()             # 守卫退出后还原, 不影响后续 spawn
    err = capfd.readouterr().err
    assert "收到 Ctrl+C" in err and "Traceback" not in err


def test_handlers_restored_after_pool():
    before = signal.getsignal(signal.SIGINT)
    engine.run_pool(["A"], lambda r: {"Run": r, "status": "done"}, 1)
    assert signal.getsignal(signal.SIGINT) is before


SCRIPT = textwrap.dedent("""
    import os, signal, sys, threading, time
    sys.path.insert(0, {src!r})
    from organise_sra.acquire import engine
    from organise_sra.core import procs
    pidfile, statusfile = sys.argv[1], sys.argv[2]
    def work(r):
        rc = procs.run(["sh", "-c", "trap '' TERM; echo $$ >> " + pidfile + "; sleep 60"]).returncode
        return {{"Run": r, "status": "failed", "note": "rc %s" % rc}}
    def flush(rows):
        open(statusfile, "w").write(",".join(r["Run"] + ":" + r["status"] for r in rows))
    def killer():
        time.sleep(1.0); os.kill(os.getpid(), signal.SIGINT)
        time.sleep(1.0); os.kill(os.getpid(), signal.SIGINT)
    threading.Thread(target=killer, daemon=True).start()
    engine.run_pool(["A", "B", "C"], work, 2, flush=flush)
    print("NOT REACHED")
""")


def test_second_sigint_sigkills_flushes_status_and_exits_130(tmp_path):
    pidfile, status = tmp_path / "pids", tmp_path / "status.txt"
    pidfile.write_text("")
    p = subprocess.run([sys.executable, "-I", "-c", SCRIPT.format(src=SRC), str(pidfile), str(status)],
                       capture_output=True, text=True, timeout=60)
    assert p.returncode == 130 and "Traceback" not in p.stderr and "NOT REACHED" not in p.stdout
    assert "再按一次强退" in p.stderr and "强退: 已 SIGKILL" in p.stderr
    pids = [int(x) for x in pidfile.read_text().split()]
    assert pids and not any(alive(x) for x in pids)                        # 忽略 SIGTERM 的子进程也被 SIGKILL
    assert status.read_text() == "A:interrupted,B:interrupted,C:interrupted"


@pytest.fixture
def slow_aria(tmp_path, fake):  # noqa: F811
    exe = tmp_path / "fakebin" / "aria2c"
    exe.write_text("#!/bin/sh\nsleep 60\n")
    exe.chmod(0o755 | stat.S_IEXEC)
    return exe


def test_cli_ctrl_c_exit_130_no_done_marker_no_traceback(project, slow_aria, fake, capsys):  # noqa: F811
    sigint_later(1.5)
    rc = go(project, ["--retries", "0"])
    cap = capsys.readouterr()
    assert rc == 130 and "Traceback" not in cap.out + cap.err and "被中断" in cap.out
    assert not (Path("fastq") / ".done" / f"{RUN}.json").exists()           # 中断的 run 绝不写完成标记
    assert "interrupted" in Path("download_status.tsv").read_text()
    assert RUN in Path("failed_runs.txt").read_text() and procs.active() == 0
