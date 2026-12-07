"""05 select: 按数据类型/平台/文库布局/数据量区间筛选, 每个物种 × 类型挑前 N 个样本, 输出可直接交给 kingfisher 的 run 清单 (本工具不下载).

用法:
  organise-sra select Annelida_sra                              # 默认 shallow_WGS,deep_WGS,bulk_RNA; PAIRED; 每物种×类型最大的 3 个样本
  organise-sra select Annelida_sra --type hifi --top 3          # 类型不分大小写, - 与 _ 等价; 标签自动取 hifi_top3
  organise-sra select Annelida_sra --type RNA --top 1           # RNA = bulk_RNA,scRNA,spatial_RNA,long_RNA
  organise-sra select Annelida_sra --project-policy fill        # 最优项目不足 N 个时由次优项目补齐
  organise-sra select Annelida_sra --sample-runs best --require-biosample
  organise-sra select Annelida_sra --worms                      # 物种按 WoRMS 有效种合并 (先 inventory --worms)
项目目录也可用 --name / -o 指定 (旧写法仍可用).
类型 = dist 的细分类 (HiFi/CLR/ONT/bulk_RNA/scRNA/spatial_RNA/long_RNA/RAD-seq/methylation/shallow_WGS/deep_WGS...);
别名 RNA, WGS, long-read 展开为多个类型; 旧值 RNA-Seq 已删除.
同一物种 × 类型的来源项目 (--project-policy): strict 锁定得分最高的一个 BioProject, 不足 N 个也不跨项目补 (默认);
fill 由次优项目补齐并标 fill_from_other_project; each 每个项目各取 N (旧行为, 配 --group-by).
项目得分 = (min(候选样本数, N), 入选样本总 Gb, 最新发布日期), 并列取 BioProject 号小者.
区间 (--min-gb/--max-gb, 闭区间) 先过滤: --per sample 看样本 total_Gb, --per run 看 bases/1e9.
纯 SRA 清单: --export-runs 清单.txt, 或 --export-runs - 输出到标准输出 (日志转标准错误), 可接 organise-sra download - / kingfisher / prefetch.
输入: table.tsv. 输出: lists/selected_<tag>.tsv, lists/run_list_<tag>.txt (没有选中的 run 时清单不写)
"""
import json
import sys

from ..core import layout
from ..core.args import parse_strict
from ..core.io.tsv import num, write_list, write_tsv
from ..core.paths import add_common, add_project_dir, data_dir, summary, table_path
from ..core.runlog import info
from ..taxonomy.wormsmap import add_worms_argument, load_worms, wants_worms
from . import exportruns
from .contract import load_table
from .excluded import exclusion_line
from .selection import add_selection_options, auto_tag, condition_text, params, run_ids, select_units


def add_arguments(p):
    add_project_dir(p)
    add_common(p)
    add_selection_options(p)
    exportruns.add_option(p)
    add_worms_argument(p)


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "select"))


def run(a):
    d = data_dir(a)
    p = params(a)
    try:
        p["exclude_internal"] = json.loads(layout.at(d, "manifest.json").read_text(encoding="utf-8")).get("scope") == "all"
    except (OSError, ValueError):
        p["exclude_internal"] = False             # --scope all 的项目: All Fields 不搜内部列 (download_path / *Hash / *_rule_derived)
    cols, table = load_table("select", table_path(a, d))
    cols, sel = select_units(table, cols, p, load_worms(d, a) if wants_worms(a) else None)
    tag = a.tag or ("default" if getattr(a, "cmd", None) == "inventory" else auto_tag(p))
    runs = run_ids(sel)
    write_tsv(layout.out(d, f"selected_{tag}.tsv"), cols, sel)
    out = layout.at(d, f"run_list_{tag}.txt")
    write_list(out, runs)
    exportruns.emit(a, runs)
    gb = sum(num(x.get("total_Gb")) for x in sel)
    unit = "样本" if p["per"] == "sample" else "run"
    cond = condition_text(p)
    info(cond)
    if getattr(a, "cmd", None) != "inventory":
        print("[select] " + exclusion_line(table, p), file=sys.stderr)    # 一行, 不落盘, 走 stderr 以免污染 --export-runs -
    summary("05_select", [cond, f"{len(sel)} 个{unit}, {len(runs)} run, 约 {gb:.1f} Gb", f"-> {out}",
                          f"下载: organise-sra download {d}" + (f" --tag {tag}" if tag != "default" else "")][:3 + (getattr(a, "cmd", None) != "download")])
    return 0
