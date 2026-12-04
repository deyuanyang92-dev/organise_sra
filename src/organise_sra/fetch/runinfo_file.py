"""fetch: 只取 RunInfo 写到指定文件, 不建项目目录, 不写 run.log.

  organise-sra fetch Polynoidae --out polynoidae.runinfo.tsv
  organise-sra fetch 我的项目 --runs list.txt --out x.csv --format csv
"""
import argparse
import shutil
import tempfile
from pathlib import Path

from ..cli.parser import parse_strict
from ..io.tsv import read_tsv
from ..paths import add_ncbi
from ..steps import runinfo

USAGE = "organise-sra fetch [选项] taxon   (必须给 --out 结果文件; 全部选项见下)"


def add_arguments(p):
    add_ncbi(p)
    p.add_argument("--taxid", help="NCBI TaxID (不给则按类群名解析)")
    p.add_argument("--query", help="附加的 Entrez 检索式, 与类群用 AND 连接")
    p.add_argument("--runs", help="run 列表; 或 TSV/CSV/xlsx 表, 配合 --column")
    p.add_argument("--column", help="--runs 为表格时, run 号所在列 (列名或 1 起列号)")
    p.add_argument("--sheet", help="--runs 为 xlsx 时的工作表名 [第一个]")
    p.add_argument("--max-experiments", type=int, default=200000, help="experiment 数超过此值时停止 [200000]")
    p.add_argument("--out", metavar="FILE", required=True, help="结果文件")
    p.add_argument("--format", choices=["tsv", "csv"], default="tsv", help="结果格式 [tsv]")
    p.add_argument("--state-dir", metavar="DIR", help="增量缓存目录; 不给则用临时目录 (用完即删)")


def main(argv, eutils=None):
    return run(parse_strict(argv, add_arguments, "fetch"), eutils=eutils)


def run(a, eutils=None):
    tmp = None if a.state_dir else tempfile.mkdtemp(prefix="osra_fetch_")
    st = Path(a.state_dir or tmp)
    ns = argparse.Namespace(**{**vars(a), "outdir": str(st), "report_dir": None, "runinfo_file": None,
                               "full": False, "full_days": 30})   # fetch 自己没有这些选项, 给步骤的默认值
    try:
        rc = runinfo.run(ns, eutils=eutils)
        src = st / "runinfo.tsv"
        if not src.exists():
            return rc or 1
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        if a.format == "tsv":
            shutil.copyfile(src, out)
        else:
            import csv
            cols, rows = read_tsv(src)
            with open(out, "w", encoding="utf-8", newline="") as h:
                w = csv.writer(h)
                w.writerow(cols)
                w.writerows([[r.get(c, "") for c in cols] for r in rows])
        print(f"[fetch] -> {out}")
        return rc
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
