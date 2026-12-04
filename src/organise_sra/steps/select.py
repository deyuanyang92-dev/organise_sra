"""05 select: 按数据类型/平台/文库布局筛选, 输出可直接交给 kingfisher 的 run 清单 (本工具不下载).

用法:
  organise-sra select --name <项目名>                              # 默认 shallow_WGS,deep_WGS,RNA-Seq; PAIRED; 每组前 3
  organise-sra select --name <项目名> --type RNA-Seq --top 1 --tag rna
  organise-sra select --name <项目名> --platform ILLUMINA,DNBSEQ --layout ALL
  organise-sra select --name <项目名> --per run                        # 旧脚本行为: 按 run 取前 N
分组 = TaxID × BioProject × 数据类型, 按数据量从大到小取 --top 个样本, 并带上样本的全部 run.
输出: lists/selected_<tag>.tsv, lists/run_list_<tag>.txt (没有选中的 run 时清单不写)
"""

from .. import layout
from ..classify import select_samples
from ..cli.parser import parse_strict
from ..io.tsv import num, read_tsv, write_list, write_tsv
from ..paths import add_common, data_dir, name_of, summary

DEFAULT_TYPES = "shallow_WGS,deep_WGS,RNA-Seq"


def add_arguments(p):
    add_common(p)
    p.add_argument("--type", help="只要这些数据类型 (逗号分隔); select 默认 shallow_WGS,deep_WGS,RNA-Seq, "
                   "brief/result 默认全部")
    p.add_argument("--platform", help="只要这些测序平台 (逗号分隔, 如 ILLUMINA,DNBSEQ)")
    p.add_argument("--layout", default="PAIRED", choices=["PAIRED", "SINGLE", "ALL"], help="文库布局 [PAIRED]")
    p.add_argument("--top", type=int, default=3, help="每组取前 N 个样本 (--per run 时为 run) [3]")
    p.add_argument("--per", default="sample", choices=["sample", "run"], help="按样本还是按 run 取前 N [sample]")
    p.add_argument("--tag", default="default", help="输出文件名标签: selected_<tag>.tsv, run_list_<tag>.txt [default]")


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "select"))


def run(a):
    d = data_dir(a)
    types = [x.strip() for x in (a.type or DEFAULT_TYPES).split(",") if x.strip()]
    plats = [x.strip() for x in a.platform.split(",")] if a.platform else None
    if a.per == "run":
        cols, table = read_tsv(d / "table.tsv")
        cols = cols + [c for c in ("total_Gb", "runs") if c not in cols]
        sel = select_samples(None, types, plats, a.layout, a.top, per="run", runs=table)
    else:
        cols, samples = read_tsv(d / "samples.tsv")
        sel = select_samples(samples, types, plats, a.layout, a.top)
    runs, seen = [], set()
    for x in sel:
        for r in str(x.get("runs", "")).split(";"):
            if r and r not in seen:
                seen.add(r)
                runs.append(r)
    write_tsv(layout.out(d, f"selected_{a.tag}.tsv"), cols, sel)
    out = layout.at(d, f"run_list_{a.tag}.txt")
    write_list(out, runs)
    gb = sum(num(x.get("total_Gb")) for x in sel)
    summary("05_select", [f"{a.type or DEFAULT_TYPES} | {a.layout} | 每组前 {a.top} 个{'样本' if a.per == 'sample' else ' run'}",
                          f"{len(sel)} 个{'样本' if a.per == 'sample' else ' run'}, {len(runs)} run, 约 {gb:.1f} Gb",
                          f"-> {out}",
                          f"下载: organise-sra download --name {name_of(a)}" + (f" --tag {a.tag}" if a.tag != "default" else "")])
    return 0

