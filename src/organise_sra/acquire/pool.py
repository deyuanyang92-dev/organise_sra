"""守护线程并发池与 .done 记录 (不依赖下载引擎: work 由调用方传入)."""
import contextvars
import datetime
import json
import os
import queue
import threading
import time
from collections import deque
from pathlib import Path

from ..core import debug, procs, progress

LOCK = threading.Lock()          # 进度输出、下载历史、统计


def read_done(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def target_text(info):
    t = f"head_gb={info['target_head_gb']:g}" if info.get("target_head_gb") else f"max_spots={info.get('target_max_spots')}"
    return t + (f" chunks={info['target_chunks']}" if info.get("target_chunks") else "")


def write_done(path, run, method, files, sec, extra=None):
    """先写同目录临时文件再 os.replace: 中途被杀或并发读不会看到半截 JSON."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps({"run": run, "method": method, "seconds": sec, "date": datetime.date.today().isoformat(),
                               "files": {p.name: p.stat().st_size for p in files}, **(extra or {})},
                              ensure_ascii=False))
    os.replace(tmp, path)


def run_pool(todo, work, jobs, rep=None, max_fail=0, state=None, flush=None):
    """守护线程池并发跑 work(run) -> (按 todo 顺序的 rows, 是否被 Ctrl-C 中断).
    - 单条抛异常只记为 failed, 不影响其余.
    - 熔断: 连续 max_fail 个 run 真实下载失败 (failed, 且非 Ctrl-C 所致) 就停止派发 (在跑的跑完), 剩余 run 记
      not_started; state["breaker"] 给出原因. 真实下载成功 (seconds 非空的 done) 清零计数; 已有 .done 跳过的 run
      (seconds 为空) 既不计也不清零. max_fail=0 关闭.
    - Ctrl-C (procs.interrupt_guard): 第一次停止派发并 SIGTERM 子进程组, 第二次 SIGKILL 并强退 (先调 flush(rows)).
    线程是 daemon: 解释器退出时不 join 它们, 不会在退出阶段打 Traceback."""
    state = state if state is not None else {}
    pending = deque(todo)
    lock = threading.Lock()
    halt = threading.Event()                  # 熔断: 只停派发
    resq = queue.Queue()
    got = {}
    cnt = {"consec": 0}

    def safe(r):
        try:
            return work(r)
        except Exception as e:        # noqa: BLE001  某个 run 的意外错误不拖垮整批
            debug.trace_exception(f"download worker failed run={r}")
            return {"Run": r, "status": "failed", "method": "", "seconds": "", "size_Gb": "", "files": "",
                    "note": f"异常 {type(e).__name__}: {e}"[:300]}

    def worker():
        while not (procs.STOP.is_set() or halt.is_set()):
            with lock:
                if not pending:
                    return
                r = pending.popleft()
            row = safe(r)
            with lock:
                got[r] = row
                if row["status"] == "failed" and procs.STOP.is_set():
                    row.update(status="interrupted", note="被 Ctrl-C 中断, 重跑续传")
                elif row["status"] == "failed":
                    cnt["consec"] += 1
                    if max_fail and cnt["consec"] >= max_fail and not halt.is_set():
                        halt.set()
                        state["breaker"] = {"n": cnt["consec"], "last": r, "why": row.get("note", ""),
                                            "kind": progress.classify_failure(None, row.get("note", ""))}
                elif row["status"] == "done" and row.get("seconds") not in ("", None):
                    cnt["consec"] = 0
            resq.put((r, row))

    def snapshot():
        left = "interrupted" if procs.STOP.is_set() else "not_started"
        return [got.get(r) or {"Run": r, "status": left, "method": "", "seconds": "", "size_Gb": "", "files": "",
                               "note": "被 Ctrl-C 中断, 重跑续传" if left == "interrupted" else "熔断后未派发, 重跑续传"}
                for r in todo]

    def on_force():
        if flush:
            flush(snapshot())

    threads = [threading.Thread(target=contextvars.copy_context().run, args=(worker,), daemon=True, name=f"dl-{i}") for i in range(max(1, min(jobs, len(todo))))]
    n = 0
    interrupted = False
    with procs.interrupt_guard(on_force=on_force):
        for t in threads:
            t.start()
        deadline = None
        try:
            while any(t.is_alive() for t in threads) or not resq.empty():
                try:
                    r, row = resq.get(timeout=0.2)
                except queue.Empty:
                    r = None
                if r is not None:
                    n += 1
                    if rep:
                        rep.finish(r, row)
                    else:
                        with LOCK:
                            print(f"[06_download] [{n}/{len(todo)}] {row['Run']} {row['status']}")
                if procs.STOP.is_set():
                    deadline = deadline or time.time() + 15
                    if time.time() > deadline:           # 子进程已收到 SIGTERM 仍不退: 不再等
                        procs.kill_all(procs.signal.SIGKILL)
                        break
        except KeyboardInterrupt:                        # 非主线程/未安装处理器时的兜底
            procs.STOP.set()
            procs.kill_all(procs.signal.SIGTERM)
        interrupted = procs.STOP.is_set()
        rows = snapshot()
    state["interrupted"] = interrupted
    return rows, interrupted
