"""report: 从 table.tsv 出报告. 种类 brief | dist | result | genome.

  organise-sra report brief Polynoidae_sra --add BioProject,Platform   # 精简表: 科 属 种 数据类型 Run
  organise-sra report dist Polynoidae_sra                              # 科×属×种×数据类型 分布
  organise-sra report result temp/Nereididae --report-dir result       # 一张交付表
  organise-sra report genome --taxon Nereididae                        # 整理全基因组组装可用数据, 按物种
"""
from ...core.args import StrictParser, shared_options, subparser
from ...curate.reports import brief, dist, genome, result

KINDS = {"brief": brief, "dist": dist, "result": result, "genome": genome}
HELPS = {
    "brief": "精简表: 科 属 种 数据类型 Run", "dist": "科×属×种×数据类型 分布",
    "result": "一张交付表: family genus species category_derived Run Gb", "genome": "整理全基因组组装可用数据, 按物种",
}


def add_arguments(p):
    sub = p.add_subparsers(dest="kind", metavar="种类", parser_class=StrictParser)
    sub.required = True
    for k, mod in KINDS.items():
        mod.add_arguments(subparser(sub, k, HELPS[k], [shared_options()], description=mod.__doc__,
                                    usage=getattr(mod, "USAGE", None)))
