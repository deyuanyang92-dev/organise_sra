"""clean: 删除可再生的中间文件, 留下增量更新要读的输入和最终结果.

用法: organise-sra clean <Taxon> [--dry-run]     (all 加 --clean 等价于跑完后执行)
删除: table.tsv samples.tsv species_summary.tsv table.stamp.json (重跑 table 即可再生成).
保留: runinfo.tsv sra_uids.txt manifest.json update_history.tsv annotate.tsv taxonomy.tsv (增量更新/重跑要读),
      以及全部最终结果 (xlsx, brief.tsv, dist.tsv, run_list_*.txt, selected_*.tsv, worms.tsv ...).
清理后 brief/dist/select 需先重跑 table.
"""
import argparse

from .paths import add_common, data_dir, summary

REMOVABLE = ["table.tsv", "samples.tsv", "species_summary.tsv", "table.stamp.json"]


def clean(d, dry=False):
    gone = [n for n in REMOVABLE if (d / n).exists()]
    if not dry:
        for n in gone:
            (d / n).unlink()
    return gone


def main(argv):
    p = argparse.ArgumentParser()
    add_common(p)
    p.add_argument("--dry-run", action="store_true")
    a, _ = p.parse_known_args(argv)
    gone = clean(data_dir(a), a.dry_run)
    summary("clean", [("将删除 " if a.dry_run else "已删除 ") + (", ".join(gone) or "无"),
                      "保留: runinfo/annotate/taxonomy/manifest/sra_uids/update_history 与最终结果"])
    return 0
