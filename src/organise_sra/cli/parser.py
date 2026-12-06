"""命令行解析: 全部子命令由这里的工厂建立, 严格解析 (无缩写, 不容忍多余参数), 公共选项位置无关.

解析失败或 -h 时不建任何文件; 日志在解析成功之后才打开 (见 cli/main.py).
"""
import importlib

from ..core.args import StrictParser, shared_options, subparser
from ..curate.pipeline import INVENTORY_STEPS

# 子命令 -> 模块 (相对 organise_sra); 顺序即帮助里的顺序
COMMANDS = [
    ("inventory", None), ("fetch", "catalog.runinfo_file"), ("lineage", "curate.reports.lineage"), ("genome", "curate.reports.genome"),
    ("runinfo", "catalog.runinfo"), ("annotate", "catalog.annotate"), ("taxonomy", "catalog.taxonomy_step"),
    ("table", "catalog.table"), ("select", "curate.select"), ("brief", "curate.reports.brief"), ("dist", "curate.reports.dist"),
    ("result", "curate.reports.result"), ("worms", "taxonomy.worms"), ("download", "cli.commands.download"),
    ("tools", "acquire.doctor"), ("doctor", "acquire.doctor"), ("config", "configcmd"), ("clean", "curate.clean"), ("taxa", "curate.taxa.command"),
]
HELPS = {
    "inventory": "盘点一个类群的 SRA: runinfo→annotate→taxonomy→table→select→brief→dist (不下载; --worms 时 taxonomy 后加 worms)",
    "fetch": "只取 RunInfo 写到一个文件, 不建项目目录、不写 run.log",
    "lineage": "给表/清单补物种名与门–种阶元",
    "genome": "整理全基因组组装可用数据, 按物种",
    "runinfo": "取 RunInfo", "annotate": "补实验标题与样本属性", "taxonomy": "补门–种阶元",
    "table": "生成 Excel 总表并判别数据类型", "select": "按条件挑选 run 写下载清单",
    "brief": "精简表: 科 属 种 数据类型 Run", "dist": "科×属×种×数据类型 分布",
    "result": "一张交付表: family genus species category_derived Run Gb", "worms": "按学名核对 WoRMS",
    "download": "下载 SRA 数据 (run / 项目 / 样本 / 清单), 零配置, 可断点续跑", "tools": "检查下载软件与可用方法",
    "doctor": "环境体检: 下载用到的外部工具 (路径 / 版本 / 可用性) 与配置回显",
    "config": "查看 / 修改用户级配置 config.json (默认参数与外部工具路径): path show init set unset reset",
    "clean": "删可再生的中间文件",
    "taxa": "Run / BioProject / TaxID -> TaxID -> 完整分类阶元 (本地 taxdump -> 缓存 -> NCBI)",
}


def command_module(name):
    path = dict(COMMANDS)[name]
    return importlib.import_module(f"organise_sra.{path}")


def add_inventory_arguments(p):
    p.add_argument("taxon_pos", nargs="?", metavar="TAXON", help="类群名, 如 Polynoidae (等同 --taxon)")
    for n in INVENTORY_STEPS:
        command_module(n).add_arguments(p)
    command_module("worms").add_arguments(p)      # --marine-only; --worms 由 brief / dist 登记 (worms 步骤仅在 --worms 时跑)
    p.add_argument("--clean", action="store_true", help="跑完后删可再生的中间文件")


GROUPS = [
    ("获取与建表", ["inventory", "fetch", "taxa", "worms", "lineage", "genome"]),
    ("表处理与筛选", ["brief", "dist", "result", "select"]),
    ("下载", ["download"]),
    ("配置与维护", ["config", "doctor", "clean"]),
]
LOW_LEVEL = ["runinfo", "annotate", "taxonomy", "table"]


def top_help(prog="organise-sra"):
    """顶层 -h: 按 4 组列命令, 最后一行是底层分步 (inventory 的各步骤, 可单独重跑)."""
    w = max(len(n) for _, names in GROUPS for n in names) + 2
    lines = [f"用法: {prog} <命令> [选项]   (<命令> -h 看各命令参数; -V 打印版本)", ""]
    for title, names in GROUPS:
        lines.append(title + ":")
        lines += [f"  {n:<{w}}{HELPS[n]}" for n in names]
        lines.append("")
    lines.append("底层分步: " + " ".join(LOW_LEVEL) + "  (inventory 的各步骤, 失败可单独重跑)")
    lines.append("公共选项: --no-log -q -v 放在命令前后都行; 选项一律不接受缩写")
    return "\n".join(lines) + "\n"


class TopParser(StrictParser):
    def format_help(self):
        return top_help(self.prog)


def build_parser():
    top = TopParser(prog="organise-sra", description=__doc__.split("\n")[0], parents=[shared_options()])
    top.add_argument("-V", "--version", action="store_true", help="打印版本")
    sub = top.add_subparsers(dest="cmd", metavar="命令", parser_class=StrictParser)
    for name, _ in COMMANDS:
        if name == "inventory":
            p = subparser(sub, name, HELPS[name], [shared_options()], skip_dupes=True)
            add_inventory_arguments(p)
            continue
        mod = command_module(name)
        p = subparser(sub, name, HELPS[name], [shared_options()], description=mod.__doc__,
                        usage=getattr(mod, "USAGE", None))
        mod.add_arguments(p)
    return top
