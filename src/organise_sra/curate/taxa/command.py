"""taxa: Run / BioProject / TaxID -> TaxID -> 分类阶元, 输出一张标准 TSV (不建项目目录、不写 run.log).

  organise-sra taxa -r SRR123 ERR456                       # run -> TaxID (ENA 优先) -> 阶元
  organise-sra taxa -p PRJEB64071 --out p.tsv              # 项目展开成 run, 每个 run 一行
  organise-sra taxa --taxids 6340 46594 --out -            # 直接查 TaxID, 输出到标准输出
  organise-sra taxa --runs list.txt --taxdump /data/taxdump --taxonomy-source local
  organise-sra taxa update-taxdump                         # 下载官方最新 taxdump, 重建 SQLite 索引

输出列: input input_type run bioproject taxid_source TaxID_input TaxID merged_note status ScientificName rank domain
kingdom phylum class order family genus species genetic_code mito_genetic_code lineage_source.
status: ok | deleted (taxdump 记录已删除) | not_found | no_taxid (输入号查不到 TaxID).
"""
import contextlib
import csv
import sys
from pathlib import Path

from ...catalog import source
from ...core.args import parse_strict
from ...core.exceptions import DataError, UsageError
from ...core.io.tsv import write_tsv
from ...core.paths import add_ncbi
from ...ncbi.eutils import Eutils
from ...ncbi.options import identity
from ...taxonomy import dump
from ...taxonomy.lineage import FIELDS, Resolver
from ...taxonomy.options import add_taxonomy_arguments
from . import inputs, table_mode

USAGE = "organise-sra taxa (-r run号 | -p 项目号 | --runs 清单 | --taxids ID... | --taxid-file 文件) [--out 文件] [选项]\n" \
        "       organise-sra taxa update-taxdump"
COLUMNS = ["input", "input_type", "run", "bioproject", "taxid_source", *FIELDS]


def add_arguments(p):
    p.add_argument("action", nargs="?", choices=["update-taxdump"],
                   help="update-taxdump: 下载官方最新 taxdump 到缓存目录并重建 SQLite 索引")
    source.add_list_arguments(p)
    g = p.add_argument_group("输入: TaxID")
    g.add_argument("--taxids", nargs="+", help="直接给 TaxID (可与 -r/-p/--runs 叠加)")
    g.add_argument("--taxid-file", help="TaxID 清单文件, 一行一个 (取每行第一列, 支持 # 注释)")
    p.add_argument("--taxid-source", choices=list(inputs.SOURCES), default="auto",
                   help="Run/项目 -> TaxID 的来源: auto = ENA 优先, 查不到回退 NCBI; ena; ncbi [auto]")
    add_taxonomy_arguments(p)
    g = p.add_argument_group("输入: 用户的表 (--table; 保留原表全部列, 输出 <文件名>_lineage.{tsv,xlsx}; lineage 命令是它的别名)")
    g.add_argument("--table", metavar="FILE", help="SRR 清单或 TSV/CSV/xlsx 表; run 号列用 --column / --sheet 指定")
    g.add_argument("-o", "--outdir", help="--table 的输出目录 [./<文件名>_sra]")
    g.add_argument("--with-metadata", action="store_true", help="--table: 另跑 annotate/table, 得到样本属性与 Excel 总表")
    p.add_argument("--out", metavar="FILE", help="结果 TSV; - 为标准输出 [./taxa.tsv]")
    add_ncbi(p)


def main(argv, eutils=None):
    return run(parse_strict(argv, add_arguments, "taxa"), eutils=eutils)


def _taxids(a):
    ids = list(a.taxids or [])
    if a.taxid_file:
        f = Path(a.taxid_file)
        if not f.exists():
            raise DataError(f"找不到 TaxID 清单 {f}")
        for line in f.read_text(encoding="utf-8").splitlines():
            t = line.split("#")[0].split()
            if t:
                ids.append(t[0])
    bad = [x for x in ids if not x.strip().isdigit()]
    if bad:
        raise UsageError(f"{len(bad)} 个 TaxID 不是纯数字: " + " ".join(bad[:10]))
    return list(dict.fromkeys(x.strip() for x in ids))


def run(a, eutils=None):
    if a.action == "update-taxdump":
        p = dump.update_taxdump()
        print(f"[taxa] taxdump 已更新, 索引 {p}")
        return 0
    if a.table:
        if a.runs or a.run_identifiers or a.bioprojects or a.taxids or a.taxid_file:
            raise UsageError("--table 不能与 -r / -p / --runs / --taxids / --taxid-file 合用")
        return table_mode.run(a, eutils=eutils)
    ids = source.read_inputs(a)
    taxids = _taxids(a)
    if not (ids.runs or ids.projects or taxids):
        raise UsageError("没有输入: 请给 -r、-p、--runs、--taxids 或 --taxid-file 之一 (或子命令 update-taxdump)")
    to_stdout = a.out == "-"
    with contextlib.redirect_stdout(sys.stderr) if to_stdout else contextlib.nullcontext():
        eu = eutils or Eutils(*identity(a))
        rows = inputs.resolve_inputs(eu, ids, taxids, a.taxid_source, a.max_runs)
        res = Resolver(a.taxonomy_source, a.taxdump, eu, use_cache=not a.no_cache)
        recs = res.lookup([r["TaxID_input"] for r in rows if r["TaxID_input"]])
    out_rows = []
    for r in rows:
        rec = recs.get(r["TaxID_input"]) if r["TaxID_input"] else None
        out_rows.append({**(rec or dict.fromkeys(FIELDS, "")), **r, **({} if rec else {"status": "no_taxid"})})
    if to_stdout:
        w = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows([[r.get(c, "") for c in COLUMNS] for r in out_rows])
    else:
        out = Path(a.out or "taxa.tsv")
        out.parent.mkdir(parents=True, exist_ok=True)
        write_tsv(out, COLUMNS, out_rows)
    st, n = res.stats, len(out_rows)
    bad = sum(r["status"] != "ok" for r in out_rows)
    msg = (f"[taxa] {n} 行, {n - bad} 行取到阶元; taxdump {st['taxdump']}, 缓存 {st['cache']}, 联网 {st['ncbi']}"
           + (f"; {bad} 行未取到 (deleted {st['deleted']}, not_found {st['not_found']}, "
              f"no_taxid {sum(r['status'] == 'no_taxid' for r in out_rows)})" if bad else ""))
    print(msg, file=sys.stderr if to_stdout else sys.stdout)
    if not to_stdout:
        print(f"   -> {Path(a.out or 'taxa.tsv')}")
    return 0 if n > bad else 1
