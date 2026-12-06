"""organise-sra 命令行入口.

  organise-sra inventory --taxon Polynoidae          # 类群名: runinfo→annotate→taxonomy→table→select→brief→dist
  organise-sra inventory --runs list.txt             # SRR/ERR/DRR 列表
  organise-sra inventory --runinfo-file SraRunInfo.csv   # 网页导出的 RunInfo
  organise-sra fetch --taxon Polynoidae --out p.runinfo.tsv  # 只取 RunInfo 写到一个文件
  organise-sra brief Polynoidae_sra --add BioProject,Platform   # 精简表: 科 属 种 数据类型 Run (inventory 已自动生成)
  organise-sra dist Polynoidae_sra                       # 科×属×种×数据类型 分布 (样本数/run 数/Run)
  organise-sra result temp/Nereididae --report-dir result --worms   # one deliverable table
  organise-sra clean Polynoidae_sra                      # 删可再生的中间文件 (inventory --clean 跑完自动清)
  organise-sra worms Polynoidae_sra                      # 按学名核对 WoRMS 科/属/种, 标出与 NCBI 不一致
  organise-sra select Polynoidae_sra --type RNA --top 1   # 只换筛选条件 (tag 自动生成)
  organise-sra download Polynoidae_sra --type hifi --top 3   # 现场筛选再下载; 不给条件则下 run_list_default.txt
  organise-sra download --taxon Polynoidae --dry-run         # 无目录先盘点, 只预览 物种×BioProject×Run
  organise-sra download --runs list.txt      # 任意 run 列表 (也可 -r SRR.. / -p PRJNA..)
  organise-sra lineage samples.xlsx --column Run     # 给表/清单补物种名与门–种阶元
  organise-sra genome --taxon Nereididae                  # 整理全基因组组装可用数据 (HiFi/ONT/Hi-C/WGS/RNA), 按物种
  organise-sra taxa -r SRR123 -p PRJEB64071 --out t.tsv   # Run/项目/TaxID -> TaxID -> 完整阶元; taxa update-taxdump 更新本地 taxdump
  organise-sra doctor --conda-env kingfisher         # 检查下载软件与可用方法 (tools 是它的别名)
  organise-sra config show | set tools.kingfisher PATH | init --detect-tools   # 用户级默认配置与工具路径
  organise-sra <命令> -h                              # 各命令参数

inventory = runinfo annotate taxonomy table select brief dist (不下载); 每步只读上一步的 TSV、只写自己的,
失败的步骤修复后可单独重跑. download 单独运行, 调用 kingfisher get;
lineage = 只跑 runinfo+taxonomy, 把阶元写回用户自己的表.
选项一律不接受缩写; --no-log -q -v 放在命令前后都行.
"""
import argparse
import contextlib
import sys

from .. import __version__, source
from ..core import paths, runlog
from ..core.args import Config
from ..core.exceptions import OrganiseSraError, UsageError
from .parser import INVENTORY_STEPS, build_parser, command_module


def outdir_of(ns):
    """有项目目录的命令 (有 taxon 与 outdir 选项) 返回输出目录, 其余返回 None."""
    if hasattr(ns, "name") and hasattr(ns, "outdir"):
        return paths.outdir_of(ns)
    return None


def run_step(name, ns, out, argv=()):
    with runlog.Step(name, list(argv), out):
        return command_module(name).run(ns)


def main(argv=None):
    """命令行入口: 先完整解析 (失败/-h 不建任何文件), 再开日志、跑命令; 领域异常在这里转成退出码."""
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return _main(argv)
    except OrganiseSraError as e:
        print(e, file=sys.stderr)
        return e.exit_code
    except SystemExit as e:                  # argparse 的 -h
        return e.code if isinstance(e.code, int) else 1


def _main(argv):
    if not argv:
        print(__doc__)
        return 0
    ns = build_parser().parse_args(argv)
    if getattr(ns, "export_runs", None) == "-":                     # 纯清单走 stdout, 其余输出全部转 stderr
        ns.stdout_real = sys.stdout
        with contextlib.redirect_stdout(sys.stderr):
            return _run_ns(ns, argv)
    return _run_ns(ns, argv)


def _run_ns(ns, argv):
    if getattr(ns, "version", False):
        print(f"organise-sra {__version__}")
        return 0
    if not ns.cmd:
        print(__doc__)
        return 0
    if ns.cmd == "download" and getattr(ns, "list_types", False):   # 只打印预设: 不需要项目、不建目录、不写日志
        return command_module("download").run(ns)
    if getattr(ns, "taxon_pos", None):                              # inventory Polynoidae == inventory --taxon Polynoidae
        if getattr(ns, "taxon", None) and ns.taxon != ns.taxon_pos:
            raise UsageError(f"类群名给了两次且不同: {ns.taxon_pos} 与 --taxon {ns.taxon}")
        ns.taxon = ns.taxon_pos
    paths.check_target(ns)                                          # TARGET 不存在 / 类型不对: 不建任何文件
    cfg = Config.from_namespace(ns)
    if hasattr(ns, "run_identifiers") or hasattr(ns, "taxon"):      # 输入源参数先查, 出错时不建任何文件
        source.preflight(ns, need=ns.cmd in ("inventory", "runinfo", "fetch", "genome"))
    if ns.cmd == "download":                                         # 长读长选项的用法错误同样不建任何文件
        dl = command_module("download")
        dl.prepare(ns)
        dl.check_long_read(ns)
        rc = dl.ensure_inventory(ns)                                 # 表模式且还没盘点: 先 inventory
        if rc:
            return rc
    out = outdir_of(ns)
    if out is not None and not cfg.no_log:
        runlog.start(out, argv, __version__, cfg.verbose)
    paths.set_quiet(cfg.quiet)
    rc = 1
    try:
        rc = _dispatch(ns, out, argv)
        return rc
    except OrganiseSraError as e:
        rc = e.exit_code
        runlog.info(f"exit: {rc}: {e}")
        raise
    finally:
        paths.set_quiet(False)
        runlog.finish(rc)


def _dispatch(ns, out, argv):
    if ns.cmd != "inventory":
        return run_step(ns.cmd, ns, out, argv)
    for name in INVENTORY_STEPS:
        if name == "table" and getattr(ns, "worms", False):     # worms 读 taxonomy.tsv, 须先于 brief / dist
            rc = run_step("worms", ns, out, argv)
            if rc:
                print(f"[worms] 失败 (exit {rc}); 修复后可单独重跑: organise-sra worms -o {out}")
                return rc
        # select 的 --type 不属于 brief / dist: 给它们 ns 拷贝并清空 type (否则 inventory --type RNA 得到空 brief)
        sub = argparse.Namespace(**{**vars(ns), "type": None}) if name in ("brief", "dist") else ns
        rc = run_step(name, sub, out, argv)
        if rc:
            print(f"[{name}] 失败 (exit {rc}); 修复后可单独重跑: organise-sra {name} -o {out}")
            return rc
    if ns.clean:
        return run_step("clean", argparse.Namespace(**vars(ns), dry_run=False), out, argv)
    return 0
