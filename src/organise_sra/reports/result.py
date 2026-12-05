"""result: the one-table deliverable - family, genus, species, category_derived, Run, Gb (one row per run).

Usage: organise-sra result --name <项目名> [-o TEMPDIR] --report-dir RESULTDIR [--worms] [--type RNA-Seq,deep_WGS]
Input : table.tsv (04 table) [+ worms.tsv with --worms]     Output: <项目名>_result_<date>.xlsx and .tsv in --report-dir
Gb = bases of that run / 1e9 (run level; sample-level totals used for category_derived are in table.tsv).
species keeps the NCBI name for records that are only identified to genus (e.g. 'Genus sp. A1'); with --worms
family / genus / species of species-level records use the WoRMS accepted name, records WoRMS did not match keep NCBI names.
"""

from ..cli.parser import parse_strict
from ..contract import load_table
from ..io.sheets import write_report
from ..io.tsv import write_tsv
from ..ncbi.parse import norm_taxid
from ..paths import add_common, add_format, add_project_dir, data_dir, name_of, report_dir, summary, table_path, today
from ..selection import type_predicate
from .wormsmap import EXTRA_COLS, apply_row, load_worms

COLS = ["family", "genus", "species", "category_derived", "Run", "Gb"]
WORMS_COLS = COLS + EXTRA_COLS


def _gb(r):
    try:
        return round(float(r.get("bases") or 0) / 1e9, 3)
    except ValueError:
        return 0.0


def result_rows(table, types=None, worms=None):
    """worms: None = NCBI 分类 (6 列); 给了 dict (即使为空) = --worms: 用 WoRMS 有效名并追加 EXTRA_COLS (见 wormsmap)."""
    keep = type_predicate(types) if types else None     # 与 select 同一套类型词表
    wmap = {norm_taxid(k): v for k, v in (worms or {}).items()}
    out = []
    for r in table:
        if keep and not keep(r):
            continue
        row = {"family": r.get("family", ""), "genus": r.get("genus", ""), "species": r.get("species", ""),
               "category_derived": r.get("category_derived", ""), "Run": r.get("Run", ""), "Gb": _gb(r)}
        if worms is not None:
            o = apply_row(r, wmap.get(norm_taxid(r.get("TaxID", ""))))
            row.update({k: o[k] for k in ("family", "genus", "species", *EXTRA_COLS)})
        out.append(row)
    out.sort(key=lambda x: (x["family"], x["genus"], x["species"], x["category_derived"], x["Run"]))
    return out


def add_arguments(p):
    add_project_dir(p)
    add_common(p)
    add_format(p)
    p.add_argument("--type", help="only these category_derived values (comma separated), default all")
    p.add_argument("--worms", action="store_true",
                   help="use worms.tsv (run the worms step first): WoRMS accepted names + class order worms_environment "
                        "name_source ncbi_* columns; unmatched / ambiguous / phylum_mismatch rows keep NCBI names")


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "result"))


def run(a):
    d = data_dir(a)
    table = load_table("result", table_path(a, d))[1]
    worms = load_worms(d, a) if a.worms else None
    types = [x.strip() for x in a.type.split(",") if x.strip()] if a.type else None
    rows = result_rows(table, types, worms)
    rd = report_dir(a)
    cols = WORMS_COLS if worms is not None else COLS
    write_tsv(rd / f"{name_of(a)}_result_{today()}.tsv", cols, rows)
    path = write_report(rd / f"{name_of(a)}_result_{today()}", {"result": (cols, rows)}, a.report_format)[0]
    summary("result", [f"{len(rows)} runs, {sum(r['Gb'] for r in rows):.1f} Gb total", f"-> {path}"])
    return 0
