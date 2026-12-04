"""result: the one-table deliverable - family, genus, species, category_derived, Run, Gb (one row per run).

Usage: organise-sra result --name <项目名> [-o TEMPDIR] --report-dir RESULTDIR [--worms] [--type RNA-Seq,deep_WGS]
Input : table.tsv (04 table) [+ worms.tsv with --worms]     Output: <项目名>_result_<date>.xlsx and .tsv in --report-dir
Gb = bases of that run / 1e9 (run level; sample-level totals used for category_derived are in table.tsv).
species keeps the NCBI name for records that are only identified to genus (e.g. 'Genus sp. A1'); with --worms
family / genus / species of species-level records use the WoRMS accepted name, records WoRMS did not match keep NCBI names.
"""

from ..cli.parser import parse_strict
from ..exceptions import DataError
from ..io.sheets import write_report
from ..io.tsv import read_tsv, write_tsv
from ..ncbi.parse import norm_taxid
from ..paths import add_common, add_format, data_dir, name_of, report_dir, summary, today

COLS = ["family", "genus", "species", "category_derived", "Run", "Gb"]


def _gb(r):
    try:
        return round(float(r.get("bases") or 0) / 1e9, 3)
    except ValueError:
        return 0.0


def result_rows(table, types=None, worms=None):
    worms = {norm_taxid(k): v for k, v in (worms or {}).items()}
    out = []
    for r in table:
        if types and r.get("category_derived") not in types:
            continue
        fam, gen, sp = r.get("family", ""), r.get("genus", ""), r.get("species", "")
        w = worms.get(norm_taxid(r.get("TaxID", "")))
        if w and w.get("worms_family"):
            fam = w["worms_family"]
            if w.get("worms_genus"):
                gen = w["worms_genus"]
            if r.get("id_level_derived") == "species" and w.get("worms_valid_name"):
                sp = w["worms_valid_name"]
        out.append({"family": fam, "genus": gen, "species": sp, "category_derived": r.get("category_derived", ""),
                    "Run": r.get("Run", ""), "Gb": _gb(r)})
    out.sort(key=lambda x: (x["family"], x["genus"], x["species"], x["category_derived"], x["Run"]))
    return out


def add_arguments(p):
    add_common(p)
    add_format(p)
    p.add_argument("--type", help="only these category_derived values (comma separated), default all")
    p.add_argument("--worms", action="store_true", help="use worms.tsv (run the worms step first)")


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "result"))


def run(a):
    d = data_dir(a)
    table = read_tsv(d / "table.tsv")[1]
    worms = {}
    if a.worms:
        if not (d / "worms.tsv").exists():
            raise DataError("worms.tsv not found; run: organise-sra worms --name " + name_of(a))
        worms = {norm_taxid(w["TaxID"]): w for w in read_tsv(d / "worms.tsv")[1]}
    types = [x.strip() for x in a.type.split(",") if x.strip()] if a.type else None
    rows = result_rows(table, types, worms)
    rd = report_dir(a)
    write_tsv(rd / f"{name_of(a)}_result_{today()}.tsv", COLS, rows)
    path = write_report(rd / f"{name_of(a)}_result_{today()}", {"result": (COLS, rows)}, a.report_format)[0]
    summary("result", [f"{len(rows)} runs, {sum(r['Gb'] for r in rows):.1f} Gb total", f"-> {path}"])
    return 0
