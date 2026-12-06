"""命令行解析: 全部子命令由这里的工厂建立, 严格解析 (无缩写, 不容忍多余参数), 公共选项位置无关.

解析失败或 -h 时不建任何文件; 日志在解析成功之后才打开 (见 cli/main.py).
"""
from ..core.args import StrictParser, shared_options, subparser
from .registry import COMMANDS, GROUPS, HELPS


def top_help(prog="organise-sra"):
    """顶层 -h: 按 4 组列 10 个命令."""
    w = max(len(n) for _, names in GROUPS for n in names) + 2
    lines = [f"用法: {prog} <命令> [选项]   (<命令> -h 看各命令参数; -V 打印版本)", ""]
    for title, names in GROUPS:
        lines.append(title + ":")
        lines += [f"  {n:<{w}}{HELPS[n]}" for n in names]
        lines.append("")
    lines.append("分步重跑: inventory --only STEP[,STEP] / --from STEP; 报告: report brief|dist|result|genome")
    lines.append("公共选项: --no-log -q -v 放在命令前后都行; 选项一律不接受缩写")
    return "\n".join(lines) + "\n"


class TopParser(StrictParser):
    def format_help(self):
        return top_help(self.prog)


def build_parser():
    top = TopParser(prog="organise-sra", description=__doc__.split("\n")[0], parents=[shared_options()])
    top.add_argument("-V", "--version", action="store_true", help="打印版本")
    sub = top.add_subparsers(dest="cmd", metavar="命令", parser_class=StrictParser)
    for name, mod in COMMANDS:
        extra = {"skip_dupes": True} if name == "inventory" else {}      # inventory 把各步骤的选项并起来
        p = subparser(sub, name, HELPS[name], [shared_options()], description=mod.__doc__,
                      usage=getattr(mod, "USAGE", None), **extra)
        mod.add_arguments(p)
    return top
