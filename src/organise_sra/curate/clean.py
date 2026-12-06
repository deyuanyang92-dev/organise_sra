"""clean: 删除可再生的中间文件, 留下增量更新要读的输入和最终结果.

用法: organise-sra clean --name <项目名> [--dry-run]
删除: table.tsv samples.tsv species_summary.tsv state/table.stamp.json (重跑 table 即可再生成).
保留: runinfo.tsv annotate.tsv taxonomy.tsv 与 state/ 下的 sra_uids.txt manifest.json update_history.tsv (增量更新/重跑要读),
      以及全部最终结果 (reports/, brief.tsv, dist.tsv, lists/, worms.tsv ...).
清理后 brief/dist/select 需先重跑 table.
"""

from ..core import layout
from ..core.args import parse_strict
from ..core.paths import add_common, add_project_dir, data_dir, summary

REMOVABLE = ["table.tsv", "samples.tsv", "species_summary.tsv", "table.stamp.json"]


def clean(d, dry=False):
    gone = [n for n in REMOVABLE if layout.at(d, n).exists()]
    if not dry:
        for n in gone:
            layout.at(d, n).unlink()
    return gone


def add_arguments(p):
    add_project_dir(p)
    add_common(p)
    p.add_argument("--dry-run", action="store_true", help="只列出要删的文件, 不删")


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "clean"))


def run(a):
    gone = clean(data_dir(a), a.dry_run)
    summary("clean", [("将删除 " if a.dry_run else "已删除 ") + (", ".join(gone) or "无"),
                      "保留: runinfo/annotate/taxonomy/manifest/sra_uids/update_history 与最终结果"])
    return 0
