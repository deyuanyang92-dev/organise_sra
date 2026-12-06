"""lineage: taxa --table 的别名 (位置参数给表), 契约不变: 原表全部列 + 新列, 输出 <文件名>_lineage.{tsv,xlsx}.

用法:
  organise-sra lineage sra_list.txt                       # 一行一个 SRR/ERR/DRR
  organise-sra lineage samples.xlsx --column Run          # 任意 TSV/CSV/xlsx 的一列 (列名或 1 起列号)
  organise-sra lineage samples.tsv                        # 不给 --column: 自动取 run 号最多的列
  organise-sra lineage samples.xlsx --sheet Sheet2 -o out_dir
  organise-sra lineage samples.tsv --with-metadata        # 另跑 annotate + table, 得到完整元数据与 Excel 总表
等价于 organise-sra taxa --table <表> ...; 实现见 taxa/table_mode.py.
"""
from ...core.args import parse_strict
from ...core.paths import add_ncbi
from ..taxa import table_mode


def add_arguments(p):
    p.add_argument("table", help="SRR 清单或 TSV/CSV/xlsx 表")
    p.add_argument("--column", help="run 号所在列: 列名或 1 起列号 [自动识别]")
    p.add_argument("--sheet", help="xlsx 工作表名 [第一个]")
    p.add_argument("-o", "--outdir", help="输出目录 [./<文件名>_sra]")
    p.add_argument("--with-metadata", action="store_true", help="另跑 annotate/table, 得到样本属性与 Excel 总表")
    add_ncbi(p)


def main(argv, eutils=None):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "lineage"), eutils=eutils)


def run(a, eutils=None):
    return table_mode.run(a, eutils=eutils)
