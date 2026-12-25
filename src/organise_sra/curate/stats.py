"""stats: 一条命令看某类群 SRA 的数据类型分布 (科/目/... × 数据类型的 样本数、run 数、数据量、下载量).

  organise-sra stats Polynoidae                       # 类群名: 现取 RunInfo, 粗口径 (不落盘; --keep 才保存 RunInfo)
  organise-sra stats Annelida_sra                     # 项目目录 / table.tsv: 精口径 (用 inventory 的细分类)
  organise-sra stats runinfo.csv --rank family        # RunInfo 文件 (tsv/csv): 粗口径, 按科汇总 (阶元来自 taxdump/缓存/NCBI)
  organise-sra stats Annelida_sra --mode coarse       # 同一张表按粗口径统计, 对照精口径
  organise-sra stats --taxid 6340 --type WGS --out s.xlsx

口径: coarse 只用 RunInfo 自带列 (LibraryStrategy / LibrarySource / Platform / bases), 短读长 RNA-Seq 记 RNA-Seq_unsplit
(仅 LibrarySource 为单细胞来源时记 scRNA), 长读长基因组记 long_read_WGS; fine 读 table.tsv 的细分类 (dist_type).
bases=0 的 run 不统计. download_GB = size_MB * 1048576 / 1e9 (与 classify.py 的 MiB 换算一致).
--out: .tsv / .csv 只含数据; .xlsx 另有 Notes 表写口径说明. 口径说明始终打印在终端表下方.
"""
import argparse
import csv
import json
import math
import shutil
import sys
import tempfile
from pathlib import Path

from ..catalog import runinfo, runinfo_meta, source
from ..catalog.classify import (
    COARSE_ORDER,
    DIST_ORDER,
    LONG_GENOMIC,
    RNA_UNSPLIT,
    classify_runs,
    dist_type,
    load_rules,
    split_empty,
)
from ..core.args import parse_strict
from ..core.exceptions import DataError, UsageError
from ..core.io.sheets import write_delimited, write_report
from ..core.io.tsv import num, read_tsv
from ..core.paths import add_name, add_ncbi, name_of
from ..ncbi.eutils import Eutils
from ..ncbi.options import identity
from ..ncbi.parse import norm_taxid
from ..taxonomy.lineage import Resolver
from ..taxonomy.options import add_taxonomy_arguments
from .definitions import COLS as DEF_COLS
from .definitions import definition_rows
from .fieldfilter import apply_fields, field_note, parse_fields
from .selection import expand_types, norm_type

USAGE = "organise-sra stats (类群名 | 项目目录 | table.tsv | RunInfo 文件 | --taxon/--taxid/--runinfo-file) [选项]"
RANKS = ["none", "phylum", "class", "order", "family", "genus", "species"]
MODES = ["auto", "coarse", "fine", "raw"]
NO_RANK = "(unassigned)"
FILE_SUFFIXES = (".tsv", ".csv", ".txt", ".xlsx")
# 粗口径下强依赖 annotate 注释才能拆开的类型 (规范化名)
NEEDS_ANNOTATE = {"scrna", "sc_rna", "bulk_rna", "spatial_rna", "methylation", "rad_seq"}


def add_arguments(p):
    p.add_argument("source", nargs="?", metavar="SOURCE",
                   help="类群名 | 项目目录 | table.tsv | RunInfo 的 tsv/csv; 含路径分隔符或 tsv/csv/txt/xlsx 后缀但文件不存在时报错, "
                        "不当类群名; 类群名拿不准用 --taxon / --taxid")
    add_name(p)
    source.add_taxon_arguments(p)
    source.add_file_argument(p)
    p.add_argument("--mode", choices=MODES, default="auto",
                   help="auto: 输入是带 category_derived 的 table.tsv 用 fine, 否则 coarse; coarse 只用 RunInfo 列; fine 用 table 细分类; raw 直接按 NCBI 原始 LibraryStrategy [auto]")
    p.add_argument("--rank", choices=RANKS, default="none", help="按该阶元分组并加 n_taxids 列 [none]")
    p.add_argument("--type", help="只统计这些数据类型 (逗号分隔, 同 select --type, 含别名)")
    p.add_argument("--field", action="append", metavar="COL:PATTERN",
                   help="按列过滤 (可重复, 之间取 AND; 不区分大小写的正则; 别名 title/accession/instrument); 列不存在则报错")
    p.add_argument("--out", metavar="FILE", help="结果文件 (.tsv / .csv / .xlsx); 不给则只打印")
    p.add_argument("--keep", nargs="?", const="", metavar="FILE",
                   help="类群检索时保存现取的 RunInfo [默认不落盘; 只写 --keep 则存 ./<name>_runinfo.tsv]")
    p.add_argument("--max-experiments", type=int, default=200000, help="experiment 数超过此值时停止 [200000]")
    add_taxonomy_arguments(p)
    add_ncbi(p)


def main(argv, eutils=None):
    return run(parse_strict(argv, add_arguments, "stats"), eutils=eutils)


# ---- 输入 ----
def _looks_like_path(s):
    return "/" in s or "\\" in s or s.lower().endswith(FILE_SUFFIXES) or s.startswith(("~", "."))


def resolve_source(a):
    """-> ("file", Path) 或 ("taxon", 类群名); 类群名位置参数在第二项返回 (不改 a). 不碰网络."""
    pos = getattr(a, "source", None)
    explicit = [o for o, k in (("--taxon", "taxon"), ("--taxid", "taxid"), ("--runinfo-file", "runinfo_file"))
                if getattr(a, k, None)]
    if pos and explicit:
        raise UsageError(f"位置参数 {pos} 与 {explicit[0]} 不能同时给")
    source.check(a, need=False)
    if pos:
        p = Path(pos).expanduser()
        if p.is_dir():
            if not (p / "table.tsv").is_file():
                raise DataError(f"{pos} 里没有 table.tsv; 先运行 organise-sra inventory {pos}")
            return "file", p / "table.tsv"
        if p.is_file():
            if p.suffix.lower() not in (".tsv", ".csv"):
                raise UsageError(f"stats 只读 table.tsv 或 RunInfo 的 tsv/csv, 不接受 {pos}; SRR 清单先用 fetch --runs 取 RunInfo")
            return "file", p
        if _looks_like_path(pos):
            raise DataError(f"找不到文件 {pos} (相对当前目录 {Path.cwd()}); 类群名请去掉路径/后缀, 或用 --taxon")
        return "taxon", pos
    if getattr(a, "runinfo_file", None):
        p = Path(a.runinfo_file)
        if not p.is_file():
            raise DataError(f"找不到 RunInfo 文件 {p}")
        return "file", p
    if getattr(a, "taxon", None) or getattr(a, "taxid", None):
        return "taxon", getattr(a, "taxon", None)
    raise UsageError("没有输入: 请给类群名 / 项目目录 / table.tsv / RunInfo 文件, 或 --taxon / --taxid")


def needs_network(a):
    """cli 用: 是否要联网 (取 RunInfo, 或粗口径按阶元分组要查 TaxID)."""
    try:
        kind, _ = resolve_source(a)
    except (DataError, UsageError):
        return False
    if kind == "taxon":
        return True
    return a.rank != "none" and a.taxonomy_source != "local" and a.mode != "fine"


def _read_rows(path):
    if path.suffix.lower() == ".csv":
        with open(path, encoding="utf-8-sig", newline="") as f:
            rd = csv.DictReader(f)
            return list(rd.fieldnames or []), [dict(r) for r in rd]
    return read_tsv(path)


def _fetch_runinfo(a, eutils):
    """类群检索: 增量缓存放临时目录, 用完即删; --keep 才把 runinfo.tsv 复制出来.
    -> (列名, 行, 元数据). 部分结果会把跳过报告与 manifest 保留在保存的 RunInfo/统计文件旁边."""
    tmp = tempfile.mkdtemp(prefix="osra_stats_")
    try:
        base = dict(name=None, report_dir=None, full=False, full_days=30, runs=None, column=None, sheet=None,
                    run_identifiers=None, bioprojects=None, max_runs=source.DEFAULT_MAX_RUNS, query=None, taxid=None)
        ns = argparse.Namespace(**{**base, **vars(a), "outdir": tmp, "runinfo_file": None})
        rc = runinfo.run(ns, eutils=eutils)
        src = Path(tmp) / "runinfo.tsv"
        if not src.exists():
            raise DataError(f"没有取到 RunInfo (runinfo 退出码 {rc})")
        manifest_path = Path(tmp) / "state" / "manifest.json"
        skipped_path = Path(tmp) / "lists" / "records_skipped.txt"
        meta = {"partial": False, "skipped": 0, "problems": [], "skipped_report": None, "manifest": None}
        if manifest_path.exists():
            meta["_manifest_bytes"] = manifest_path.read_bytes()
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                manifest = {}
            meta["partial"] = bool(manifest.get("partial"))
            meta["problems"] = list(manifest.get("problems") or [])
        if skipped_path.exists():
            meta["_skipped_bytes"] = skipped_path.read_bytes()
            try:
                meta["skipped"] = sum(1 for x in skipped_path.read_text(encoding="utf-8").splitlines() if x.strip())
            except OSError:
                meta["skipped"] = 0
            meta["partial"] = True
        if a.keep is not None:
            dst = Path(a.keep or f"{name_of(a)}_runinfo.tsv")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            print(f"[stats] RunInfo -> {dst}")
            runinfo_meta.sync_sidecars(dst, meta)
            if dst.name == "runinfo.tsv" and ((dst.parent / "state").is_dir() or (dst.parent / "lists").is_dir()):
                project_manifest = dst.parent / "state" / "manifest.json"
                project_skipped = dst.parent / "lists" / "records_skipped.txt"
                had_inventory = project_manifest.exists() or (dst.parent / "annotate.tsv").exists()
                if had_inventory:
                    runinfo_meta.mark_saved_runs_changed(dst.parent, dst)
                if "_manifest_bytes" in meta:
                    project_manifest.parent.mkdir(parents=True, exist_ok=True)
                    project_manifest.write_bytes(meta["_manifest_bytes"])
                else:
                    project_manifest.unlink(missing_ok=True)
                src_uids = Path(tmp) / "state" / "sra_uids.txt"
                project_uids = dst.parent / "state" / "sra_uids.txt"
                if src_uids.exists() and src_uids.resolve() != project_uids.resolve():
                    project_uids.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src_uids, project_uids)
                else:
                    project_uids.unlink(missing_ok=True)
                if meta.get("partial") and "_skipped_bytes" in meta:
                    project_skipped.parent.mkdir(parents=True, exist_ok=True)
                    project_skipped.write_bytes(meta["_skipped_bytes"])
                else:
                    project_skipped.unlink(missing_ok=True)
        cols, rows = read_tsv(src)
        return cols, rows, meta
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---- 统计 ----
def _type_filter(spec, coarse):
    """--type -> (行类型判定函数, 粗口径下依赖 annotate 的类型名列表)."""
    try:
        want = {norm_type(x) for x in expand_types(spec)}
    except ValueError as e:
        raise UsageError(str(e)) from e
    risky = sorted(t.strip() for t in spec.split(",") if norm_type(t) in NEEDS_ANNOTATE)
    long_ = {norm_type(x) for x in LONG_GENOMIC}
    rna = {"bulk_rna", "scrna", "spatial_rna"}

    def keep(t):
        n = norm_type(t)
        if n in want:
            return True
        if coarse and t == RNA_UNSPLIT:
            return bool(want & rna)
        return coarse and t == "long_read_WGS" and bool(want & long_)
    return keep, (risky if coarse else [])


def _raw_keep(spec):
    """raw 模式的 --type: 逗号分隔的原始 LibraryStrategy, 不区分大小写, 不展开别名."""
    want = {x.strip().lower() for x in spec.split(",") if x.strip()}
    return lambda t: t.lower() in want


def _ranks(rows, rank, a, eutils):
    """{TaxID: 阶元名}; 粗口径用 Resolver (taxdump -> 缓存 -> NCBI)."""
    tids = sorted({norm_taxid(r.get("TaxID")) for r in rows if r.get("TaxID")})
    eu = eutils
    if eu is None and a.taxonomy_source != "local":
        eu = Eutils(*identity(a))
    res = Resolver(a.taxonomy_source, a.taxdump, eu, use_cache=not a.no_cache)
    recs = res.lookup(tids)
    return {t: (recs[t].get(rank) or NO_RANK) if recs[t]["status"] == "ok" else NO_RANK for t in tids}


def summarize(rows, rank, coarse, group_of=None, order=None):
    """rows 已带 _type. -> (cols, 行 dict 列表, 合计行); 纯函数. order 缺省按口径取固定顺序 (raw 模式传 [] 即字母序)."""
    if order is None:
        order = COARSE_ORDER if coarse else DIST_ORDER
    g = {}
    for r in rows:
        k = ((group_of(r) if rank != "none" else ""), r["_type"])
        g.setdefault(k, []).append(r)

    def agg(rs):
        out = {"n_samples": len({r.get("sample_key_derived") or (r.get("BioSample") or "").strip() or r.get("Run") for r in rs}), "n_runs": len(rs),
               "total_Gb": round(math.fsum(num(r.get("bases")) for r in rs) / 1e9, 3),
               "download_GB": round(math.fsum(num(r.get("size_MB")) for r in rs) * 1048576 / 1e9, 3)}
        if rank != "none":
            out = {"n_taxids": len({norm_taxid(r.get("TaxID")) for r in rs}), **out}
        return out

    def key(k):
        return (k[0], order.index(k[1]) if k[1] in order else len(order), k[1])
    cols = ([rank] if rank != "none" else []) + ["data_type"] + (["n_taxids"] if rank != "none" else []) + [
        "n_samples", "n_runs", "total_Gb", "download_GB"]
    out = [{**({rank: k[0]} if rank != "none" else {}), "data_type": k[1], **agg(g[k])} for k in sorted(g, key=key)]
    return cols, out, agg(rows)


def notes(coarse, n_empty, n_size0, dropped_type=0, raw=False):
    if raw:
        how = "raw, 直接按 NCBI 原始 LibraryStrategy 聚合, 不做重分类 (空值记 (empty))"
    elif coarse:
        how = ("coarse, 只用 RunInfo 列 (LibraryStrategy / LibrarySource / Platform / bases); 短读长 RNA-Seq 记 "
               "RNA-Seq_unsplit (未拆分 bulk 与 scRNA, 仅 LibrarySource 为单细胞来源时记 scRNA); 长读长基因组记 "
               "long_read_WGS (不分 HiFi/CLR/ONT)")
    else:
        how = "fine, 用 table.tsv 的细分类 (dist_type)"
    n = ["口径: " + how,
         f"download_GB = size_MB * 1048576 / 1e9 (MiB 换算); size_MB=0 的 run {n_size0} 个 (<1 MB 的小库, 下载量略低估)",
         f"bases=0 的 run {n_empty} 个不统计"]
    if dropped_type:
        n.append(f"--type 过滤掉 {dropped_type} 个 run")
    return n


def _print_table(cols, rows, total):
    tot = {c: "" for c in cols}
    tot.update(total)
    tot[cols[0]] = "TOTAL"
    body = [[str(r.get(c, "")) for c in cols] for r in rows + [tot]]
    w = [max(len(c), *(len(x[i]) for x in body)) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w[i]) for i, c in enumerate(cols)))
    for x in body:
        print("  ".join(v.rjust(w[i]) if v.replace(".", "", 1).isdigit() else v.ljust(w[i]) for i, v in enumerate(x)))


def _write_out(path, cols, rows, note_lines, defs=None):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    ext = p.suffix.lower()
    if ext == ".xlsx":
        sheets = {"Stats": (cols, rows), "Notes": (["note"], [{"note": x} for x in note_lines])}
        if defs is not None:
            sheets["Definitions"] = (DEF_COLS, defs)
        write_report(p.with_suffix(""), sheets, "xlsx")
    elif ext in (".tsv", ".csv"):
        write_delimited(p, cols, rows, "," if ext == ".csv" else "\t")
        if defs is not None:
            write_delimited(p.with_suffix(".definitions.tsv"), DEF_COLS, defs, "\t")
    else:
        raise UsageError(f"--out 只支持 .tsv / .csv / .xlsx, 收到 {path}")


def run(a, eutils=None):
    kind, path = resolve_source(a)
    if kind == "taxon":
        a.taxon = path
    if a.out and Path(a.out).suffix.lower() not in (".tsv", ".csv", ".xlsx"):
        raise UsageError(f"--out 只支持 .tsv / .csv / .xlsx, 收到 {a.out}")
    run_meta = {}
    if kind == "taxon":
        cols_in, rows, run_meta = _fetch_runinfo(a, eutils)
    else:
        cols_in, rows = _read_rows(path)
        run_meta = runinfo_meta.saved_run_meta(path)
        if a.keep is not None:
            print("[stats] --keep 只对类群检索有效, 已忽略")
    has_cat = "category_derived" in cols_in
    mode = a.mode if a.mode != "auto" else ("fine" if has_cat else "coarse")
    if mode == "fine" and not has_cat:
        raise UsageError("--mode fine 需要带 category_derived 的 table.tsv (先 organise-sra inventory); 或用 --mode coarse")
    for c in ("Run", "bases"):
        if c not in cols_in:
            raise DataError(f"输入缺少列 {c}: 不是 RunInfo / table.tsv?")
    raw = mode == "raw"
    if raw and "LibraryStrategy" not in cols_in:
        raise DataError("--mode raw 需要 LibraryStrategy 列: 不是 RunInfo / table.tsv?")
    coarse = mode == "coarse"
    if coarse:
        rows = classify_runs(rows, load_rules())
    fields = parse_fields(a.field)                  # 正则非法先于任何取数报错
    ok, empty = split_empty(rows)
    n_field = 0
    if fields:                                      # 在 split_empty 之后、聚合之前
        n0 = len(ok)
        ok = apply_fields(ok, list(cols_in) + sorted({k for r in ok[:1] for k in r} - set(cols_in)), fields)
        n_field = n0 - len(ok)
    for r in ok:
        r["_type"] = (r.get("LibraryStrategy") or "").strip() or "(empty)" if raw else dist_type(r, coarse=coarse)
    dropped = 0
    if a.type:
        keep, risky = _type_filter(a.type, coarse) if not raw else (_raw_keep(a.type), [])
        if risky:
            print(f"[stats] 警告: 粗口径下 --type {','.join(risky)} 依赖 annotate 注释, 结果不完整 "
                  f"(只能靠 RunInfo 列识别); 先运行 organise-sra inventory 再用精口径", file=sys.stderr)
        n0 = len(ok)
        ok = [r for r in ok if keep(r["_type"])]
        dropped = n0 - len(ok)
    group_of = None
    if a.rank != "none":
        if coarse or raw:
            m = _ranks(ok, a.rank, a, eutils)

            def group_of(r):
                return m.get(norm_taxid(r.get("TaxID")), NO_RANK)
        else:
            def group_of(r):
                return r.get(a.rank) or NO_RANK
    cols, out, total = summarize(ok, a.rank, coarse, group_of, order=[] if raw else None)
    note_lines = notes(coarse, len(empty), sum(num(r.get("size_MB")) == 0 for r in ok), dropped, raw)
    if a.out:
        runinfo_meta.sync_sidecars(Path(a.out), run_meta)
    if run_meta.get("partial"):
        skipped = run_meta.get("skipped", 0)
        where = run_meta.get("skipped_report")
        msg = f"RunInfo 不完整 (partial): NCBI 无法返回 {skipped} 条记录, 已跳过"
        if where:
            msg += f" (见 {where})"
        note_lines.append(msg)
        extra = [p for p in run_meta.get("problems", []) if "跳过" not in p and "records_skipped" not in p]
        note_lines += [f"RunInfo 警告: {p}" for p in extra]
    if fields:
        note_lines.append(f"{field_note(fields)} 过滤掉 {n_field} 个 run")
    _print_table(cols, out, total)
    for x in note_lines:
        print("# " + x)
    if a.out:
        seen = list(dict.fromkeys(r["data_type"] for r in out))          # 与统计表同序
        _write_out(a.out, cols, out, note_lines, definition_rows(seen, load_rules(), raw=raw))
        print(f"[stats] -> {a.out}")
    return 0
