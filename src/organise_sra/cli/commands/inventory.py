"""inventory: 盘点一个类群的 SRA (不下载). 步骤 runinfo→annotate→taxonomy→table→select→brief→dist, 每步只读上一步的 TSV。

  organise-sra inventory --taxon Polynoidae               # 全流程
  organise-sra inventory Polynoidae --worms               # 同上, taxonomy 后加 WoRMS 核对
  organise-sra inventory --only table -o Polynoidae_sra   # 只重跑指定步骤 (逗号分隔, 按流水线顺序执行)
  organise-sra inventory --from table -o Polynoidae_sra   # 从指定步骤跑到末尾
"""
from ...curate import pipeline


def add_arguments(p):
    p.add_argument("taxon_pos", nargs="?", metavar="TAXON", help="类群名, 如 Polynoidae (等同 --taxon)")
    for n in pipeline.INVENTORY_STEPS:
        pipeline.STEP[n].add_arguments(p)
    pipeline.STEP["worms"].add_arguments(p)      # --marine-only; --worms 由 brief / dist 登记 (worms 步骤仅在 --worms 时跑)
    g = p.add_argument_group("步骤选择 (默认全部)")
    g.add_argument("--only", metavar="STEP[,STEP]", help="只跑这些步骤: " + ",".join(pipeline.INVENTORY_STEPS))
    g.add_argument("--from", dest="from_step", metavar="STEP", help="从该步骤跑到末尾")
    p.add_argument("--clean", action="store_true", help="跑完后删可再生的中间文件")


def run(ns, out, argv):
    return pipeline.run_inventory(ns, out, argv)
