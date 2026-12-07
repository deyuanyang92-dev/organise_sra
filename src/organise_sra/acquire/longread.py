"""长读长限量选择 (design v2 5.3-5.5): 每个 input_bioproject 独立做 0/1 背包, 选中总量 <= 上限 (MiB).

plan(groups, ...) 为纯函数 (不联网、不写文件); write(project, ...) 写 lists/longread_plan.tsv、
lists/longread_summary.tsv、lists/run_list_longread.txt (没选中任何 run 时不写) 并打印终端摘要.
"""
import math
import sys
from pathlib import Path

from ..catalog import source, typedict
from ..catalog.classify import (
    add_assay_type,
    add_long_type,
    add_rna_type,
    assay_needs_text,
    classify_runs,
    empty_notice,
    load_rules,
    split_empty,
)
from ..catalog.source import ACC_BATCH
from ..core import layout, progress
from ..core.exceptions import DataError, NotConfirmed, UsageError
from ..core.io.tsv import write_list, write_tsv
from ..core.paths import data_dir, emit
from ..curate import exportruns
from ..curate.selection import cap_mib, plan_budget
from ..ncbi.eutils import Eutils
from ..ncbi.options import identity
from ..ncbi.parse import parse_runinfo, parse_sra_packages
from . import plan as plan_mod
from .request import planned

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


def plan(groups, long_read, cap, over_limit="skip", include_unknown=False, run_cap=None, td=None):
    """groups: {input_bioproject: [RunInfo 行 (含 original_files / library_protocol 等)]} ->
    (plan_rows, summary_rows). 每个 run 必有一行和一个 reason (type / size_zero / selected /
    over_limit_smallest / run_over_limit / cap_full); 空项目在 summary 中也有一行 (全 0)."""
    want = set(WANT[long_read])
    if include_unknown and "HiFi" in want:
        want.add("PacBio_unknown")
    return plan_budget({bp: add_long_type(rs, td) for bp, rs in groups.items()}, "long_type_derived", want, cap, over_limit,
                 run_cap)


def plan_typed(groups, want, cap, over_limit="skip", run_cap=None):
    """按 category_derived (classify_runs 已加) 筛选, 每个 input_bioproject 独立限量.
    want: 类型名集合或行判定函数, None = 全部类型. cap: 每项目 MiB, None = 不限量 (此时 size 未知的 run 也选中).
    run_cap: 单个 run 的 MiB 上限, 超过的 run 不进候选 (reason=over_run_cap)."""
    return plan_budget(groups, "category_derived", want if callable(want) or want is None else set(want), cap, over_limit,
                 run_cap)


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


def check_long_read(a):
    """只看参数 (不碰网络和文件): 专有选项必须配 --long-read / --type / --max-gb, --max-gb 须为正数,
    且只接受项目号 / RunInfo 文件. 表模式 (已盘点目录现场筛选) 由 tablemode.validate 分流."""
    if a.long_read and a.type:
        raise UsageError("--long-read 与 --type 不能同用 (--long-read 自己按 HiFi/ONT 选)")
    if a.platform and a.long_read:
        raise UsageError("--platform 与 --long-read 不能同用 (--long-read 自己按平台选)")
    if a.type:
        typedict.resolve_presets(a.type, typedict.load(a.type_dict))
    if a.platform:
        typedict.with_platform([], a.platform, typedict.load(a.type_dict))
    if not a.type and a.type_dict:
        typedict.load(a.type_dict)
    if not planned(a):
        if a.over_limit is not None:
            raise UsageError("--over-limit 只能与 --long-read / --type / --max-gb 合用")
        if a.include_unknown:
            raise UsageError("--include-unknown 只能与 --long-read 合用")
        if a.runinfo_file:
            raise UsageError("--runinfo-file 只能与 --long-read / --type / --max-gb 合用")
        return
    if a.include_unknown and not a.long_read:
        raise UsageError("--include-unknown 只能与 --long-read 合用")
    if a.max_gb is not None and a.max_gb <= 0:
        raise UsageError(f"--max-project-gb 须为正数, 收到 {a.max_gb:g}")
    if a.max_run_gb is not None and a.max_run_gb <= 0:
        raise UsageError(f"--max-run-gb 须为正数, 收到 {a.max_run_gb:g}")
    if a.confirm_gb <= 0:
        raise UsageError(f"--confirm-gb 须为正数, 收到 {a.confirm_gb:g}")
    if not (a.runs or a.run_identifiers or a.bioprojects or a.runinfo_file):
        raise UsageError("--long-read / --type / --max-gb 须给输入: -p 项目号、带项目号的 --runs 或 --runinfo-file")


def long_read_rows(a, eu):
    """-> (RunInfo 行 [带 input_bioproject], 分组键列表, 来源说明). 输入可含 run 号 / 项目 / 样本 (按 Run 去重) 或 RunInfo 文件."""
    if a.runinfo_file:
        path = Path(a.runinfo_file)
        if not path.exists():
            raise DataError(f"找不到 RunInfo 文件 {path} (相对当前目录 {Path.cwd()})")
        rows = parse_runinfo(path.read_text(encoding="utf-8-sig", errors="replace"))
        if not rows or "BioProject" not in rows[0] or "Run" not in rows[0]:
            raise DataError(f"{path} 不是 NCBI SraRunInfo 表 (0 行或缺 Run/BioProject 列)")
        if any(not r.get("BioProject") for r in rows):
            raise DataError(f"{path} 有 run 的 BioProject 为空, 无法按项目限量")
        rows = [{**r, "input_bioproject": r["BioProject"]} for r in rows]
        return rows, sorted({r["input_bioproject"] for r in rows}), str(path)
    ids = source.read_inputs(a)
    if not ids.runs and not ids.projects:
        raise UsageError("须给 run / 项目 / 样本号")
    rows = []
    if ids.projects:
        cb, close = progress.query_progress("查询 RunInfo", len(ids.projects))
        try:
            rows, _, _ = source.expand_projects(eu, ids.projects, a.max_runs, progress=cb)
        finally:
            close()
    keys = list(ids.projects)
    if ids.runs:                                          # run 号: 取 RunInfo, 按所属 BioProject 分组; 已被项目展开的不重复
        have = {r["Run"] for r in rows}
        got = source._runinfo_rows(eu, [x for x in ids.runs if x not in have])
        for r in got:
            if r["Run"] not in have:
                have.add(r["Run"])
                rows.append({**r, "input_bioproject": r.get("BioProject") or r["Run"]})
                if rows[-1]["input_bioproject"] not in keys:
                    keys.append(rows[-1]["input_bioproject"])
        lost = [x for x in ids.runs if x not in have]
        if lost:
            print("[06_download] RunInfo 里查不到 run: " + " ".join(lost[:10]))
    return rows, keys, "输入 " + " ".join(ids.runs + ids.projects)[:80]


def confirm_long_read(a, total_mib):
    """--yes 直接下载 (总量超 --confirm-gb 除外); 否则终端询问 y/N; 非终端抛 NotConfirmed (退出码 3)."""
    big = total_mib / 1024 > a.confirm_gb
    if a.yes and not big:
        return
    tty = sys.stdin is not None and sys.stdin.isatty()
    if not tty:
        if big:
            raise NotConfirmed(f"计划下载 {total_mib / 1024:.1f} GiB, 超过 --confirm-gb {a.confirm_gb:g}: --yes 不能放行; "
                               f"请在终端确认, 或显式调高 --confirm-gb (如 --confirm-gb {int(total_mib / 1024) + 1})")
        raise NotConfirmed(f"计划下载 {total_mib / 1024:.1f} GiB, 需要确认: 非终端运行请加 --yes")
    if input(f"下载 {total_mib / 1024:.1f} GiB? [y/N] ").strip().lower() not in ("y", "yes"):
        raise NotConfirmed("未确认, 未下载")
    a.confirmed_now = True                 # 只有终端里真的答了 y 才记入 download_plan.json


def confirm_reused(a, plan, fq, excl):
    """复用下载计划时的确认: 已确认且剩余体积不超过当时确认的总量 -> 免 [y/N]; 否则按原规则询问."""
    rem = plan_mod.remaining_gb(plan, fq, excl)
    if plan_mod.confirmed_ok(plan, rem):
        return
    if planned(a) or rem > a.confirm_gb:
        confirm_long_read(a, rem * 1024)


def plan_long_read(a, eu):
    """联网取 RunInfo 与注释, 算计划 (不写文件) -> (plan_rows, summary_rows, 来源说明)."""
    td = typedict.load(a.type_dict)
    rows, projects, src = long_read_rows(a, eu)
    a.plan_meta = rows
    rows, zero = split_empty(rows)
    for line in empty_notice(zero, "下载候选"):
        print("[06_download] " + line)
    groups = {p: [] for p in projects}
    run_cap = None if a.max_run_gb is None else cap_mib(a.max_run_gb)
    if not a.long_read:
        resolved = typedict.resolve_presets(a.type, td) if a.type else None
        if a.platform:
            resolved = typedict.with_platform(resolved or [], a.platform, td)
        if resolved:
            print("[06_download] 生效筛选规则 (预设间 OR, 条件间 AND):\n  " + "\n  ".join(typedict.describe(resolved)))
        rows = classify_runs(rows, load_rules(a.rules, a.type_dict))
        need_long = bool(resolved) and typedict.needs_long_type(resolved)
        need_rna = bool(resolved) and typedict.needs_rna_type(resolved)
        need_assay = bool(resolved) and typedict.needs_assay_type(resolved)
        if need_long or need_rna or need_assay:
            want_ann = tuple(w for w, n in (("long", need_long), ("rna", need_rna), ("assay", need_assay)) if n)
            groups.update(gather(eu, rows, td, want_ann))   # 补取注释, 再按当前字典判 long_type / rna_type
            if need_long:
                groups = {p: add_long_type(rs, td) for p, rs in groups.items()}
            if need_rna:
                groups = {p: add_rna_type(rs, td) for p, rs in groups.items()}
            if need_assay:
                groups = {p: add_assay_type(rs, td) for p, rs in groups.items()}
        else:
            for r in rows:
                groups[r["input_bioproject"]].append(r)
        cap = None if a.max_gb is None else cap_mib(a.max_gb)
        want = typedict.matcher(resolved) if resolved else None
        pl, sm = plan_typed(groups, want, cap, a.over_limit or "skip", run_cap)
        return pl, sm, src
    groups.update(gather(eu, rows, td))
    cap = None if a.max_gb is None else cap_mib(a.max_gb)
    pl, sm = plan(groups, a.long_read, cap, a.over_limit or "skip", a.include_unknown, run_cap, td)
    return pl, sm, src


def export_plan(a, d, runs, plain_file=True):
    """--export-runs 导出; 没给但 --dry-run 时落一份纯 run 清单 lists/run_list_plan.txt 并打印路径."""
    if getattr(a, "export_runs", None):
        exportruns.emit(a, runs)
    elif a.dry_run and plain_file:
        path = layout.out(d, "run_list_plan.txt")
        write_list(path, list(dict.fromkeys(runs)))
        print(f"[06_download] --dry-run: 纯 run 清单 ({len(set(runs))} 个) -> {path}")


def plan_stem(a):
    return "longread" if a.long_read else "typed"


def run_long_read(a, eutils):
    """-> (选中的 run 列表, 项目目录, 来源说明); 提前结束 (dry-run / 无可选) 时 run 列表为 None, 第二项为退出码."""
    eu = eutils or Eutils(*identity(a))
    pl, sm, src = plan_long_read(a, eu)
    d = data_dir(a)
    sel = write(d, pl, sm, plan_stem(a))["selected"]
    export_plan(a, d, sel, plain_file=False)                 # 计划模式 dry-run 已写 lists/run_list_<stem>.txt (纯清单)
    where = layout.at(d, f"{plan_stem(a)}_plan.tsv")
    if a.dry_run:
        print(f"[06_download] --dry-run: 计划 -> {where}; 选 {len(sel)} run, 未下载")
        return None, 0, src
    if not sel:
        print(f"[06_download] 没有选中任何 run (计划见 {where}); 未下载")
        return None, 0, src
    confirm_long_read(a, sum(s["selected_MiB"] for s in sm))
    return sel, d, src


def save_plan(a, d, fq, inputs, dec, runs, projects, src_desc, sizes, proj_rows, excl, probed):
    """把本次展开的 run 列表 / 大小 / ENA URL 写进 state/download_plan.json (原子写). 失败只警告, 不影响下载."""
    prev = dec.plan if dec.reused else None
    expanded = (prev or {}).get("runinfo_expanded") or (plan_mod.expanded_name(inputs) if projects and proj_rows else None)
    plan = plan_mod.build(inputs, runs, projects or (prev or {}).get("projects", []), src_desc, sizes, a.ena_cache,
                          a.ena_sra_cache, expanded, prev=prev, confirmed_now=a.confirmed_now,
                          probed=bool(probed) or prev is None or dec.kind == "refresh_urls")
    try:
        if dec.kind == "refresh_urls":                     # URL 重查后体积可能变大: 超过已确认总量须重新确认
            confirm_reused(a, plan, fq, excl)
            if a.confirmed_now:
                plan.update(confirmed=True, confirmed_total_gb=plan["total_gb"])
        path = plan_mod.save(d, plan)
        if path.name != plan_mod.NAME:
            print(f"[06_download] 独立下载计划: {path}")
        return path
    except OSError as e:
        print(f"[06_download] 警告: 无法写入 download_plan.json ({e})", file=sys.stderr)
