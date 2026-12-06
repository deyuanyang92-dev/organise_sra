"""下载运行时: 单个 run 的下载 (kingfisher / 原生后端 / 部分下载) 与守护线程并发池.

download.py 保留门面 (download.download_one / _download_one / download_backend / run_pool ...), 测试对门面的
monkeypatch 仍然生效: 这里凡是可被替换的调用都经 _facade() 解析, 不直接用本模块全局名.
"""
import copy
import datetime
import gzip
import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ..core import procs, progress
from . import backends, downloaders, partial
from .kingfisher import child_env

LOCK = threading.Lock()          # 进度输出、下载历史、统计


def _facade():
    from . import download
    return download


def run_files(d, run, formats):
    """d 中属于该 run 的输出文件 (SRR1 不会匹配 SRR10...)."""
    sfx = tuple("." + f for f in formats)
    return sorted(p for p in d.glob(f"{run}[._]*") if p.is_file() and p.name.endswith(sfx)
                  and re.match(rf"^{run}(_[12]|_f1|_r2)?\.", p.name))


def gz_ok(p):
    """gzip 完整性: 优先 pigz/gzip -t, 否则 Python 流式解压."""
    for tool in ("pigz", "gzip"):
        if shutil.which(tool):
            return subprocess.run([tool, "-t", str(p)], capture_output=True).returncode == 0
    try:
        with gzip.open(p, "rb") as f:
            while f.read(1 << 24):
                pass
        return True
    except (OSError, EOFError):
        return False


def check_files(files):
    """-> (完整?, 原因). 规则: 非空; .gz 能完整解压; 有 _1 必须有 _2 (反之亦然)."""
    if not files:
        return False, "无文件"
    names = {p.name for p in files}
    for p in files:
        m = re.search(r"_([12])\.(fast[aq](\.gz)?)$", p.name)
        if m and p.name.replace(f"_{m.group(1)}.", f"_{3 - int(m.group(1))}.") not in names:
            return False, f"{p.name} 缺配对文件"
        if p.stat().st_size == 0:
            return False, f"{p.name} 为空"
        if p.name.endswith(".gz") and not gz_ok(p):
            return False, f"{p.name} gzip 不完整"
    return True, ""



def build_cmd(kf, run, a, fq, force):
    return backends.kingfisher_cmd(kf, run, a, fq, force, a.backend_args_list)


def _rep(a):
    return getattr(a, "reporter", None)


def _start(a, run, src, dl):
    r = _rep(a)
    if r:
        r.start(run, src, dl)


def gb(files):
    return round(sum(p.stat().st_size for p in files) / 1e9, 3)


def download_one(run, a, kf, env, fq, history):
    """下载一个 run; auto 模式下原生下载失败后, 依次回退到 a.fallbacks 里的 kingfisher / iseq / sra-tools."""
    row = _facade()._download_one(run, a, kf, env, fq, history)
    if row["status"] != "failed" or a.dry_run or a.check_only or a.partial or procs.STOP.is_set():
        return row
    notes = [f"{a.backend_name}: {row['note']}"]
    sf = [row["source_failures"]] if row.get("source_failures") else []     # 各后端的逐源失败原因
    for fb in getattr(a, "fallbacks", []):
        b = copy.copy(a)                               # a 在线程池里共享, 每次回退用副本
        b.backend_name = fb
        history(run, "fallback_backend", fb, 0, f"{a.backend_name} 失败; 改用 {fb}")
        row = _facade()._download_one(run, b, kf, child_env(kf) if fb == "kingfisher" and kf else env, fq, history)
        if row["status"] != "failed" or procs.STOP.is_set():
            row["note"] = "; ".join([*notes, f"回退 {fb} 成功", row["note"]]).strip("; ")
            return row
        notes.append(f"{fb}: {row['note']}")
        if row.get("source_failures"):
            sf.append(row["source_failures"])
    if len(notes) > 1:
        row["note"] = " | ".join(notes)[:600]
        if sf:
            row["source_failures"] = " | ".join(sf)[:1500]
    return row


def _download_one(run, a, kf, env, fq, history):
    done = fq / ".done" / f"{run}.json"
    log = fq / "logs" / f"{run}.log"
    row = {"Run": run, "status": "", "method": "", "seconds": "", "size_Gb": "", "files": "", "note": "",
           "partial_mode": "", "partial_target": "", "source_failures": ""}
    spec = a.partial
    if done.exists() and not a.force:
        files = run_files(fq, run, a.formats)
        info = read_done(done)
        act, why = partial.decide(info, spec)
        if act == "redo" and not a.check_only:                  # partial <-> 完整 切换: 不得沿用旧文件
            for p in files:
                p.unlink()
            done.unlink()
            history(run, "partial_redo", "", 0, why)
            files = []
        elif files:
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note=why or "已有完成标记" + (f" (部分下载 {info.get('partial_mode')})" if info.get("partial") else ""))
            if info.get("partial"):
                row.update(partial_mode=info.get("partial_mode", ""), partial_target=_target_text(info))
            return row
    files = run_files(fq, run, a.formats)
    if spec and not a.check_only:
        if files and not a.force and not done.exists():
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note="已有文件 (无完成标记), 不覆盖; 要部分下载覆盖请加 --force")
            return row
        return partial.download_partial(run, a, fq, history, row, done, write_done, run_files, gb)
    force = a.force
    if a.backend_name != "kingfisher":
        return _facade().download_backend(run, a, fq, history, row, files, done)
    if files and not a.force:
        ok, why = check_files(files) if not a.no_verify else (True, "")
        if ok:
            write_done(done, run, "existing", files, 0)
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note="已有文件, 完整性检查通过")
            return row
        if a.check_only:
            row.update(status="incomplete", files=";".join(p.name for p in files), note=why)
            return row
        force = True
        history(run, "remove_incomplete", "", 0, f"{why}; kingfisher --force 删除重下: "
                + ";".join(p.name for p in files))
    if a.check_only:
        row.update(status="missing")
        return row
    free = shutil.disk_usage(fq).free / 1e9
    if free < a.min_free_gb:
        row.update(status="skipped", note=f"磁盘剩余 {free:.0f} GB < --min-free-gb {a.min_free_gb}")
        return row
    cmd = build_cmd(kf, run, a, fq, force)
    if a.dry_run:
        row.update(status="dry_run", note=" ".join(cmd))
        return row
    text, sec, why = "", 0, ""
    _start(a, run, ",".join(a.methods[:3]) if a.methods else "auto", "kingfisher")
    for attempt in range(1, a.retries + 2):
        t0 = time.time()
        start = log.stat().st_size if log.exists() else 0      # 本次尝试之前的日志长度
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"\n# {datetime.datetime.now():%F %T} attempt {attempt}: {' '.join(cmd)}\n")
            fh.flush()
            with backends.run_tmp(fq, run) as tmp:         # 每个 run 独占 TMPDIR, 并发互不踩
                rc = procs.run(cmd, stdout=fh, stderr=subprocess.STDOUT, env={**(env or os.environ), "TMPDIR": str(tmp)}
                               ).returncode
        sec = round(time.time() - t0)
        text = log.read_bytes()[start:].decode("utf-8", errors="replace")   # 只看本次尝试写入的部分
        used = re.findall(r"Method (\S+) worked", text)
        method = used[-1] if used else ""
        files = run_files(fq, run, a.formats)
        tail = progress.summarize_error(text)
        ok, why = check_files(files) if rc == 0 else (False, f"kingfisher 退出码 {rc}" + (f": {tail}" if tail else ""))
        if ok:
            write_done(done, run, method, files, sec)
            row.update(status="done", method=method, seconds=sec, size_Gb=gb(files), verify="gzip ok",
                       files=";".join(p.name for p in files), note=f"第 {attempt} 次成功" if attempt > 1 else "")
            history(run, "done", method, sec, row["files"])
            return row
        history(run, "failed", method, sec, why)
        if procs.STOP.is_set():
            break
        cmd = build_cmd(kf, run, a, fq, True)          # 重试时清掉残留文件
    row.update(status="failed", seconds=sec, note=why[:300] + f" (见 logs/{run}.log)")
    return row


def download_backend(run, a, fq, history, row, files, done):
    """aria2 / axel / curl / wget (+ 数据源回退链) / sra-tools: 残留续传 (HTTPS 源在 backends.prepare_file 里按 md5 决定保留还是删除)."""
    tools = a.tools
    if files and not a.force and not a.no_verify and not a.check_only:
        ok, why = check_files(files)
        if ok:
            write_done(done, run, "existing", files, 0)
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note="已有文件, 完整性检查通过")
            return row
    elif files and not a.force and a.no_verify:
        write_done(done, run, "existing", files, 0)
        row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files), note="已有文件 (--no-verify)")
        return row
    if a.check_only:
        if files:
            row.update(status="incomplete", files=";".join(p.name for p in files), note=check_files(files)[1])
        else:
            row.update(status="missing")
        return row
    if a.force:                                     # --force: 清掉本 run 的文件与残留再下
        for p in [*files, *(q for s in downloaders.SIDECARS for q in fq.glob(f"{run}*{s}"))]:
            p.unlink()
    free = shutil.disk_usage(fq).free / 1e9
    if free < a.min_free_gb:
        row.update(status="skipped", note=f"磁盘剩余 {free:.0f} GB < --min-free-gb {a.min_free_gb}")
        return row
    log = fq / "logs" / f"{run}.log"
    name, out, sec = a.backend_name, None, 0
    extra = a.backend_args_list
    whys = []                                       # 各次尝试的失败原因 (去重), 终端失败行与 note 都用
    src_fail = []                                   # 各源的失败原因 [(源, 原因)] (跨重试去重)
    _start(a, run, a.source, name)
    for attempt in range(1, a.retries + 2):
        t0 = time.time()
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"\n# {datetime.datetime.now():%F %T} attempt {attempt}: backend {name}\n")
            fh.flush()
            if name == "sra-tools":
                out = backends.run_sratools(run, a, tools, fq, fh, dry=a.dry_run, extra=extra)
            elif name == "iseq":
                out = backends.run_iseq(run, a, tools, fq, fh, dry=a.dry_run, extra=extra)
            else:
                out = backends.run_http(name, run, a, tools, fq, fh, gz_ok, dry=a.dry_run, extra=extra)
                for k, (_src, why) in enumerate(out.hops):
                    nxt = out.hops[k + 1][0] if k + 1 < len(out.hops) else (out.method or "下一个源")
                    history(run, "fallback", name, 0, f"{why}; 改用 {nxt}")
                    if _rep(a):
                        _rep(a).fallback(run, _src, why, nxt, failed=_src in out.failed)
                    else:
                        with LOCK:
                            word = "失败" if _src in out.failed else "无资源"
                            print(f"[06_download] {run}: {_src} {word} -> 回退 {nxt} ({why})")
        sec = round(time.time() - t0)
        if a.dry_run:
            row.update(status="dry_run", note=out.why)
            return row
        if out.missing:
            row.update(status="failed", note=f"{name}: {out.why}"[:300])
            return row
        files = run_files(fq, run, a.formats)
        ok, why = (True, "") if out.ok else (False, out.why)
        if ok and not out.verified:
            ok, why = check_files(files)
        elif ok and not files:
            ok, why = False, "无输出文件"
        if ok:
            write_done(done, run, out.method, files, sec)
            note = (f"第 {attempt} 次成功" if attempt > 1 else "") + (f"; 回退: {'; '.join(w for _, w in out.hops)}" if out.hops else "")
            row.update(status="done", method=out.method, seconds=sec, size_Gb=gb(files),
                       files=";".join(p.name for p in files), note=note.strip("; "),
                       verify=("md5 ok" if out.verified else "未校验" if a.no_md5 or a.no_verify else "gzip ok"))
            history(run, "done", out.method, sec, row["files"])
            return row
        history(run, "failed", out.method, sec, why)
        if why not in whys:
            whys.append(why)
        for item in getattr(out, "attempts", []):
            if item not in src_fail:
                src_fail.append(item)
        if procs.STOP.is_set():
            break
    row.update(status="failed", seconds=sec, note=f"{'; '.join(whys) or why} (见 logs/{run}.log)"[:300],
               source_failures=" | ".join(f"{s}: {w}" for s, w in src_fail)[:1500])
    return row


def read_done(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def _target_text(info):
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
    pending = list(todo)
    lock = threading.Lock()
    halt = threading.Event()                  # 熔断: 只停派发
    resq = queue.Queue()
    got = {}
    cnt = {"consec": 0}

    def safe(r):
        try:
            return work(r)
        except Exception as e:        # noqa: BLE001  某个 run 的意外错误不拖垮整批
            return {"Run": r, "status": "failed", "method": "", "seconds": "", "size_Gb": "", "files": "",
                    "note": f"异常 {type(e).__name__}: {e}"[:300]}

    def worker():
        while not (procs.STOP.is_set() or halt.is_set()):
            with lock:
                if not pending:
                    return
                r = pending.pop(0)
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

    threads = [threading.Thread(target=worker, daemon=True, name=f"dl-{i}") for i in range(max(1, min(jobs, len(todo))))]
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

