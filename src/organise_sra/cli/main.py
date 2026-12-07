"""organise-sra 命令行入口 (11 个命令).

  organise-sra inventory --taxon Polynoidae          # 类群名: runinfo→annotate→taxonomy→table→select→brief→dist
  organise-sra inventory --runs list.txt             # SRR/ERR/DRR 列表
  organise-sra inventory --runinfo-file SraRunInfo.csv   # 网页导出的 RunInfo
  organise-sra inventory -o Polynoidae_sra --only table  # 只重跑某步 (--from table 从该步跑到末尾)
  organise-sra fetch --taxon Polynoidae --out p.runinfo.tsv  # 只取 RunInfo 写到一个文件
  organise-sra stats Polynoidae                        # 类群名: 现取 RunInfo, 粗口径统计 (项目目录 / table.tsv 为精口径)
  organise-sra select Polynoidae_sra --type RNA --top 1   # 只换筛选条件 (tag 自动生成)
  organise-sra report brief Polynoidae_sra --add BioProject,Platform   # 精简表: 科 属 种 数据类型 Run
  organise-sra report dist Polynoidae_sra                # 科×属×种×数据类型 分布
  organise-sra report result temp/Nereididae --report-dir result --worms   # one deliverable table
  organise-sra report genome --taxon Nereididae          # 整理全基因组组装可用数据, 按物种
  organise-sra download Polynoidae_sra --type hifi --top 3   # 现场筛选再下载; 不给条件则下 run_list_default.txt
  organise-sra download --taxon Polynoidae --dry-run         # 无目录先盘点, 只预览 物种×BioProject×Run
  organise-sra download --runs list.txt      # 任意 run 列表 (也可 -r SRR.. / -p PRJNA..)
  organise-sra taxa -r SRR123 -p PRJEB64071 --out t.tsv   # Run/项目/TaxID -> TaxID -> 完整阶元
  organise-sra taxa --table samples.xlsx --column Run     # 给用户的表补物种名与门–种阶元
  organise-sra worms Polynoidae_sra                      # 按学名核对 WoRMS 科/属/种, 标出与 NCBI 不一致
  organise-sra doctor --conda-env kingfisher         # 检查下载软件与可用方法
  organise-sra config show | set tools.kingfisher PATH | init --detect-tools   # 用户级默认配置与工具路径
  organise-sra clean Polynoidae_sra                      # 删可再生的中间文件 (inventory --clean 跑完自动清)
  organise-sra <命令> -h                              # 各命令参数

0.x 的命令 runinfo annotate taxonomy table brief dist result genome lineage tools 已移除, 输入会提示新写法 (退出码 2).
选项一律不接受缩写; --no-log -q -v 放在命令前后都行.
"""
import contextlib
import sys

from .. import __version__
from ..acquire import envprobe, tablemode
from ..catalog import source
from ..core import config as config_file
from ..core import debug, network, paths, progress, runlog
from ..core.args import Config
from ..core.exceptions import DataError, OrganiseSraError, UsageError
from ..curate import pipeline
from .commands import report
from .parser import build_parser
from .registry import MODULES, old_name_hint


def outdir_of(ns):
    """有项目目录的命令 (有 taxon 与 outdir 选项) 返回输出目录, 其余返回 None."""
    if hasattr(ns, "name") and hasattr(ns, "outdir"):
        return paths.outdir_of(ns)
    return None


def run_command(name, ns, out, argv=()):
    mod = pipeline.STEP.get(name) or report.KINDS.get(name) or MODULES[name]
    with runlog.Step(name, list(argv), out):
        return mod.run(ns)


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
    hint = old_name_hint(argv)
    if hint:
        raise UsageError(hint)
    ns = build_parser().parse_args(argv)
    if ns.cmd == "report":                                           # report <种类>: 之后按种类名当命令处理
        ns.cmd = ns.kind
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
        return MODULES["download"].run(ns)
    if getattr(ns, "taxon_pos", None):                              # inventory Polynoidae == inventory --taxon Polynoidae
        if getattr(ns, "taxon", None) and ns.taxon != ns.taxon_pos:
            raise UsageError(f"类群名给了两次且不同: {ns.taxon_pos} 与 --taxon {ns.taxon}")
        ns.taxon = ns.taxon_pos
    paths.check_target(ns)                                          # TARGET 不存在 / 类型不对: 不建任何文件
    cfg = Config.from_namespace(ns)
    stored_network = config_file.read().get("network", {})
    explicit_proxy = getattr(ns, "proxy", None)
    legacy_proxy = getattr(ns, "ncbi_proxy", None)
    policy = explicit_proxy if explicit_proxy is not None else legacy_proxy or stored_network.get("proxy", "auto")
    policy = config_file.check_proxy(policy)
    ipv4 = getattr(ns, "ipv4_only", stored_network.get("ipv4_only", "auto"))
    previous_network, previous_debug = network.settings(), debug.ENABLED
    network.configure(policy, ipv4, getattr(ns, "proxy_fallback_direct", False))
    debug.enable(getattr(ns, "debug", False))
    live = progress.live_output.set(progress.live_output.get() and not getattr(ns, "no_live", False))
    try:
        return _run_with_network(ns, argv, cfg, explicit_proxy, legacy_proxy, stored_network)
    finally:
        network.configure(*previous_network)
        debug.enable(previous_debug)
        progress.live_output.reset(live)


def _run_with_network(ns, argv, cfg, explicit_proxy, legacy_proxy, stored_network):
    if ns.cmd == "download":
        tablemode.prepare(ns)
        tablemode.validate(ns)
    proxy_before = debug.proxy_snapshot(network.status()) if getattr(ns, "debug", False) else None
    if ns.cmd in ("doctor", "download", "inventory", "fetch", "genome", "taxa", "worms") or getattr(ns, "net", False):
        try:
            local = ns.cmd != "download" or ns.dry_run or ns.check_only or ns.check_env
            network.require_route(allow_unconfigured=local)
        except OSError as exc:
            debug.trace(f"network snapshot: {proxy_before}")
            message = debug.sanitize(exc)
            if ns.cmd == "download":
                message += "\n" + network.failure_debug_hint(
                    message, getattr(ns, "backend", ""), getattr(ns, "source", ""), getattr(ns, "downloader", ""))
            raise DataError(message) from exc
    if ns.cmd == "stats":
        ns.net = MODULES["stats"].needs_network(ns)
    if hasattr(ns, "run_identifiers") or hasattr(ns, "taxon"):      # 输入源参数先查, 出错时不建任何文件
        need = ns.cmd in ("fetch", "genome") or (ns.cmd == "inventory" and "runinfo" in pipeline.plan_steps(ns))
        source.preflight(ns, need=need)
    if ns.cmd == "download":                                         # 长读长选项的用法错误同样不建任何文件
        def inventory(args):
            inherited = [f"--proxy={network.current_policy()}"]
            if network.ipv4_only():
                inherited.append("--ipv4")
            if debug.ENABLED:
                inherited.append("--network-debug")
            return main([*args, *inherited])

        rc = tablemode.ensure_inventory(ns, inventory)                            # 表模式且还没盘点: 先 inventory
        if rc:
            return rc
    out = outdir_of(ns)
    if out is not None and not cfg.no_log:
        runlog.start(out, argv, __version__, cfg.verbose)
        if network.fallback_notice():
            runlog.current().write(network.fallback_notice(), echo=False)
    sink_token = None
    if proxy_before is not None:
        if runlog.active():
            sink_token = debug.log_sink.set(lambda line: runlog.current().write(line, echo=False))
        elif ns.cmd == "doctor" and not cfg.no_log:
            logpath = envprobe.cache_dir() / "doctor.log"
            logpath.parent.mkdir(parents=True, exist_ok=True)

            def log_doctor(line):
                with logpath.open("a", encoding="utf-8") as stream:
                    stream.write(line + "\n")

            sink_token = debug.log_sink.set(log_doctor)
        source_name = "CLI" if explicit_proxy is not None or legacy_proxy else "config" if stored_network.get("proxy") else "default"
        debug.emit(f"network snapshot: {proxy_before}")
        debug.emit(f"proxy source: {source_name}")
        debug.emit(f"SRA Toolkit /http/proxy/enabled: {debug.sratoolkit_proxy_setting()}")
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
        if getattr(ns, "debug", False):
            proxy_after = debug.proxy_snapshot(network.status())
            debug.emit(f"proxy environment after command: {proxy_after}")
            debug.emit(f"proxy environment diff: {debug.proxy_diff(proxy_before, proxy_after)}")
        if sink_token is not None:
            debug.log_sink.reset(sink_token)
        paths.set_quiet(False)
        runlog.finish(rc)


def _dispatch(ns, out, argv):
    if ns.cmd != "inventory":
        return run_command(ns.cmd, ns, out, argv)
    return MODULES["inventory"].run(ns, out, argv)
