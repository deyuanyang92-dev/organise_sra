"""长读长限量选择 (design v2 5.3-5.5): 每个 input_bioproject 独立做 0/1 背包, 选中总量 <= 上限 (MiB).

plan(groups, ...) 为纯函数 (不联网、不写文件); write(project, ...) 写 lists/longread_plan.tsv、
lists/longread_summary.tsv、lists/run_list_longread.txt (没选中任何 run 时不写) 并打印终端摘要.
"""
import math
from pathlib import Path

from .. import typedict
from ..classify import add_long_type, assay_needs_text
from ..io.tsv import num, write_list, write_tsv
from ..ncbi.parse import parse_sra_packages
from ..paths import emit
from ..source import ACC_BATCH

WANT = {"both": ("HiFi", "ONT"), "hifi": ("HiFi",), "ont": ("ONT",)}
PLAN_COLS = ["input_bioproject", "Run", "long_type_derived", "size_MB", "selected", "reason"]
TYPED_PLAN_COLS = ["input_bioproject", "Run", "category_derived", "size_MB", "selected", "reason"]
SUMMARY_COLS = ["input_bioproject", "candidates", "candidate_MiB", "selected", "selected_MiB", "cap_MiB"]


ANNOTATE_COLS = ("original_files", "library_protocol", "experiment_title", "design_description")


def gather(eu, rows, td=None, want=("long",)):
    """RunInfo 行 (含 input_bioproject) -> {input_bioproject: [行]}; 长读长平台的行补取 SRA XML 里的
    original_files / library_protocol 等 (long_type 要用), 其余平台的行不需要, 不取."""
    td = td or typedict.load()
    long_plats = set(td["platforms"]["long"])
    sc = td["single_cell"]
    rna = {x.upper() for x in sc["strategies"] + td["spatial_rna"]["strategies"]}
    cols = list(ANNOTATE_COLS)
    if "rna" in want:    # 单细胞 / 空间转录组判别要标题 / 摘要 / 样本属性
        cols += [c for c in sc["text_fields"] + sc["attribute_columns"] + td["spatial_rna"]["text_fields"] if c not in cols]
    if "assay" in want:   # methylation / RAD-seq 判别要标题 / 摘要
        cols += [c for c in td["methylation"]["text_fields"] + td["rad_seq"]["text_fields"] if c not in cols]
    todo = [r["Run"] for r in rows
            if ("long" in want and str(r.get("Platform") or "").upper() in long_plats)
            or ("rna" in want and str(r.get("LibraryStrategy") or "").upper() in rna)
            or ("assay" in want and assay_needs_text(r, td))]
    xml = {}
    for page in eu.map_parallel(lambda b: eu.efetch_ids("sra", b),
                                [todo[i:i + ACC_BATCH] for i in range(0, len(todo), ACC_BATCH)]):
        for x in parse_sra_packages(page):
            xml.setdefault(x["Run"], x)
    groups = {}
    for r in rows:
        x = xml.get(r["Run"], {})
        groups.setdefault(r["input_bioproject"], []).append({**r, **{c: x.get(c, "") for c in cols}})
    return groups


def cap_mib(max_gb):
    """--max-gb (GiB, 可为小数) -> MiB: int(max_gb * 1024)."""
    return int(max_gb * 1024)


def knapsack(items, cap):
    """0/1 背包: items = [(run, MiB)], 最大化总 MiB 且 <= cap -> 选中 run 的有序列表.
    平手: 先比 run 数 (少者优先), 再比排序后 run 号元组 (字典序小者优先)."""
    best = {0: ()}
    for run, size in sorted(items, key=lambda x: (-x[1], x[0])):
        for tot, sel in sorted(best.items(), reverse=True):
            n = tot + size
            if n > cap:
                continue
            cand = tuple(sorted(sel + (run,)))
            old = best.get(n)
            if old is None or (len(cand), cand) < (len(old), old):
                best[n] = cand
    return list(best[max(best)])


def plan(groups, long_read, cap, over_limit="skip", include_unknown=False, run_cap=None, td=None):
    """groups: {input_bioproject: [RunInfo 行 (含 original_files / library_protocol 等)]} ->
    (plan_rows, summary_rows). 每个 run 必有一行和一个 reason (type / size_zero / selected /
    over_limit_smallest / run_over_limit / cap_full); 空项目在 summary 中也有一行 (全 0)."""
    want = set(WANT[long_read])
    if include_unknown and "HiFi" in want:
        want.add("PacBio_unknown")
    return _plan({bp: add_long_type(rs, td) for bp, rs in groups.items()}, "long_type_derived", want, cap, over_limit,
                 run_cap)


def plan_typed(groups, want, cap, over_limit="skip", run_cap=None):
    """按 category_derived (classify_runs 已加) 筛选, 每个 input_bioproject 独立限量.
    want: 类型名集合或行判定函数, None = 全部类型. cap: 每项目 MiB, None = 不限量 (此时 size 未知的 run 也选中).
    run_cap: 单个 run 的 MiB 上限, 超过的 run 不进候选 (reason=over_run_cap)."""
    return _plan(groups, "category_derived", want if callable(want) or want is None else set(want), cap, over_limit,
                 run_cap)


def _plan(groups, col, want, cap, over_limit, run_cap=None):
    plan_rows, summary_rows = [], []
    for bp in sorted(groups):
        cands, lines = [], []
        for r in groups[bp]:
            t, size = r[col], int(num(r.get("size_MB")))
            row = {"input_bioproject": bp, "Run": r["Run"], col: t, "size_MB": size}
            if want is not None and not (want(r) if callable(want) else t in want):
                lines.append({**row, "selected": "no", "reason": "type"})
            elif size <= 0 and (cap is not None or run_cap is not None):
                lines.append({**row, "selected": "no", "reason": "size_zero"})
            elif run_cap is not None and size > run_cap:
                lines.append({**row, "selected": "no", "reason": "over_run_cap"})
            else:
                cands.append(row)
        if cap is None:
            sel = [r["Run"] for r in cands]
        else:
            sel = knapsack([(r["Run"], r["size_MB"]) for r in cands], cap)
        if not sel and cands and over_limit == "smallest":
            sel = [min(cands, key=lambda r: (r["size_MB"], r["Run"]))["Run"]]
        chosen = set(sel)
        total = sum(r["size_MB"] for r in cands if r["Run"] in chosen)
        for r in cands:
            if r["Run"] in chosen:
                why = "selected" if cap is None or total <= cap else "over_limit_smallest"
            elif cap is not None and r["size_MB"] > cap:
                why = "run_over_limit"
            else:
                why = "cap_full"
            lines.append({**r, "selected": "yes" if r["Run"] in chosen else "no", "reason": why})
        plan_rows += sorted(lines, key=lambda r: r["Run"])
        summary_rows.append({"input_bioproject": bp, "candidates": len(cands),
                             "candidate_MiB": sum(r["size_MB"] for r in cands), "selected": len(chosen),
                             "selected_MiB": total, "cap_MiB": cap})
    return plan_rows, summary_rows


def _gib(mib):
    return f"{mib / 1024:.1f}"


def write(project, plan_rows, summary_rows, stem="longread"):
    """写 lists/ 下三个文件并打印终端摘要 -> {"selected": [...], "size_zero_projects": [...], "lines": [...]}.
    size_zero_projects: 候选 run 的 size_MB 全为 0 的项目 (升序); 它们在摘要里单列一行, 不算 over_cap."""
    lists = Path(project) / "lists"
    lists.mkdir(parents=True, exist_ok=True)
    write_tsv(lists / f"{stem}_plan.tsv", PLAN_COLS if stem == "longread" else TYPED_PLAN_COLS, plan_rows)
    write_tsv(lists / f"{stem}_summary.tsv", SUMMARY_COLS, summary_rows)
    selected = sorted(r["Run"] for r in plan_rows if r["selected"] == "yes")
    write_list(lists / f"run_list_{stem}.txt", selected)
    reasons = {}
    for r in plan_rows:
        reasons.setdefault(r["input_bioproject"], []).append(r)
    zero = sorted(bp for bp, rs in reasons.items()
                  if any(r["reason"] == "size_zero" for r in rs)
                  and not any(r["reason"] in ("selected", "cap_full", "run_over_limit", "over_limit_smallest",
                                              "over_run_cap")
                              for r in rs))
    lines = []
    for s in summary_rows:
        bp, cap = s["input_bioproject"], s["cap_MiB"]
        lines.append(f"{bp}  候选 {s['candidates']} run {_gib(s['candidate_MiB'])} GiB → "
                     f"选 {s['selected']} run {_gib(s['selected_MiB'])} GiB "
                     f"(上限 {'无' if cap is None else f'{cap / 1024:g} GiB'})")
        if s["selected"] == 0 and s["candidates"] > 0:
            small = min(r["size_MB"] for r in reasons[bp] if r["reason"] == "run_over_limit")
            lines.append(f"警告: 0 个 run 可选：最小 run {_gib(small)} GiB > 上限；"
                         f"可用 --over-limit smallest 或 --max-gb {math.ceil(small / 1024)}")
    if zero:
        lines.append("size_zero_projects: " + ",".join(zero))
    emit(lines)
    return {"selected": selected, "size_zero_projects": zero, "lines": lines}
