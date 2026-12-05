"""05 select: 按数据类型/平台/文库布局/数据量区间筛选, 分组限流后输出可直接交给 kingfisher 的 run 清单 (本工具不下载).

用法:
  organise-sra select --name <项目名>                      # 默认 shallow_WGS,deep_WGS,bulk_RNA; PAIRED; 每组最大的 3 个样本
  organise-sra select --name <项目名> --type RNA --top 1 --tag rna       # RNA = bulk_RNA,scRNA,spatial_RNA,long_RNA
  organise-sra select --name <项目名> --min-gb 1 --max-gb 30 --order random --seed 7
  organise-sra select --name <项目名> --group-by species --max-per-project 1   # 同物种跨项目只取一个项目一份
  organise-sra select --name <项目名> --per run                # 按 run 取前 N
类型 = dist 的细分类 (HiFi/CLR/ONT/bulk_RNA/scRNA/spatial_RNA/long_RNA/RAD-seq/methylation/shallow_WGS/deep_WGS...);
别名 RNA, WGS 展开为多个类型; 旧值 RNA-Seq 已删除.
分组 (--group-by) 默认 TaxID x BioProject x 类型; 组内按 --order 取 --top 个, 区间 (--min-gb/--max-gb, 闭区间) 先过滤.
--per sample 按样本 total_Gb 过滤, --per run 按单个 run 的 bases/1e9.
输入: table.tsv. 输出: lists/selected_<tag>.tsv, lists/run_list_<tag>.txt (没有选中的 run 时清单不写)
"""
import random

from .. import layout
from ..classify import GROUP_BYS, ORDERS, TYPE_ALIASES, expand_types, select_samples
from ..cli.parser import parse_strict
from ..exceptions import UsageError
from ..io.tsv import num, read_tsv, write_list, write_tsv
from ..paths import add_common, data_dir, name_of, summary
from ..runlog import info

DEFAULT_TYPES = "shallow_WGS,deep_WGS,bulk_RNA"
ALIASES_HELP = "; ".join(f"{k}={','.join(v)}" for k, v in TYPE_ALIASES.items())


def add_arguments(p):
    add_common(p)
    p.add_argument("--type", help=f"只要这些数据类型 (逗号分隔, dist 细分类); 别名 {ALIASES_HELP}; "
                   f"select 默认 {DEFAULT_TYPES}, brief/result 默认全部. 未知类型报错")
    p.add_argument("--platform", help="只要这些测序平台 (逗号分隔, 如 ILLUMINA,DNBSEQ)")
    p.add_argument("--layout", default="PAIRED", choices=["PAIRED", "SINGLE", "ALL"], help="文库布局 [PAIRED]")
    p.add_argument("--top", type=int, default=3, help="每组取前 N 个样本 (--per run 时为 run) [3]")
    p.add_argument("--per", default="sample", choices=["sample", "run"], help="按样本还是按 run 取前 N [sample]")
    p.add_argument("--min-gb", type=float, help="数据量下限 Gb (闭区间; --per sample 看样本 total_Gb, --per run 看 bases/1e9) [不限]")
    p.add_argument("--max-gb", type=float, help="数据量上限 Gb (闭区间) [不限]")
    p.add_argument("--order", default="largest", choices=ORDERS,
                   help="组内取样顺序: largest 最大优先, smallest 最小优先, random 随机, newest 按 ReleaseDate 新到旧, "
                        "first 表中原顺序 [largest]")
    p.add_argument("--seed", type=int, help="--order random 的随机种子; 不给则自动生成并打印")
    p.add_argument("--group-by", default="species-project", choices=GROUP_BYS,
                   help="分组: species-project = TaxID x BioProject x 类型; species = TaxID x 类型; project = BioProject x 类型 "
                        "[species-project]")
    p.add_argument("--max-per-project", type=int,
                   help="仅 --group-by species: 组内单个 BioProject 最多入选几个 [不限]")
    p.add_argument("--tag", default="default", help="输出文件名标签: selected_<tag>.tsv, run_list_<tag>.txt [default]")


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "select"))


def run(a):
    d = data_dir(a)
    try:
        types = expand_types(a.type or DEFAULT_TYPES)
    except ValueError as e:
        raise UsageError(str(e)) from None
    if a.max_per_project is not None and a.group_by != "species":
        raise UsageError("--max-per-project 只能与 --group-by species 一起用")
    if a.min_gb is not None and a.max_gb is not None and a.min_gb > a.max_gb:
        raise UsageError(f"--min-gb {a.min_gb} 大于 --max-gb {a.max_gb}")
    seed = a.seed
    if a.order == "random" and seed is None:
        seed = random.SystemRandom().randrange(2 ** 31)
    plats = [x.strip() for x in a.platform.split(",")] if a.platform else None
    cols, table = read_tsv(d / "table.tsv")
    cols, sel = select_samples(table, cols, types, plats, a.layout, a.top, per=a.per, order=a.order, seed=seed,
                               group_by=a.group_by, max_per_project=a.max_per_project, min_gb=a.min_gb, max_gb=a.max_gb)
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
    unit = "样本" if a.per == "sample" else "run"
    rng = f"{'' if a.min_gb is None else a.min_gb}~{'' if a.max_gb is None else a.max_gb} Gb"
    cond = (f"类型 {','.join(types)} | {a.layout} | 每组前 {a.top} 个{unit} | 区间 {rng} | order {a.order}"
            + (f" seed {seed}" if a.order == "random" else "") + f" | group-by {a.group_by}"
            + (f" max-per-project {a.max_per_project}" if a.max_per_project else ""))
    info(cond)
    summary("05_select", [cond, f"{len(sel)} 个{unit}, {len(runs)} run, 约 {gb:.1f} Gb", f"-> {out}",
                          f"下载: organise-sra download --name {name_of(a)}" + (f" --tag {a.tag}" if a.tag != "default" else "")])
    return 0
