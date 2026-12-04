"""dist: 某类群 SRA 数据分布 — 科 × 属 × 种 × 数据类型 的样本数 / run 数 / 数据量 / 登录号.

用法: organise-sra dist --name <项目名>
输入: table.tsv (04 table)
输出: dist.tsv (长表, 全部登录号), <项目名>_dist_<date>.xlsx: Long (同 dist.tsv, 登录号超 Excel 单格上限时截断并注明) + Matrix (行=科/属/种, 列=数据类型, 值=样本数).
分组键 = TaxID (不同 TaxID 不会被并成一行, 如多个只到属的未定种).
"""
import math

from ..classify import ordered_categories
from ..cli.parser import parse_strict
from ..io.sheets import write_report
from ..io.tsv import num, read_tsv, write_tsv
from ..io.xlsx import MAX_CELL
from ..ncbi.parse import norm_taxid
from ..paths import add_common, add_format, data_dir, name_of, report_dir, summary, today

COLS = ["family", "genus", "species", "id_level_derived", "TaxID", "data_type", "n_samples", "n_runs", "total_Gb",
        "accessions"]


def dist_rows(table):
    g = {}
    for r in table:
        g.setdefault((norm_taxid(r.get("TaxID")), r.get("category_derived", "")), []).append(r)
    out = []
    for (tid, cat), rs in g.items():
        f = rs[0]
        samples = {}
        for r in rs:
            samples.setdefault(r.get("sample_key_derived") or r.get("Run"), []).append(num(r.get("bases")) / 1e9)
        sp = f.get("species", "") if f.get("id_level_derived") == "species" else ""
        out.append({"family": f.get("family", ""), "genus": f.get("genus", ""), "species": sp,
                    "id_level_derived": f.get("id_level_derived", ""), "TaxID": tid, "data_type": cat,
                    "n_samples": len(samples), "n_runs": len(rs),
                    "total_Gb": round(math.fsum(x for v in samples.values() for x in v), 3),
                    "accessions": ";".join(sorted(r.get("Run", "") for r in rs))})
    out.sort(key=lambda x: (x["family"], x["genus"], x["species"], x["TaxID"], x["data_type"]))
    return out


def matrix(rows):
    cats = ordered_categories(r["data_type"] for r in rows)
    g = {}
    for r in rows:
        k = (r["family"], r["genus"], r["species"], r["id_level_derived"], r["TaxID"])
        g.setdefault(k, {})[r["data_type"]] = r["n_samples"]
    cols = ["family", "genus", "species", "id_level_derived", "TaxID"] + cats
    return cols, [dict(zip(cols, k), **{c: v.get(c, 0) for c in cats}) for k, v in g.items()]


def add_arguments(p):
    add_common(p)
    add_format(p)


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "dist"))


def run(a):
    d = data_dir(a)
    rows = dist_rows(read_tsv(d / "table.tsv")[1])
    write_tsv(d / "dist.tsv", COLS, rows)
    cut = 0
    xrows = []
    for r in rows:
        x = dict(r)
        if len(x["accessions"]) > MAX_CELL - 40:
            x["accessions"] = x["accessions"][:MAX_CELL - 40].rsplit(";", 1)[0] + ";...(truncated, see dist.tsv)"
            cut += 1
        xrows.append(x)
    path = write_report(report_dir(a) / f"{name_of(a)}_dist_{today()}", {"Long": (COLS, xrows), "Matrix": matrix(rows)},
                        a.report_format)[0]
    summary("dist", [f"{len(rows)} 行 (TaxID × 数据类型), {len({r['TaxID'] for r in rows})} 个 TaxID",
                     f"-> {path}"] + ([f"{cut} 个登录号单元格超 Excel 上限已截断, 全量见 dist.tsv"] if cut else []))
    return 0
