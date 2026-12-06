"""命令行解析底座: 严格解析器、公共选项、步骤间互调的 namespace_for / parse_strict (L0, 不依赖任何上层)."""
import argparse
from dataclasses import dataclass

from . import runlog
from .exceptions import UsageError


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
    proxy = g.add_mutually_exclusive_group()
    proxy.add_argument("--no-proxy", dest="proxy", action="store_const", const="direct", default=argparse.SUPPRESS,
                        help="忽略代理环境变量, 本进程直连")
    proxy.add_argument("--proxy", dest="proxy", metavar="URL", default=argparse.SUPPRESS,
                        help="代理策略: auto / env / http(s)://host:port")
    g.add_argument("--ipv4", dest="ipv4_only", action="store_true", default=argparse.SUPPRESS, help="网络请求仅使用 IPv4")
    g.add_argument("--debug", "--network-debug", action="store_true", default=argparse.SUPPRESS, help="输出脱敏网络与回退诊断到 stderr")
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
