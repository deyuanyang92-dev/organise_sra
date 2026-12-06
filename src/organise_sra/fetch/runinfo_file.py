"""fetch: 只取 RunInfo 写到指定文件, 不建项目目录, 不写 run.log.

  organise-sra fetch --taxon Polynoidae --out polynoidae.runinfo.tsv
  organise-sra fetch --runs list.txt --out x.csv --format csv
"""
import argparse
import contextlib
import csv
import shutil
import sys
import tempfile
from pathlib import Path

from ..core.args import parse_strict
from ..core.io.tsv import read_tsv
from ..core.paths import add_name, add_ncbi, name_of
from ..source import add_file_argument, add_list_arguments, add_taxon_arguments
from ..steps import runinfo

USAGE = "organise-sra fetch (--taxon 类群 | --runinfo-file 文件 | --runs 清单 | -r 号 | -p 项目) [--out 结果文件] [选项]"


def add_arguments(p):
    add_name(p)
    add_ncbi(p)
    add_taxon_arguments(p)
    add_file_argument(p)
    add_list_arguments(p)
    p.add_argument("--max-experiments", type=int, default=200000, help="experiment 数超过此值时停止 [200000]")
    p.add_argument("--out", metavar="FILE", help="结果文件; - 为标准输出 [./<name>_runinfo.tsv]")
    p.add_argument("--format", choices=["tsv", "csv"], default="tsv", help="结果格式 [tsv]")
    p.add_argument("--state-dir", metavar="DIR", help="增量缓存目录; 不给则用临时目录 (用完即删)")


def _write_csv(src, h):
    cols, rows = read_tsv(src)
    w = csv.writer(h)
    w.writerow(cols)
    w.writerows([[r.get(c, "") for c in cols] for r in rows])


def main(argv, eutils=None):
    return run(parse_strict(argv, add_arguments, "fetch"), eutils=eutils)


def run(a, eutils=None):
    tmp = None if a.state_dir else tempfile.mkdtemp(prefix="osra_fetch_")
    st = Path(a.state_dir or tmp)
    ns = argparse.Namespace(**{**vars(a), "outdir": str(st), "report_dir": None, "full": False, "full_days": 30})   # fetch 自己没有这些选项, 给步骤的默认值
    to_stdout = a.out == "-"
    try:
        # stdout 模式: 步骤的进度摘要改走 stderr, 标准输出只留数据
        with contextlib.redirect_stdout(sys.stderr) if to_stdout else contextlib.nullcontext():
            rc = runinfo.run(ns, eutils=eutils)
        src = st / "runinfo.tsv"
        if not src.exists():
            return rc or 1
        if to_stdout:
            if a.format == "tsv":
                sys.stdout.write(src.read_text(encoding="utf-8"))
            else:
                _write_csv(src, sys.stdout)
            return rc
        out = Path(a.out or f"{name_of(a)}_runinfo.tsv")
        out.parent.mkdir(parents=True, exist_ok=True)
        if a.format == "tsv":
            shutil.copyfile(src, out)
        else:
            with open(out, "w", encoding="utf-8", newline="") as h:
                _write_csv(src, h)
        print(f"[fetch] -> {out}")
        return rc
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
