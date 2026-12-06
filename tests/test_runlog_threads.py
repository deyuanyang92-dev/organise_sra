"""run.log 的 ContextVar 实例经 map_parallel 带进线程池."""
import re
import threading

from organise_sra.core import runlog
from organise_sra.ncbi.eutils import Eutils


def make(workers=4):
    return Eutils(email="e@x", api_key="K", transport=lambda *a, **k: b"", sleep=lambda s: None, workers=workers)


def test_map_parallel_propagates_runlog(tmp_path):
    runlog.start(tmp_path, ["x"], "0")
    try:
        def work(i):
            runlog.current().write(f"item {i}")
            return i
        assert make().map_parallel(work, range(8)) == list(range(8))
    finally:
        runlog.finish(0)
    log = (tmp_path / "run.log").read_text(encoding="utf-8")
    assert len(re.findall(r"^item \d$", log, re.M)) == 8


def test_map_parallel_no_shared_context(tmp_path):
    """每个任务一份 copy_context: 并发任务不会触发 'cannot enter context ... already entered'."""
    runlog.start(tmp_path, ["x"], "0")
    try:
        barrier = threading.Barrier(4, timeout=10)

        def work(i):
            if i < 4:
                barrier.wait()                       # 4 个任务确实同时在跑
            return runlog.current() is not runlog.NULL
        assert all(make(4).map_parallel(work, range(8)))
    finally:
        runlog.finish(0)
