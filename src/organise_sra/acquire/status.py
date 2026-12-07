"""下载收尾: 状态表 / 失败清单 / 合并 / 终端摘要 / 退出码.

只负责把 run_pool 的结果落盘并汇报; 不下载、不选 run.
"""
import sys
from pathlib import Path

from ..core import network, runlog
from ..core.io.tsv import write_list, write_tsv
from ..core.paths import emit, summary
from . import merge
from .pool import read_done

STATUS_COLS = ["Run", "status", "method", "seconds", "size_Gb", "files", "note", "partial_mode", "partial_target",
               "source_failures"]                # source_failures: 失败 run 在回退链上每个源的失败原因 "源: 原因 | 源: 原因"
BAD_STATUS = ("failed", "missing", "incomplete", "skipped", "interrupted", "not_started")
EXIT_BREAKER = 4                 # --max-consecutive-failures 熔断


def write_status(d, rows, runs, excl):
    """download_status.tsv: rows + 被 --exclude 排除的 run (Ctrl-C 强退前也调用)."""
    write_tsv(d / "download_status.tsv", STATUS_COLS, rows + [{"Run": r, "status": "excluded"} for r in runs if r in excl])


def run_merge(a, d, fq, runs, key, meta, bad):
    """下载后合并 -> 摘要行. dry-run 只打印分组、run 与目标路径."""
    mdir = Path(a.merged_dir) if a.merged_dir else d / "merged"
    parts = {r for r in runs if read_done(fq / ".done" / f"{r}.json").get("partial")}
    plans = merge.plan(runs, key, fq, bad, parts, dry=a.dry_run)
    msgs = [w for p in plans for w in p["warn"]]
    if a.merge == "project":
        msgs += merge.project_notes(plans, meta)
    msgs += [f"{p['gid']}: 含部分下载的 run ({' '.join(r for r in p['runs'] if r in parts)}), 合并结果不是完整数据"
             for p in plans if p["has_partial"]]
    for m in msgs:
        print(f"[06_download] 合并提醒: {m}", file=sys.stderr)
    if a.dry_run:
        print(f"[06_download] --dry-run: 合并计划 ({a.merge}, {len(plans)} 组) -> {mdir}")
        for p in plans:
            print("  " + merge.describe(p, mdir))
        return []
    new = merge.merge_all(plans, mdir, a.force)
    skipped = [r for r in new if r["status"] == "skipped_incomplete"]
    lines = [f"合并 ({a.merge}): {merge.summary_line(new)} -> {mdir / merge.MANIFEST}"]
    lines += [f"skipped_incomplete {r['group_id']}: {r['note']}" for r in skipped[:5]]
    return lines



def finalize(a, d, fq, rows, runs, excl, src_desc, merge_key, merge_meta, interrupted, breaker):
    """落盘状态表与失败清单, 合并, 打印摘要 -> 退出码 (0 / 1 / 130 中断 / 4 熔断)."""
    rows += [{"Run": r, "status": "excluded", "note": f"在 {a.exclude} 中"} for r in runs if r in excl]

    write_tsv(d / "download_status.tsv", STATUS_COLS, rows)
    bad_runs = [r["Run"] for r in rows if r["status"] in BAD_STATUS]
    write_list(d / "failed_runs.txt", bad_runs)      # 可直接 organise-sra download failed_runs.txt 重跑
    merge_lines = []
    if merge_key is not None and not (a.check_only or interrupted):
        merge_lines = run_merge(a, d, fq, runs, merge_key, merge_meta, set(bad_runs))
    n = {s: sum(r["status"] == s for r in rows) for s in ("done", "failed", "missing", "incomplete", "skipped",
                                                          "dry_run", "excluded", "interrupted", "not_started")}
    lines = [f"{src_desc}: {len(runs)} run -> {fq}",
             ", ".join(f"{k} {v}" for k, v in n.items() if v),
             f"状态 -> {d / 'download_status.tsv'}"]
    if a.dry_run:
        lines += [r["note"] for r in rows if r["status"] == "dry_run"][:2]
    lines += merge_lines
    reasons = {}
    for r in rows:
        for part in filter(None, (r.get("source_failures") or "").split(" | ")):
            reasons[part.split(":", 1)[0]] = reasons.get(part.split(":", 1)[0], 0) + 1
    if reasons:
        lines.append("失败源统计: " + ", ".join(f"{s} {c}" for s, c in sorted(reasons.items())) + " (逐 run 原因见 download_status.tsv 的 source_failures 列)")
    if bad_runs:
        lines.append(f"未完成 {len(bad_runs)} 个 -> {d / 'failed_runs.txt'}; 重跑: organise-sra download {d / 'failed_runs.txt'}")
    summary("06_download", lines)
    if not (a.dry_run or a.check_only):
        label = "interrupted" if interrupted else "stopped" if breaker else "finished"
        target = getattr(a, "taxon", None) or getattr(a, "name", None) or d.resolve().name or str(d.resolve())
        emit([f"==================== {target} download {label} (done {n['done']}/{len(runs) - n['excluded']}) ===================="])
    failed = next((r for r in rows if r["status"] in ("failed", "skipped", "missing", "incomplete")), None)
    if failed is not None or breaker:
        detail = breaker["why"] if breaker else failed.get("note", "") or failed["status"]
        hint = network.failure_debug_hint(detail, getattr(a, "backend_name", ""))
        print(hint, file=sys.stderr)
        if runlog.active():
            runlog.info(hint)
    resume = f"organise-sra download {d / 'failed_runs.txt'}" if bad_runs else "重跑同一命令"
    if interrupted:
        print(f"[06_download] 被中断: 已停止派发新任务并终止活跃下载, .aria2 / .sra 残留保留; 续传: 重跑同一命令"
              f" (未完成 {len(bad_runs)} 个, 清单 {d / 'failed_runs.txt'})")
        return 130
    if breaker:
        print(f"[06_download] 熔断: 连续 {breaker['n']} 个 run 下载失败 (--max-consecutive-failures {a.max_consecutive_failures}),"
              f" 已停止派发, 未开始 {n['not_started']} 个. 最近失败 {breaker['last']} [{breaker['kind']}]: {breaker['why'][:160]}")
        print(f"[06_download] 先排查原因 (网络 / 磁盘 / 代理 / 日志 {fq / 'logs'}), 再续传: {resume} (已完成的会跳过)")
        return EXIT_BREAKER
    return 1 if n["failed"] or n["skipped"] else 0

