"""brief: 精简 Run 表 — 默认只有 科/属/种/数据类型/Run (一行一个 run).

用法: organise-sra report brief --name <项目名> [--type shallow_WGS,deep_WGS] [--add BioProject,Platform,geo_loc_name]
输入: table.tsv (04 table)   输出: brief.tsv, <项目名>_brief_<date>.xlsx (--report-dir)
species 列只在鉴定到种时填 (id_level_derived=species); 只到属/科的记录种列留空, NCBI 原名要看加 --add ScientificName,id_level_derived.
--add 的列名取自 table.tsv (Excel 总表 Runs 页的列).
"""

from ...core.args import parse_strict
from ...core.exceptions import UsageError
from ...core.io.sheets import write_report
from ...core.io.tsv import write_tsv
from ...core.paths import (
    add_common,
    add_format,
    add_project_dir,
    data_dir,
    name_of,
    report_dir,
    summary,
    table_path,
    today,
)
from ...taxonomy.wormsmap import EXTRA_COLS, add_worms_argument, apply_table, load_worms, wants_worms
from ..contract import load_table
from ..selection import type_predicate

BASE = ["family", "genus", "species", "data_type", "accession"]


def brief_rows(table, types=None, add=(), worms=None):
    """worms: {TaxID: worms.tsv 行} 时用 WoRMS 有效名并追加 EXTRA_COLS (见 wormsmap); None 时与旧版逐字相同."""
    keep = type_predicate(types) if types else None     # 与 select 同一套类型词表 (别名、不分大小写、- 与 _ 等价)
    if worms is not None:
        table = apply_table(table, worms)
    extra = EXTRA_COLS if worms is not None else []
    out = []
    for r in table:
        if keep and not keep(r):
            continue
        sp = r.get("species", "") if r.get("id_level_derived") == "species" else ""
        row = {"family": r.get("family", ""), "genus": r.get("genus", ""), "species": sp,
               "data_type": r.get("category_derived", ""), "accession": r.get("Run", "")}
        row.update({c: r.get(c, "") for c in extra})
        row.update({c: r.get(c, "") for c in add})
        out.append(row)
    out.sort(key=lambda x: (x["family"], x["genus"], x["species"], x["data_type"], x["accession"]))
    return BASE + extra + [c for c in add if c not in BASE + extra], out


def add_arguments(p):
    add_project_dir(p)
    add_common(p)
    add_format(p)
    p.add_argument("--type", help="只要这些数据类型 (逗号分隔), 默认全部")
    p.add_argument("--add", help="追加列 (逗号分隔, 取自 table.tsv 的列名)")
    add_worms_argument(p)


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "brief"))


def run(a):
    d = data_dir(a)
    tcols, table = load_table("brief", table_path(a, d))
    add = [c.strip() for c in (a.add or "").split(",") if c.strip()]
    bad = [c for c in add if c not in tcols]
    if bad:
        raise UsageError(f"table.tsv 没有这些列: {', '.join(bad)}")
    types = [x.strip() for x in a.type.split(",") if x.strip()] if a.type else None
    cols, rows = brief_rows(table, types, add, load_worms(d, a) if wants_worms(a) else None)
    write_tsv(d / "brief.tsv", cols, rows)
    path = write_report(report_dir(a) / f"{name_of(a)}_brief_{today()}", {"brief": (cols, rows)}, a.report_format)[0]
    summary("brief", [f"{len(rows)} run, {len({r['species'] for r in rows} - {''})} 个种", f"-> {path}"])
    return 0
