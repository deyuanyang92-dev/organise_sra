"""04 table: 按 Run 合并 RunInfo + annotate + 阶元, 派生数据类型, 输出总表 TSV 与 Excel.

用法: organise-sra inventory --only table --name <项目名> [--rules rules.json]
输入: runinfo.tsv (必需), annotate.tsv, taxonomy.tsv, manifest.json (可缺)
输出: table.tsv, samples.tsv, species_summary.tsv, reports/<项目名>_SRA_<date>.xlsx (--report-dir), state/table.stamp.json
输入三表与规则都没变 (table.stamp.json 记录其 sha1) 且输出还在时跳过, 沿用上次的 Excel; --full 强制重做.
"""
import hashlib
import json
from collections import Counter
from pathlib import Path

from ..core import layout
from ..core.args import parse_strict
from ..core.io.sheets import write_report
from ..core.io.tsv import read_tsv, write_tsv
from ..core.paths import add_common, add_format, data_dir, name_of, report_dir, summary, today
from ..ncbi.parse import norm_taxid
from . import typedict
from .classify import (
    add_assay_type,
    add_id_level,
    add_long_type,
    add_rna_type,
    classify_runs,
    empty_notice,
    load_rules,
    ordered_categories,
    split_empty,
    summarize_samples,
    summarize_species,
)

CAT_SHEETS = ["shallow_WGS", "deep_WGS", "long_read_WGS", "RNA-Seq", "Hi-C"]
QC_CATS = ["WGS_metagenomic", "WGS_other_platform"]
DERIVED = ["platform_type_derived", "sample_key_derived", "BioProject_derived", "sample_total_Gb_derived", "category_derived",
           "category_rule_derived", "rna_type_derived", "rna_type_rule_derived", "assay_type_derived", "assay_type_rule_derived", "long_type_derived", "long_type_rule_derived",
           "mt_assembly_derived", "id_level_derived", "id_qualifier_derived", "qc_flag_derived"]


def lines_of(path):
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def _rename_clash(cols, taken, suffix):
    """与已有列重名的列加后缀 (同 pandas merge suffixes=("", suffix))."""
    return {c: (c + suffix if c in taken else c) for c in cols}


def merge(runinfo, annotate, taxonomy):
    """(cols, rows) ×3 -> (cols, rows); 按 Run / 规范化 TaxID 左连接, 行数不变, 缺值 ''."""
    cols, rows = list(runinfo[0]), [dict(r) for r in runinfo[1]]
    a_cols, a_rows = annotate
    t_cols, t_rows = taxonomy
    if a_rows and t_rows:       # 样本属性与阶元同名 (如 species) -> 属性改名 sample_<名>, 阶元保留原名
        clash = {c: f"sample_{c}" for c in t_cols if c != "TaxID" and c in a_cols}
        a_cols = [clash.get(c, c) for c in a_cols]
        a_rows = [{clash.get(k, k): v for k, v in r.items()} for r in a_rows]
    if a_rows:
        new = _rename_clash([c for c in a_cols if c != "Run"], set(cols), "_annotate")
        by = {}
        for r in a_rows:
            by.setdefault(r.get("Run"), r)
        for r in rows:
            a = by.get(r.get("Run"), {})
            r.update({n: a.get(c, "") for c, n in new.items()})
        cols += list(new.values())
    if t_rows:
        new = _rename_clash([c for c in t_cols if c != "TaxID"], set(cols), "_taxonomy")
        by = {}
        for r in t_rows:
            by.setdefault(r.get("TaxID"), r)
        for r in rows:
            t = by.get(norm_taxid(r.get("TaxID", "")), {})
            r.update({n: t.get(c, "") for c, n in new.items()})
        cols += list(new.values())
    for r in rows:
        for c in cols:
            if r.get(c) is None:
                r[c] = ""
    assert len(rows) == len(runinfo[1]), "merge changed row count"
    return cols, rows


def qc_table(cols, t, d, manifest, rules):
    PCR = {x.upper() for x in rules["pcr_selections"]}
    rows = [{"issue": r["category_derived"], "Run": r["Run"], "detail": r["category_rule_derived"]}
            for r in t if r.get("category_derived") in QC_CATS]
    rows += [{"issue": r["qc_flag_derived"], "Run": r["Run"],
              "detail": f"LibraryStrategy={r.get('LibraryStrategy', '')}, LibrarySource={r.get('LibrarySource', '')}; category unchanged ({r['category_derived']})"}
             for r in t if r.get("qc_flag_derived")]
    if "LibrarySelection" in cols:
        rows += [{"issue": "WGS_selection_PCR", "Run": r["Run"],
                  "detail": f"LibrarySelection=PCR, classified as {r['category_derived']}"}
                 for r in t if str(r.get("LibraryStrategy", "")).upper() == "WGS"
                 and str(r.get("LibrarySelection", "")).upper() in PCR]
    if "BioProject" in cols:
        rows += [{"issue": "empty_BioProject", "Run": r["Run"],
                  "detail": f"BioProject_derived={r['BioProject_derived']} (from SRA XML)" if r.get("BioProject_derived") else ""}
                 for r in t if r["BioProject"] == ""]
    rows += [{"issue": "run_not_found", "Run": x, "detail": "not in NCBI SRA"} for x in lines_of(layout.at(d, "runs_not_found.txt"))]
    rows += [{"issue": "annotate_missing", "Run": x, "detail": "no SRA XML"} for x in lines_of(layout.at(d, "annotate_missing.txt"))]
    rows += [{"issue": "taxonomy_missing", "Run": "", "detail": f"TaxID {x}"} for x in lines_of(layout.at(d, "taxonomy_missing.txt"))]
    rows += [{"issue": "manifest", "Run": "", "detail": x} for x in manifest.get("problems", [])]
    return ["issue", "Run", "detail"], rows


def fingerprint(d, rules, xlsx_dir, fmt="xlsx", td=None):
    # rna_type_derived 由字典 single_cell 判定, 字典变了必须重算
    tdv = td or typedict.load()
    sc = [tdv["single_cell"], tdv["long_read"], tdv["spatial_rna"], tdv["methylation"], tdv["rad_seq"]]   # long_type_derived 由字典 long_read 判定, 同样要进指纹
    h = hashlib.sha1(json.dumps([rules, str(xlsx_dir), sc] + ([fmt] if fmt != "xlsx" else []), sort_keys=True).encode())
    # issues 工作表还读取这三份清单和 manifest 的 problems, 也要进指纹
    try:
        h.update(json.dumps(json.loads(layout.at(d, "manifest.json").read_text(encoding="utf-8")).get("problems", []),
                            ensure_ascii=False).encode())
    except (OSError, ValueError):
        pass
    for n in ("runinfo.tsv", "annotate.tsv", "taxonomy.tsv", *(layout.LISTS + "/" + x for x in (
            "runs_not_found.txt", "annotate_missing.txt", "taxonomy_missing.txt"))):
        f = d / n
        if f.exists():
            with open(f, "rb") as x:
                for b in iter(lambda x=x: x.read(1 << 20), b""):
                    h.update(b)
        h.update(n.encode())
    return h.hexdigest()


def add_arguments(p):
    add_common(p)
    add_format(p)
    p.add_argument("--rules", help="分类规则 json, 替换内置 rules.json")
    p.add_argument("--mt-min-gb", type=float, help="mt_assembly_derived 的界限 (Gb/样本), 默认 rules.json 的 mt_min_gb=2")
    p.add_argument("--full", action="store_true", help="输入没变也重做")


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "table"))


def run(a):
    d = data_dir(a)
    stamp = layout.at(d, "table.stamp.json")
    rules = load_rules(a.rules)
    if a.mt_min_gb is not None:
        rules["mt_min_gb"] = a.mt_min_gb
    fp = fingerprint(d, rules, report_dir(a), a.report_format)
    try:
        old = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    if not a.full and old.get("sha1") == fp and Path(old.get("xlsx", "")).exists() and (d / "table.tsv").exists():
        summary("04_table", ["输入与上次相同, 跳过 (要重做加 --full)", f"-> {old['xlsx']}"])
        return 0
    runinfo = read_tsv(d / "runinfo.tsv")
    annotate = read_tsv(d / "annotate.tsv", required=False)
    taxonomy = read_tsv(d / "taxonomy.tsv", required=False)
    mf = layout.at(d, "manifest.json")
    manifest = json.loads(mf.read_text(encoding="utf-8")) if mf.exists() else {}

    if runinfo[1]:
        cols, t = merge(runinfo, annotate, taxonomy)
        t = add_id_level(add_long_type(add_assay_type(add_rna_type(classify_runs(t, rules)))))
        cols += [c for c in DERIVED if c not in cols]
    else:
        cols, t = runinfo[0] + ["category_derived", "category_rule_derived"], []
    ok, empty = split_empty(t)         # bases=0 的 run 留在 table.tsv / Runs 页, 但不进样本表 (samples / select / dist)
    s_cols, samples = summarize_samples(ok, cols)
    sp_cols, species = summarize_species(samples, *taxonomy)
    write_tsv(d / "table.tsv", cols, t)
    ep = layout.out(d, "empty_runs.tsv")
    if empty:
        write_tsv(ep, ["Run", "BioProject_derived", "Platform", "LibraryStrategy", "size_MB", "bases"], empty)
    elif ep.exists():
        ep.unlink()
    write_tsv(d / "samples.tsv", s_cols, samples)
    write_tsv(d / "species_summary.tsv", sp_cols, species)

    sheets = {"Summary": (sp_cols, species), "Samples": (s_cols, samples)}
    for c in CAT_SHEETS:
        sheets[c] = (s_cols, [r for r in samples if r["category_derived"] == c])
    sheets["Other"] = (s_cols, [r for r in samples if r["category_derived"] not in CAT_SHEETS])
    sheets["Runs"] = (cols, t)
    sheets["QC"] = qc_table(cols, t, d, manifest, rules)
    sheets["QC"][1].extend({"issue": "empty_run_bases0", "Run": r["Run"], "detail": r.get("BioProject_derived", "")}
                           for r in empty)
    q = [("taxon", name_of(a))] + [(k, manifest.get(k, "")) for k in ("mode", "taxid", "term", "date", "esearch_count",
                                                                     "experiments")]
    q += [("runs", len(t)), ("rules", json.dumps(rules, ensure_ascii=False)), ("table_date", today())]
    sheets["Query"] = (["key", "value"], [[k, "" if v is None else str(v)] for k, v in q])
    for name, (c, _r) in sheets.items():                 # keep empty sheets present with headers
        if not c:
            sheets[name] = (["(empty)"], [])
    path = write_report(report_dir(a) / f"{name_of(a)}_SRA_{today()}", sheets, a.report_format)[0]
    layout.out(d, "table.stamp.json").write_text(json.dumps({"sha1": fp, "xlsx": str(path), "date": today()}), encoding="utf-8")

    counts = Counter(r["category_derived"] for r in t)
    top = ", ".join(f"{c} {counts[c]}" for c in ordered_categories(counts)[:6])
    summary("04_table", [f"{len(t)} run / {len(samples)} 样本×类型 / {len(species)} 个 TaxID",
                         f"run 数: {top or '无'}", f"QC {len(sheets['QC'][1])} 条", f"-> {path}"])
    for line in empty_notice(empty, "样本表 / select / dist / 下载候选"):
        print("   " + line)
    return 0

