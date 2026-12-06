"""命令行解析: 全部子命令由这里的工厂建立, 严格解析 (无缩写, 不容忍多余参数), 公共选项位置无关.

解析失败或 -h 时不建任何文件; 日志在解析成功之后才打开 (见 cli/main.py).
"""
import argparse
import importlib
from dataclasses import dataclass

from .. import runlog
from ..exceptions import UsageError

# 子命令 -> 模块 (相对 organise_sra); 顺序即帮助里的顺序
COMMANDS = [
    ("inventory", None), ("fetch", "fetch.runinfo_file"), ("lineage", "reports.lineage"), ("genome", "reports.genome"),
    ("runinfo", "steps.runinfo"), ("annotate", "steps.annotate"), ("taxonomy", "steps.taxonomy"),
    ("table", "steps.table"), ("select", "steps.select"), ("brief", "reports.brief"), ("dist", "reports.dist"),
    ("result", "reports.result"), ("worms", "reports.worms"), ("download", "fetch.download"),
    ("tools", "fetch.doctor"), ("doctor", "fetch.doctor"), ("config", "configcmd"), ("clean", "clean"), ("taxa", "taxa.command"),
]
INVENTORY_STEPS = ["runinfo", "annotate", "taxonomy", "table", "select", "brief", "dist"]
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


class StrictParser(argparse.ArgumentParser):
    """错误抛 UsageError (退出码 2), 不直接 sys.exit; 缩写一律无效."""

    def __init__(self, *args, **kw):
        kw["allow_abbrev"] = False
        self._skip_dupes = kw.pop("skip_dupes", False)
        self._seen = set()
        super().__init__(*args, **kw)

    def error(self, message):
        raise UsageError(f"{self.prog}: error: {message}\n(用 {self.prog} -h 查看用法)")

    def add_argument(self, *names, **kw):
        if self._skip_dupes:               # inventory 把各步骤的选项并起来: 同名只登记一次
            if names == ("project_dir",):   # 项目目录位置参数只属于后续命令; inventory 的位置参数是类群名
                return None
            if any(n in self._seen for n in names):
                return None
            self._seen.update(names)
        act = super().add_argument(*names, **kw)
        for n in act.option_strings:        # run.log 靠它从 argv 找出用户显式传入的选项
            runlog.OPTION_DEST[n] = act.dest
        return act


def shared_options():
    """公共选项: 默认值 SUPPRESS, 放在子命令前后都生效; 缺省值由 Config.from_namespace 补."""
    p = argparse.ArgumentParser(add_help=False)
    g = p.add_argument_group("通用")
    g.add_argument("--no-log", action="store_true", default=argparse.SUPPRESS, help="不写 run.log")
    g.add_argument("-q", "--quiet", action="store_true", default=argparse.SUPPRESS, help="不打印每步的终端摘要")
    g.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS,
                   help="把 run.log 的记录同时打到 stderr")
    return p


@dataclass
class Config:
    no_log: bool = False
    quiet: bool = False
    verbose: bool = False

    @classmethod
    def from_namespace(cls, ns):
        return cls(**{k: getattr(ns, k) for k in ("no_log", "quiet", "verbose") if hasattr(ns, k)})


def subparser(sub, name, help, parents=(), **kw):
    """唯一调用 add_parser 的地方."""
    return sub.add_parser(name, help=help, parents=list(parents), allow_abbrev=False,
                          formatter_class=argparse.RawDescriptionHelpFormatter, **kw)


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


def namespace_for(add_arguments, step, **given):
    """不经 argparse 解析: 取该步骤各选项的缺省值, 再用 given 覆盖 (步骤间互相调用用). 缺省值是字符串且选项有 type 时同样转换."""
    p = StrictParser(prog=f"organise-sra {step}")
    add_arguments(p)
    ns = {}
    for act in p._actions:
        if act.dest in ("help", argparse.SUPPRESS) or act.default is argparse.SUPPRESS:
            continue
        v = act.default
        if isinstance(v, str) and act.type is not None:
            v = act.type(v)
        ns[act.dest] = v
    ns.update({k: v for k, v in given.items() if k in ns})
    return argparse.Namespace(**ns)


def parse_strict(argv, add_arguments, name, **kw):
    """单个步骤独立解析 (测试 / 脚本直接调 mod.main(argv) 用), 同样严格."""
    p = StrictParser(prog=f"organise-sra {name}", **kw)
    add_arguments(p)
    return p.parse_args(list(argv))
