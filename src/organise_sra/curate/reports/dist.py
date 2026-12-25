"""dist: 某类群 SRA 数据分布 — 科 × 属 × 种 × 数据类型 的样本数 / run 数 / 数据量 / Run 清单.

用法: organise-sra report dist --name <项目名>
输入: table.tsv (04 table)
输出: dist.tsv (长表, 全部 Run), dist_summary.tsv (属级汇总), <项目名>_dist_<date>.xlsx:
  Summary (行=科/属 + 合计行, 左块=各数据类型样本数, 右块 Gb_* = 各数据类型数据量, 均为纯数字) +
  Long (同 dist.tsv, Run 清单超 Excel 单格上限时截断并注明) + Matrix (行=科/属/种, 列=数据类型, 值=样本数).
数据类型 data_type: 长读长按 long_type_derived 拆成 HiFi / CLR / ONT / PacBio_unknown (与 download --type hifi/ont 同一口径),
长读长转录组记 long_RNA, 短读长 RNA-Seq 按 rna_type_derived 拆 bulk_RNA / scRNA, 其余沿用 category_derived.
bases=0 (或空) 的 run 不进统计 (只看 bases, 不看 size_MB), 终端提醒条数与 BioProject.
分组键 = TaxID (不同 TaxID 不会被并成一行, 如多个只到属的未定种).
"""
import math

from ...catalog import runinfo_meta
from ...catalog.classify import DIST_ORDER, dist_type, empty_notice, split_empty
from ...core.args import parse_strict
from ...core.io.sheets import write_report
from ...core.io.tsv import num, write_tsv
from ...core.io.xlsx import MAX_CELL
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
from ...ncbi.parse import norm_taxid
from ...taxonomy.wormsmap import EXTRA_COLS, add_worms_argument, apply_table, load_worms, wants_worms
from ..contract import load_table

NO_GENUS = "(no genus)"
COLS = ["family", "genus", "species", "id_level_derived", "TaxID", "data_type", "n_samples", "n_runs", "total_Gb",
        "accessions"]


def dist_order(cats):
    cats = list(dict.fromkeys(cats))
    return [c for c in DIST_ORDER if c in cats] + sorted(c for c in cats if c not in DIST_ORDER)


def _tid_key(x):
    return (0, int(x), x) if x.isdigit() else (1, 0, x)


def _uniq(rs, key):
    return ";".join(dict.fromkeys(x for x in (r.get(key, "") for r in rs) if x))


def dist_rows(table, worms=None):
    """worms: {TaxID: worms.tsv 行} 时 (--worms) 用 WoRMS 有效名, 并把种及种下的异名按 valid_AphiaID 合并成一行
    (TaxID 列用 ; 连接全部原 TaxID); 只到属/科的记录仍按各自 TaxID 分行. None 时与旧版逐字相同."""
    if worms is not None:
        table = apply_table(table, worms)
    g = {}
    for r in table:
        g.setdefault((r.get("_group") or norm_taxid(r.get("TaxID")), dist_type(r)), []).append(r)
    out = []
    for (_, cat), rs in g.items():
        f = rs[0]
        tid = ";".join(sorted({norm_taxid(r.get("TaxID")) for r in rs}, key=_tid_key))
        samples = {}
        for r in rs:
            samples.setdefault(r.get("sample_key_derived") or r.get("Run"), []).append(num(r.get("bases")) / 1e9)
        sp = f.get("species", "") if f.get("id_level_derived") == "species" else ""
        out.append({"family": f.get("family", ""), "genus": f.get("genus", ""), "species": sp,
                    "id_level_derived": f.get("id_level_derived", ""), "TaxID": tid, "data_type": cat,
                    "n_samples": len(samples), "n_runs": len(rs),
                    "total_Gb": round(math.fsum(x for v in samples.values() for x in v), 3),
                    "accessions": ";".join(sorted(r.get("Run", "") for r in rs))})
        if worms is not None:
            out[-1].update({"class": f.get("class", ""), "order": f.get("order", ""),
                            **{k: _uniq(rs, k) for k in ("worms_environment", "name_source", "ncbi_family", "ncbi_genus",
                                                         "ncbi_species")}})
    out.sort(key=lambda x: (x["family"], x["genus"], x["species"], x["TaxID"], x["data_type"]))
    return out


def matrix(rows):
    cats = dist_order(r["data_type"] for r in rows)
    g = {}
    for r in rows:
        k = (r["family"], r["genus"], r["species"], r["id_level_derived"], r["TaxID"])
        g.setdefault(k, {})[r["data_type"]] = r["n_samples"]
    cols = ["family", "genus", "species", "id_level_derived", "TaxID"] + cats
    return cols, [dict(zip(cols, k), **{c: v.get(c, 0) for c in cats}) for k, v in g.items()]


def summary_table(table):
    """属级汇总 -> (cols, rows). 行 = 科/属 (无属的记 (no genus)) + 最后一行合计 (family=TOTAL);
    列 = family, genus, 各数据类型样本数, n_samples (去重, 同一样本多种类型只算一次), Gb_<类型>, Gb_total. 全为数字."""
    types = dist_order(dist_type(r) for r in table)
    g = {}
    for r in table:
        k = (r.get("family", ""), r.get("genus", "") or NO_GENUS)
        g.setdefault(k, []).append(r)

    def block(rs):
        out, keys = {}, set()
        for t in types:
            sub = [r for r in rs if dist_type(r) == t]
            out[t] = len({r.get("sample_key_derived") or r.get("Run") for r in sub})
            out["Gb_" + t] = round(math.fsum(num(r.get("bases")) / 1e9 for r in sub), 3)
            keys |= {r.get("sample_key_derived") or r.get("Run") for r in sub}
        out["n_samples"] = len(keys)
        out["Gb_total"] = round(math.fsum(out["Gb_" + t] for t in types), 3)
        return out

    cols = ["family", "genus"] + types + ["n_samples"] + ["Gb_" + t for t in types] + ["Gb_total"]
    rows = [{"family": f, "genus": ge, **block(rs)} for (f, ge), rs in sorted(g.items())]
    rows.append({"family": "TOTAL", "genus": "", **block(table)})
    return cols, rows


def add_arguments(p):
    add_project_dir(p)
    add_common(p)
    add_format(p)
    add_worms_argument(p)


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "dist"))


def run(a):
    d = data_dir(a)
    source_table = table_path(a, d)
    run_meta = runinfo_meta.saved_run_meta(source_table)
    table, empty = split_empty(load_table("dist", source_table)[1])
    for line in empty_notice(empty, "dist 统计"):
        print(line)
    note_lines = []
    if run_meta.get("partial"):
        skipped = run_meta.get("skipped", 0)
        where = run_meta.get("skipped_report")
        msg = f"RunInfo 不完整 (partial): NCBI 无法返回 {skipped} 条记录, 已跳过"
        if where:
            msg += f" (见 {where})"
        note_lines.append(msg)
        extra = [p for p in run_meta.get("problems", []) if "跳过" not in p and "records_skipped" not in p]
        note_lines += [f"RunInfo 警告: {p}" for p in extra]
    worms = load_worms(d, a) if wants_worms(a) else None
    cols = COLS + EXTRA_COLS if worms is not None else COLS
    rows = dist_rows(table, worms)
    write_tsv(d / "dist.tsv", cols, rows)
    runinfo_meta.sync_sidecars(d / "dist.tsv", run_meta)
    s_cols, s_rows = summary_table(apply_table(table, worms) if worms is not None else table)
    write_tsv(d / "dist_summary.tsv", s_cols, s_rows)
    runinfo_meta.sync_sidecars(d / "dist_summary.tsv", run_meta)
    cut = 0
    xrows = []
    for r in rows:
        x = dict(r)
        if len(x["accessions"]) > MAX_CELL - 40:
            x["accessions"] = x["accessions"][:MAX_CELL - 40].rsplit(";", 1)[0] + ";...(truncated, see dist.tsv)"
            cut += 1
        xrows.append(x)
    sheets = {"Summary": (s_cols, s_rows), "Long": (cols, xrows), "Matrix": matrix(rows)}
    if note_lines:
        sheets["Notes"] = (["note"], [{"note": x} for x in note_lines])
    paths = write_report(report_dir(a) / f"{name_of(a)}_dist_{today()}", sheets, a.report_format)
    for exported in paths:
        runinfo_meta.sync_sidecars(exported, run_meta)
    path = paths[0]
    tot = s_rows[-1]
    top = ", ".join(f"{t} {tot[t]}" for t in s_cols[2:] if not t.startswith("Gb_") and t != "n_samples" and tot[t])
    summary("dist", [f"{len(rows)} 行 (TaxID × 数据类型), {len({r['TaxID'] for r in rows})} 个 TaxID, 样本 {tot['n_samples']}",
                     f"样本数 (按类型): {top}", f"-> {path}"] + ([f"{cut} 个 Run 单元格超 Excel 上限已截断, 全量见 dist.tsv"] if cut else [])
            + note_lines)
    return 0
