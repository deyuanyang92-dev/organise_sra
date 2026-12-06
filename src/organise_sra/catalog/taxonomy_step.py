"""03 taxonomy: TaxID -> 门/纲/目/科/属/种 (NCBI Taxonomy, 不依赖 ete3 本地库).

用法: organise-sra inventory --only taxonomy --name <项目名> [--no-cache] [--taxdump DIR] [--taxonomy-source auto|local|remote]
输入: runinfo.tsv   输出: taxonomy.tsv (以 TaxID 为键, 8 列), lists/taxonomy_missing.txt (空则不写)
查询顺序见 taxa/lineage.py: 本地 taxdump (有才用) -> 缓存 <缓存目录>/taxa.sqlite (90 天) -> NCBI, 联网每 100 个一批, 批间并行.
"""
from ..core import layout
from ..core.args import parse_strict
from ..core.io.tsv import read_tsv, write_list, write_tsv
from ..core.paths import add_common, data_dir, summary
from ..ncbi.eutils import Eutils, EutilsError
from ..ncbi.options import identity
from ..ncbi.parse import RANKS, norm_taxid
from ..taxonomy.lineage import Resolver
from ..taxonomy.options import add_taxonomy_arguments


def add_arguments(p):
    add_common(p)
    add_taxonomy_arguments(p)


def main(argv, eutils=None):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "taxonomy"), eutils=eutils)


def run(a, eutils=None):
    eu = eutils or Eutils(*identity(a))
    d = data_dir(a)
    ids = []
    for r in read_tsv(d / "runinfo.tsv")[1]:
        x = norm_taxid(r.get("TaxID"))
        if x and x not in ids:
            ids.append(x)
    res = Resolver(a.taxonomy_source, a.taxdump, eu, use_cache=not a.no_cache)
    try:
        recs = res.lookup(ids)
    except EutilsError as e:
        print(f"[03_taxonomy] 失败: {e}")
        return 1
    cols = ["TaxID", "rank_derived", *RANKS]
    df = [{"TaxID": x, "rank_derived": r["rank"], **{k: r[k] for k in RANKS}}
          for x, r in recs.items() if r["status"] == "ok"]
    missing = [x for x in ids if recs[x]["status"] != "ok"]
    write_list(layout.at(d, "taxonomy_missing.txt"), missing)
    write_tsv(d / "taxonomy.tsv", cols, df)
    st = res.stats
    lines = [f"{len(df)}/{len(ids)} 个 TaxID 取到阶元; 科 {len({r['family'] for r in df} - {''})} 个, "
             f"种级 {sum(r['rank_derived'] == 'species' for r in df)} 个; 缓存命中 {st['cache']}, "
             f"联网 {st['ncbi']}" + (f", taxdump {st['taxdump']}" if st["taxdump"] else ""),
             f"-> {d / 'taxonomy.tsv'}"]
    if missing:
        lines.append(f"警告: {len(missing)} 个 TaxID 查不到, 见 lists/taxonomy_missing.txt")
    summary("03_taxonomy", lines)
    return 0
