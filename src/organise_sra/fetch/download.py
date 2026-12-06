"""06 download: 用 kingfisher 批量下载 fastq, 可断点续跑 (本步骤只调度 kingfisher, 不自己下载).

用法:
  organise-sra download --name Polynoidae                         # 下载 ./Polynoidae_sra/lists/run_list_default.txt
  organise-sra download --name Polynoidae --tag rna               # 下载 lists/run_list_rna.txt
  organise-sra download --runs sra_list.txt        # SRR/ERR/DRR 列表文件 (一行一个)
  organise-sra download -r SRR12118866 ERR1739691
  organise-sra download -p PRJNA621514            # BioProject/SRP -> 先查出全部 run (不筛类型/大小), 再逐个下载;
                                                  # 完整 RunInfo 存 <outdir>/runinfo_expanded.tsv; 总量 > --confirm-gb 须在终端确认
  organise-sra download --runs list.txt --check-only   # 只检查本地已下载情况, 不下载
  organise-sra download --runs list.txt --dry-run      # 只打印 kingfisher 命令
  organise-sra download -p PRJEB64071 --long-read both --max-gb 20 [--yes] [--dry-run]   # 每个项目限量选长读长 run
  organise-sra download --runs bp.txt --type wgs --max-gb 20 --yes    # 每个项目只下 WGS, 总量 <= 20 GiB
  organise-sra download --runs bp.txt --type rna                       # 只下转录组, 不限量 (先写 lists/typed_plan.tsv)
  organise-sra download --runs bp.txt --max-gb 20 --yes                # 不分类型, 每个项目 <= 20 GiB

断点续跑: 每个 run 下载成功后写 <fastq-dir>/.done/<run>.json; 重跑时有标记的 run 直接跳过.
已有文件但无标记 (旧脚本下的、中途被杀的): 先做完整性检查 (gzip -t, 双端须 _1 _2 成对),
通过则补标记跳过, 不通过则用 kingfisher --force 重下 (删除前写入日志).
输出 (--outdir, 默认 ./<name>_sra): fastq/ (--fastq-dir), fastq/logs/<run>.log,
  download_status.tsv, failed_runs.txt (可直接作 --runs 重跑), state/download_history.tsv (每次尝试追加一行)
"""
import argparse
import datetime
import shutil
import sys
import unicodedata
from pathlib import Path

from ..catalog import source, typedict
from ..catalog.classify import (
    add_assay_type,
    add_long_type,
    add_rna_type,
    classify_runs,
    empty_notice,
    load_rules,
    split_empty,
)
from ..catalog.source import add_file_argument, add_list_arguments, add_taxon_arguments
from ..core import config, layout, progress
from ..core.args import parse_strict
from ..core.exceptions import DataError, NotConfirmed, UsageError
from ..core.io.intable import classify, split_cell
from ..core.io.tsv import columns, num, read_tsv, write_list, write_tsv
from ..core.paths import add_common, data_dir, outdir_of
from ..curate import exportruns, selection
from ..fetch import backends, doctor, downloaders, longread, merge, partial, status, tablemode
from ..fetch import plan as plan_mod
from ..fetch import summary as summary_mod
from ..fetch.kingfisher import auto_methods, check, report
from ..fetch.reporter import Reporter
from ..fetch.runner import (  # noqa: F401  门面: 旧的 download.X 名字与 monkeypatch 点保持不变
    LOCK,
    _download_one,
    check_files,
    download_backend,
    download_one,
    gb,
    gz_ok,
    read_done,
    run_files,
    run_pool,
    write_done,
)
from ..fetch.status import BAD_STATUS, EXIT_BREAKER, STATUS_COLS, run_merge  # noqa: F401
from ..ncbi.eutils import Eutils, EutilsError
from ..ncbi.options import identity
from ..ncbi.parse import parse_runinfo
from ..taxonomy.wormsmap import add_worms_argument

# 不给 -m 时自动: 检查各方法所需程序 (tools.py), 按 ena-ascp > aws-http > prefetch > ena-ftp 取可用的;
# ena-ascp 只在 ascp + 可用密钥 + EBI 33001 可达时加入. 2026-10-28 本机实测 (SRR12118866, 经 http 代理):
# aws-http 18 s, prefetch 27 s, ena-ftp 102 s, ena-ascp 直连被阻断. 详见 docs/kingfisher.md
DEFAULT_METHODS = ["aws-http", "prefetch", "ena-ftp"]      # 检查失败时的回退
OLD_METHODS = ["aws-http", "aws-cp", "gcp-cp", "ena-ascp", "ena-ftp", "prefetch"]   # 旧脚本默认
METHODS = ["aws-http", "prefetch", "aws-cp", "gcp-cp", "ena-ascp", "ena-ftp", "ngdc-ascp", "ngdc-http"]
FORMATS = ["sra", "fastq", "fastq.gz", "fasta", "fasta.gz"]
CORE_DESTS = ("target", "taxon", "outdir", "formats", "type", "top", "worms", "merge", "head_gb", "dry_run", "force", "use_kingfisher")   # -h 精简帮助里列出的参数
SHORT_DESC = "下载 SRA 数据 (默认 fastq.gz). TARGET 自动识别: 单个 Run / BioProject 号、Run / 项目 / 样本清单文件、已有项目目录."
EXAMPLES = """示例:
  organise-sra download SRR12118866                         单个 run -> ./fastq/
  organise-sra download PRJNA123456 -o data                 整个 BioProject (也可给 SAMN*/SRS* 样本号)
  organise-sra download 1.txt --type hifi                   最简: Run 清单, 只下 HiFi, 默认输出 . 、不限量 (加 --kingfisher 用 kingfisher)
  organise-sra download ids.txt --type hifi --merge sample  清单 (Run / 项目 / 样本可混合), 只下 HiFi, 按样本合并
  organise-sra download SRR12118866 --head-gb 1             只取前 1 Gb (快速测试 / 线粒体组装)
  organise-sra download failed_runs.txt                     重跑上次失败的 run
默认零配置: 自动选下载引擎与数据源 (aria2c > curl > urllib, 缺 ENA 文件时回退 prefetch + fasterq-dump), 断点续传,
失败的 run 不中断整批, 写入 <outdir>/failed_runs.txt. 默认值可写进 ~/.config/organise_sra/config.json (命令行优先)."""
DEFAULT_CONFIRM_GB = 200



def read_exclude(path):
    """旧脚本 --compared-files: 每行第一列为已下载的 run."""
    if not path or not Path(path).exists():
        return set()
    return {ln.split()[0] for ln in Path(path).read_text(encoding="utf-8-sig").splitlines() if ln.strip()}


def bioproject_runs(eu, accs, max_runs=source.DEFAULT_MAX_RUNS, progress=None):
    """-> (RunInfo 行 [带 input_bioproject], {项目号: [run, ...]}): NCBI SRA 先查, 0 条再用 ENA 兜底.
    不按类型/大小/策略过滤; 唯一的上限是 --max-runs (超限报错, 不静默截断)."""
    rows, by, _ = source.expand_projects(eu, accs, max_runs, progress=progress)
    return rows, by



class HelpAction(argparse.Action):
    """-h 精简帮助 / --full-help 全部参数 (按组)."""

    def __init__(self, option_strings, dest, full=False, help=None):
        super().__init__(option_strings, dest, nargs=0, default=argparse.SUPPRESS, help=help)
        self.full = full

    def __call__(self, parser, namespace, values, option_string=None):
        print(parser.format_help() if self.full else short_help(parser))
        parser.exit()


def short_help(parser):
    f = argparse.RawDescriptionHelpFormatter(parser.prog, max_help_position=28)
    f.add_usage("organise-sra download [TARGET] [选项]", [], [])
    f.add_text(SHORT_DESC)
    f.start_section("核心参数")
    f.add_arguments([x for x in parser._actions if x.dest in CORE_DESTS])
    f.end_section()
    f.add_text(EXAMPLES)
    f.add_text("全部参数: organise-sra download --full-help")
    return f.format_help()


def add_arguments(p):
    p.conflict_handler = p._optionals.conflict_handler = "resolve"      # 自带 -h (精简帮助) 覆盖 argparse 默认的
    p.add_argument("target", nargs="?", metavar="TARGET",
                   help="要下载的对象, 自动识别: Run (SRR/ERR/DRR)、BioProject (PRJ*/SRP/ERP/DRP)、BioSample (SAM*)、"
                        "SRA 样本 (SRS/ERS/DRS); 或清单文件 (一行一个, 可混合, 非空非 # 行); 或已有项目目录 (如 Annelida_sra); - = 从标准输入读清单 (如 organise-sra select X --export-runs - | organise-sra download -)")
    p.add_argument("-h", "--help", action=HelpAction, help="显示这个精简帮助")
    p.add_argument("--full-help", action=HelpAction, full=True, help="显示全部参数")
    p.add_argument("--help-full", action=HelpAction, full=True, help=argparse.SUPPRESS)
    add_common(p)
    exportruns.add_option(p)
    add_taxon_arguments(p)
    add_worms_argument(p)
    add_list_arguments(p)
    add_file_argument(p)
    lr = p.add_argument_group("按类型 / 限量下载 (给了 --long-read、--type 或 --max-gb 才启用; "
                              "只能与 -p / 带项目号的 --runs / --runinfo-file 合用)")
    lr.add_argument("--long-read", choices=["both", "hifi", "ont"],
                    help="只选 HiFi / ONT / 两者, 每个输入 BioProject 单独限量; 先写 lists/longread_plan.tsv")
    lr.add_argument("--type", help="只下这些数据类型 (逗号分隔): 字典预设 (wgs rna hifi ont long-read hi-c atac "
                                   "amplicon sc-rna ...)、category_derived 名 (shallow_WGS ...) 或 SRA LibraryStrategy 词; "
                                   "预设可用 --type-dict 增改; 不能与 --long-read 同用; 先写 lists/typed_plan.tsv")
    lr.add_argument("--platform", help="再按平台筛 (逗号分隔): short / long / other 类别, 或具体平台 ILLUMINA DNBSEQ "
                                       "PACBIO_SMRT OXFORD_NANOPORE ...; 与 --type 取交集, 单独给也可")
    lr.add_argument("--list-types", action="store_true", help="打印 --type 可用的全部预设 (名称 | 说明 | 筛选条件) 后退出")
    lr.add_argument("--max-project-gb", dest="max_gb", type=float,
                    help="每个输入 BioProject 的总量上限 GiB, 可为小数 [默认不限量, --long-read / --type 都一样]; "
                         "超限按 0/1 背包挑 run (仅 -p / --runs 的 BioProject 模式)")
    lr.add_argument("--max-run-gb", type=float,
                    help="单个 run 的上限 GiB (SRA 大小), 超过的 run 不下载 (plan 里 reason=over_run_cap); "
                         "先于项目上限生效; 默认不限")
    lr.add_argument("--type-dict", help="类型字典 JSON, 深合并到内置 typedict.json 上 (只写要改的键, null 删除); "
                                        "定义 --type 预设、长读长判别规则, 见 docs/typedict.md")
    lr.add_argument("--rules", help="分类规则 json, 替换内置 rules.json (shallow-wgs / deep-wgs 的阈值 "
                                    "shallow_max_gb 在这里)")
    lr.add_argument("--over-limit", choices=["skip", "smallest"],
                    help="一个 run 都放不进上限时: skip 选 0 个, smallest 选最小的 1 个 [skip]")
    lr.add_argument("--include-unknown", action="store_true", help="把 PacBio_unknown 当作 HiFi 候选")
    lr.add_argument("--confirm-gb", type=float, default=DEFAULT_CONFIRM_GB,
                    help="计划总量超过此值 (GiB) 时, 即使给了 --yes 也须在终端确认 [%(default)g]")
    lr.add_argument("--yes", action="store_true", help="--long-read / --type / --max-gb 模式: 不询问, 直接下载")
    sg = p.add_argument_group("现场筛选 (已盘点的项目目录 / --taxon; 与 select 同一套引擎和参数, 不能与 -p / --runs / --long-read 合用)")
    sg.add_argument("--max-gb", dest="max_gb_flag", type=float,
                    help="单个样本数据量上限 Gb [不限] (在 -p / --runs 的 BioProject 模式下它是 --max-project-gb 的旧别名, 已弃用)")
    selection.add_selection_options(sg, skip=("type", "platform", "max-gb", "tag"))
    src = p.add_argument_group("输入 (--runs/-r/-p 都不给则用 <outdir>/lists/run_list_<tag>.txt)")
    src.add_argument("--tag", help="run 清单标签 (lists/run_list_<tag>.txt): 给了筛选条件时为输出名 [按条件自动生成, 如 hifi_top3]; "
                                   "没给则读已有清单 [default]")
    src.add_argument("--exclude", help="已下载 run 列表 (每行第一列), 跳过 (同旧脚本 --compared-files)")
    bk = p.add_argument_group("下载后端")
    dft = backends.DEFAULTS
    bk.add_argument("--source", choices=backends.SOURCES, default="auto",
                    help="数据源 [auto: ena-fastq (ENA 的 fastq.gz) -> aws-http (NCBI SDL 的 S3 .sra, 官方 md5) -> ena-sra "
                         "(ENA 的 .sra) -> sra-tools (prefetch + fasterq-dump), 前一个没有该 run 才换下一个]. "
                         "aws-http / ena-sra 下完 .sra 用 fasterq-dump --split-3 + pigz 转 fastq.gz (显式指定而缺 "
                         "fasterq-dump 报错, auto 则跳过)")
    bk.add_argument("--downloader", choices=["auto", *downloaders.ENGINES], default="auto",
                    help="HTTPS 下载引擎 [auto: aria2c > axel > curl > wget 取第一个装了的 (PATH 或 conda 环境); "
                         "kingfisher 排在 axel 之后, 给了 -m / --kingfisher-bin 时 kingfisher 优先]; 三个 HTTPS 数据源共用, "
                         "断点续传 (aria2 .aria2 / axel .st / curl -C - / wget -c), 完整但校验失败的文件删后重下")
    bk.add_argument("--max-rate", help="每个下载进程的限速, 如 50M / 500K / 1G (字节/秒); 总限速约等于 -j x --max-rate; "
                                       "只对 aria2 / axel / curl / wget 生效 [不限]")
    bk.add_argument("--backend", choices=["auto", *backends.BACKENDS], default="auto",
                    help="旧参数, 兼容 (iseq = 调用 iseq -i RUN -g, 路径可由 config 的 tools.iseq 指定): aria2 / axel / curl / wget = --source auto --downloader 该引擎; sra-tools = "
                         "--source sra-tools; kingfisher = 独立后端 (-m 选方法, 自动顺序 aws-http > prefetch > ena-ftp > "
                         "ena-ascp). 显式给出且与显式 --source / --downloader 冲突时报错 [auto]")
    bk.add_argument("--kingfisher", dest="use_kingfisher", action="store_true",
                    help="等价 --backend kingfisher (一次性使用; 长期用请 organise-sra config set backend kingfisher). "
                         "与显式 --backend <其它> / --source / --downloader 同用报错; 找不到 kingfisher 直接报错, 不静默回退")
    kfo = p.add_argument_group("下载参数 (与 kingfisher 同名同义)")
    kfo.add_argument("-m", "--download-methods", dest="methods", nargs="+", choices=["auto", *METHODS],
                     help="依次尝试的 kingfisher 下载方法 [auto: 内置回退链, 不依赖 kingfisher; 给了具体方法才走 kingfisher]; "
                          f"旧脚本默认: {' '.join(OLD_METHODS)}")
    kfo.add_argument("--methods", dest="methods", nargs="+", choices=["auto", *METHODS], default=argparse.SUPPRESS,
                     help=argparse.SUPPRESS)
    kfo.add_argument("-f", "--output-format", dest="formats", nargs="+", default=["fastq.gz"], choices=FORMATS,
                     help="输出格式 fastq.gz / fastq / sra (多个时尽量少转换) [fastq.gz]")
    kfo.add_argument("--formats", dest="formats", nargs="+", choices=FORMATS, default=argparse.SUPPRESS,
                     help=argparse.SUPPRESS)
    kfo.add_argument("-j", "--jobs", type=int, default=dft["jobs"], help=f"同时下载的 run 数 [{dft['jobs']}]")
    kfo.add_argument("-t", "--threads", type=int, default=dft["threads"],
                     help="每个 run 的 CPU 线程: fasterq-dump -e、pigz -p、kingfisher -t 与 --download-threads (上限 16) "
                          f"[{dft['threads']}]")
    kfo.add_argument("--download-threads", dest="connections", type=int, default=dft["connections"],
                     help=f"aria2c / axel 单文件连接数 (上限 16); 总连接数约 -j x 本值 [{dft['connections']}]")
    kfo.add_argument("--connections", dest="connections", type=int, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    kfo.add_argument("--backend-args", action="append", default=None, metavar="ARGS",
                     help="原样追加给当前后端 (aria2c / wget / kingfisher get / prefetch) 的参数, 按 shell 引号规则拆分, "
                          "可多次给; 值以 - 开头时须写成 --backend-args='--max-overall-download-limit=50M'. 后端自动回退到 sra-tools 时不传")
    kfo.add_argument("--no-live", action="store_true",
                     help="关闭实时刷新面板, 只打印每个 run 的开始/完成/失败行和定时总览行 (非 TTY、TERM=dumb 自动如此)")
    kfo.add_argument("--no-md5", action="store_true", help="不校验 md5 (默认校验; 同旧脚本 --disable-md5)")
    kfo.add_argument("--conda-env", "--conda_env", help="kingfisher 所在 conda 环境名或目录 (自动激活) [自动找 kingfisher]")
    kfo.add_argument("--kingfisher-bin", help="kingfisher 可执行文件或其环境目录 [自动: $KINGFISHER, PATH, <conda>/envs/kingfisher]")
    kfo.add_argument("--ascp-key", help="ascp 私钥 [自动: ~/.aspera/sdk/aspera_bypass_rsa.pem]")
    kfo.add_argument("--no-check", action="store_true", help="不检查软件/网络, 直接用 -m 或默认方法")
    kfo.add_argument("--fasterq-args", action="append", default=None, metavar="ARGS",
                     help="原样追加给 fasterq-dump 的参数 (仅 sra-tools 后端), 可多次给, 写成 --fasterq-args='--mem 4G'")
    mg = p.add_argument_group("下载后合并 fastq.gz (同一 BioSample / BioProject 的多个 run 拼成一个文件, 供下游组装)")
    mg.add_argument("--merge", choices=merge.MODES, default="none",
                    help="none 不合并 [默认]; sample 按 RunInfo 的 BioSample 分组; project 按 BioProject 分组 "
                         "(优先 RunInfo 的 BioProject, 缺失才用 input_bioproject). 双端 <组>_1/_2.fastq.gz, 单端 <组>.fastq.gz; "
                         "组内有 run 失败则整组跳过; 清单 <merged-dir>/merge_manifest.tsv")
    mg.add_argument("--merged-dir", metavar="DIR", help="合并结果目录 [<outdir>/merged]")
    pt = p.add_argument_group("单 run 部分下载 (只取前 N Gb 或前 N 个 spot, 用于快速组装线粒体 / 抽样测试; 不校验官方 MD5)")
    pt.add_argument("--head-gb", type=float, metavar="GB",
                    help="每个 run 取的碱基量 (Gb, 1e9 碱基; 双端两端合计), 停在完整 read (对) 处, 实际量略多于目标; 与 --max-spots 互斥")
    pt.add_argument("--max-spots", type=int, metavar="N", help="每个 run 取的 spot (read / read 对) 数; 与 --head-gb 互斥")
    pt.add_argument("--partial-mode", choices=partial.MODES, default="auto",
                    help="ena-stream: ENA fastq.gz 流式截断; sra-chunks: fastq-dump -N/-X 远程取区间; "
                         "auto: --chunks>1 或 ENA 没有 fastq.gz 时 sra-chunks, 否则 ena-stream [%(default)s]")
    pt.add_argument("--chunks", type=int, default=1,
                    help="sra-chunks: >1 时目标量均分到头/中/尾 N 个等距区间 (需总 spots), 避开线粒体 reads 在文件头成簇的偏差 [%(default)s]")
    run = p.add_argument_group("运行")
    run.add_argument("--fastq-dir", help="下载目录 [<outdir>/fastq]")
    run.add_argument("--retries", type=int, default=dft["retries"], help=f"失败后重试次数 [{dft['retries']}]")
    run.add_argument("--min-free-gb", type=float, default=dft["min_free_gb"],
                     help=f"磁盘剩余低于此值不再开始新下载 [{dft['min_free_gb']}]")
    run.add_argument("--force", action="store_true", help="忽略完成标记与已有文件, 全部重下")
    run.add_argument("--no-verify", action="store_true", help="已有文件不做 gzip 完整性检查, 直接视为完成 (旧脚本行为)")
    run.add_argument("--check-only", action="store_true", help="只检查已下载情况, 不下载 (同旧脚本 --only-check)")
    run.add_argument("--max-consecutive-failures", type=int, default=10, metavar="N",
                     help="连续 N 个 run 真实下载失败就停止派发新任务 (在跑的跑完), 退出码 4; 0 = 不熔断 [10]")
    run.add_argument("--refresh-plan", action="store_true",
                     help="忽略 state/download_plan.json (上次的 run 列表 / 大小 / ENA URL 缓存, 24 h 内复用), 重新联网生成计划")
    run.add_argument("--check-env", action="store_true", help="只做环境体检 (等同 organise-sra doctor) 后退出")
    run.add_argument("--dry-run", action="store_true", help="只打印将执行的下载命令")
    p.set_defaults(**{k: v for k, v in config.load_download().items() if k not in config.LIST_KEYS})


def main(argv, eutils=None):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "download"), eutils=eutils)


def apply_target(a):
    """位置参数 TARGET -> 现有输入选项: 已有目录 = 项目模式 (-o 指向它); 文件 = --runs; 单个 Run = -r, 项目号 = -p."""
    t = getattr(a, "target", None)
    if not t:
        return
    a.target = None                                                  # 幂等: cli 与 run() 都会调用
    if a.runs or a.run_identifiers or a.bioprojects or a.runinfo_file:
        raise UsageError("TARGET 不能与 --runs / -r / -p / --runinfo-file 同时给")
    if t == "-":                                                      # 标准输入 -> <outdir 或 .>/lists/run_list_stdin.txt, 之后同 --runs
        text = sys.stdin.read()
        if not any(x.strip() and not x.lstrip().startswith("#") for x in text.splitlines()):
            raise UsageError("标准输入是空的: download - 需要管道给 run 号 (如 organise-sra select X --export-runs - | organise-sra download -)")
        p = layout.out(Path(a.outdir or "."), "run_list_stdin.txt")
        keep = [x.strip() for x in text.splitlines() if x.strip() and not x.lstrip().startswith("#")]
        p.write_text("".join(x + "\n" for x in keep), encoding="utf-8")
        a.runs = str(p)
        return
    path = Path(t)
    if path.is_dir():
        if a.outdir and Path(a.outdir) != path:
            raise UsageError(f"TARGET {t} 是项目目录, 与 -o {a.outdir} 冲突")
        a.outdir = t
    elif path.is_file():
        a.runs = t
    else:
        ids = classify(split_cell(t))
        if ids.invalid or len(ids.runs) + len(ids.projects) != 1:
            raise UsageError(f"TARGET {t!r} 不是 run / BioProject / BioSample / SRS 号, 也不是存在的清单文件或项目目录 "
                             f"(相对当前目录 {Path.cwd()})")
        if ids.runs:
            a.run_identifiers = ids.runs
        else:
            a.bioprojects = ids.projects


def resolve_kingfisher_flag(a):
    """--kingfisher = --backend kingfisher (幂等); 与显式 --backend <其它> / --source / --downloader 冲突 -> UsageError."""
    if not getattr(a, "use_kingfisher", False):
        return
    if a.backend not in ("auto", "kingfisher"):
        raise UsageError(f"--kingfisher 与 --backend {a.backend} 冲突")
    for opt in ("source", "downloader"):
        if getattr(a, opt, "auto") != "auto":
            raise UsageError(f"--kingfisher 不能与 --{opt} {getattr(a, opt)} 同用 (kingfisher 自带数据源与下载方法, 见 -m)")
    a.backend = "kingfisher"


def prepare(a):
    """cli 与 run() 共用 (幂等): 展开 TARGET, 判定表模式并解释 --max-gb."""
    resolve_kingfisher_flag(a)
    apply_target(a)
    tablemode.resolve(a)
    if not a.table_mode and getattr(a, "top", None):
        raise UsageError(f"--top {a.top} 只用于已盘点目录 / --taxon 的现场筛选; Run / 项目清单模式默认不限量, 要限量请用 --max-project-gb / --max-run-gb")


def ensure_inventory(a, run):
    return tablemode.ensure_inventory(a, run)


def planned(a):
    """是否走 "先算计划再下载" 的模式 (--long-read / --type / --max-gb / --max-run-gb 任一)."""
    return bool(a.long_read or a.type or a.platform or a.max_gb is not None or a.max_run_gb is not None)


def check_long_read(a):
    """只看参数 (不碰网络和文件): 专有选项必须配 --long-read / --type / --max-gb, --max-gb 须为正数,
    且只接受项目号 / RunInfo 文件. 表模式 (已盘点目录现场筛选) 另行检查."""
    if getattr(a, "table_mode", False):
        return tablemode.check(a)
    if a.long_read and a.type:
        raise UsageError("--long-read 与 --type 不能同用 (--long-read 自己按 HiFi/ONT 选)")
    if a.platform and a.long_read:
        raise UsageError("--platform 与 --long-read 不能同用 (--long-read 自己按平台选)")
    if a.type:
        typedict.resolve_presets(a.type, typedict.load(a.type_dict))
    if a.platform:
        typedict.with_platform([], a.platform, typedict.load(a.type_dict))
    if not a.type and a.type_dict:
        typedict.load(a.type_dict)
    if not planned(a):
        if a.over_limit is not None:
            raise UsageError("--over-limit 只能与 --long-read / --type / --max-gb 合用")
        if a.include_unknown:
            raise UsageError("--include-unknown 只能与 --long-read 合用")
        if a.runinfo_file:
            raise UsageError("--runinfo-file 只能与 --long-read / --type / --max-gb 合用")
        return
    if a.include_unknown and not a.long_read:
        raise UsageError("--include-unknown 只能与 --long-read 合用")
    if a.max_gb is not None and a.max_gb <= 0:
        raise UsageError(f"--max-project-gb 须为正数, 收到 {a.max_gb:g}")
    if a.max_run_gb is not None and a.max_run_gb <= 0:
        raise UsageError(f"--max-run-gb 须为正数, 收到 {a.max_run_gb:g}")
    if a.confirm_gb <= 0:
        raise UsageError(f"--confirm-gb 须为正数, 收到 {a.confirm_gb:g}")
    if not (a.runs or a.run_identifiers or a.bioprojects or a.runinfo_file):
        raise UsageError("--long-read / --type / --max-gb 须给输入: -p 项目号、带项目号的 --runs 或 --runinfo-file")


def long_read_rows(a, eu):
    """-> (RunInfo 行 [带 input_bioproject], 分组键列表, 来源说明). 输入可含 run 号 / 项目 / 样本 (按 Run 去重) 或 RunInfo 文件."""
    if a.runinfo_file:
        path = Path(a.runinfo_file)
        if not path.exists():
            raise DataError(f"找不到 RunInfo 文件 {path} (相对当前目录 {Path.cwd()})")
        rows = parse_runinfo(path.read_text(encoding="utf-8-sig", errors="replace"))
        if not rows or "BioProject" not in rows[0] or "Run" not in rows[0]:
            raise DataError(f"{path} 不是 NCBI SraRunInfo 表 (0 行或缺 Run/BioProject 列)")
        if any(not r.get("BioProject") for r in rows):
            raise DataError(f"{path} 有 run 的 BioProject 为空, 无法按项目限量")
        rows = [{**r, "input_bioproject": r["BioProject"]} for r in rows]
        return rows, sorted({r["input_bioproject"] for r in rows}), str(path)
    ids = source.read_inputs(a)
    if not ids.runs and not ids.projects:
        raise UsageError("须给 run / 项目 / 样本号")
    rows = []
    if ids.projects:
        cb, close = progress.query_progress("查询 RunInfo", len(ids.projects))
        try:
            rows, _, _ = source.expand_projects(eu, ids.projects, a.max_runs, progress=cb)
        finally:
            close()
    keys = list(ids.projects)
    if ids.runs:                                          # run 号: 取 RunInfo, 按所属 BioProject 分组; 已被项目展开的不重复
        have = {r["Run"] for r in rows}
        got = source._runinfo_rows(eu, [x for x in ids.runs if x not in have])
        for r in got:
            if r["Run"] not in have:
                have.add(r["Run"])
                rows.append({**r, "input_bioproject": r.get("BioProject") or r["Run"]})
                if rows[-1]["input_bioproject"] not in keys:
                    keys.append(rows[-1]["input_bioproject"])
        lost = [x for x in ids.runs if x not in have]
        if lost:
            print("[06_download] RunInfo 里查不到 run: " + " ".join(lost[:10]))
    return rows, keys, "输入 " + " ".join(ids.runs + ids.projects)[:80]


def confirm_long_read(a, total_mib):
    """--yes 直接下载 (总量超 --confirm-gb 除外); 否则终端询问 y/N; 非终端抛 NotConfirmed (退出码 3)."""
    big = total_mib / 1024 > a.confirm_gb
    if a.yes and not big:
        return
    tty = sys.stdin is not None and sys.stdin.isatty()
    if not tty:
        if big:
            raise NotConfirmed(f"计划下载 {total_mib / 1024:.1f} GiB, 超过 --confirm-gb {a.confirm_gb:g}: --yes 不能放行; "
                               f"请在终端确认, 或显式调高 --confirm-gb (如 --confirm-gb {int(total_mib / 1024) + 1})")
        raise NotConfirmed(f"计划下载 {total_mib / 1024:.1f} GiB, 需要确认: 非终端运行请加 --yes")
    if input(f"下载 {total_mib / 1024:.1f} GiB? [y/N] ").strip().lower() not in ("y", "yes"):
        raise NotConfirmed("未确认, 未下载")
    a.confirmed_now = True                 # 只有终端里真的答了 y 才记入 download_plan.json


def confirm_reused(a, plan, fq, excl):
    """复用下载计划时的确认: 已确认且剩余体积不超过当时确认的总量 -> 免 [y/N]; 否则按原规则询问."""
    rem = plan_mod.remaining_gb(plan, fq, excl)
    if plan_mod.confirmed_ok(plan, rem):
        return
    if planned(a) or rem > a.confirm_gb:
        confirm_long_read(a, rem * 1024)


def plan_long_read(a, eu):
    """联网取 RunInfo 与注释, 算计划 (不写文件) -> (plan_rows, summary_rows, 来源说明)."""
    td = typedict.load(a.type_dict)
    rows, projects, src = long_read_rows(a, eu)
    a.plan_meta = rows
    rows, zero = split_empty(rows)
    for line in empty_notice(zero, "下载候选"):
        print("[06_download] " + line)
    groups = {p: [] for p in projects}
    run_cap = None if a.max_run_gb is None else longread.cap_mib(a.max_run_gb)
    if not a.long_read:
        resolved = typedict.resolve_presets(a.type, td) if a.type else None
        if a.platform:
            resolved = typedict.with_platform(resolved or [], a.platform, td)
        if resolved:
            print("[06_download] 生效筛选规则 (预设间 OR, 条件间 AND):\n  " + "\n  ".join(typedict.describe(resolved)))
        rows = classify_runs(rows, load_rules(a.rules, a.type_dict))
        need_long = bool(resolved) and typedict.needs_long_type(resolved)
        need_rna = bool(resolved) and typedict.needs_rna_type(resolved)
        need_assay = bool(resolved) and typedict.needs_assay_type(resolved)
        if need_long or need_rna or need_assay:
            want_ann = tuple(w for w, n in (("long", need_long), ("rna", need_rna), ("assay", need_assay)) if n)
            groups.update(longread.gather(eu, rows, td, want_ann))   # 补取注释, 再按当前字典判 long_type / rna_type
            if need_long:
                groups = {p: add_long_type(rs, td) for p, rs in groups.items()}
            if need_rna:
                groups = {p: add_rna_type(rs, td) for p, rs in groups.items()}
            if need_assay:
                groups = {p: add_assay_type(rs, td) for p, rs in groups.items()}
        else:
            for r in rows:
                groups[r["input_bioproject"]].append(r)
        cap = None if a.max_gb is None else longread.cap_mib(a.max_gb)
        want = typedict.matcher(resolved) if resolved else None
        pl, sm = longread.plan_typed(groups, want, cap, a.over_limit or "skip", run_cap)
        return pl, sm, src
    groups.update(longread.gather(eu, rows, td))
    cap = None if a.max_gb is None else longread.cap_mib(a.max_gb)
    pl, sm = longread.plan(groups, a.long_read, cap, a.over_limit or "skip", a.include_unknown, run_cap, td)
    return pl, sm, src


def export_plan(a, d, runs, plain_file=True):
    """--export-runs 导出; 没给但 --dry-run 时落一份纯 run 清单 lists/run_list_plan.txt 并打印路径."""
    if getattr(a, "export_runs", None):
        exportruns.emit(a, runs)
    elif a.dry_run and plain_file:
        path = layout.out(d, "run_list_plan.txt")
        write_list(path, list(dict.fromkeys(runs)))
        print(f"[06_download] --dry-run: 纯 run 清单 ({len(set(runs))} 个) -> {path}")


def plan_stem(a):
    return "longread" if a.long_read else "typed"


def run_long_read(a, eutils):
    """-> (选中的 run 列表, 项目目录, 来源说明); 提前结束 (dry-run / 无可选) 时 run 列表为 None, 第二项为退出码."""
    eu = eutils or Eutils(*identity(a))
    pl, sm, src = plan_long_read(a, eu)
    d = data_dir(a)
    sel = longread.write(d, pl, sm, plan_stem(a))["selected"]
    export_plan(a, d, sel, plain_file=False)                 # 计划模式 dry-run 已写 lists/run_list_<stem>.txt (纯清单)
    where = layout.at(d, f"{plan_stem(a)}_plan.tsv")
    if a.dry_run:
        print(f"[06_download] --dry-run: 计划 -> {where}; 选 {len(sel)} run, 未下载")
        return None, 0, src
    if not sel:
        print(f"[06_download] 没有选中任何 run (计划见 {where}); 未下载")
        return None, 0, src
    confirm_long_read(a, sum(s["selected_MiB"] for s in sm))
    return sel, d, src


def save_plan(a, d, fq, inputs, dec, runs, projects, src_desc, sizes, proj_rows, excl, probed):
    """把本次展开的 run 列表 / 大小 / ENA URL 写进 state/download_plan.json (原子写). 失败只警告, 不影响下载."""
    prev = dec.plan if dec.reused else None
    expanded = (prev or {}).get("runinfo_expanded") or ("runinfo_expanded.tsv" if projects and proj_rows else None)
    plan = plan_mod.build(inputs, runs, projects or (prev or {}).get("projects", []), src_desc, sizes, a.ena_cache,
                          a.ena_sra_cache, expanded, prev=prev, confirmed_now=a.confirmed_now,
                          probed=bool(probed) or prev is None or dec.kind == "refresh_urls")
    try:
        if dec.kind == "refresh_urls":                     # URL 重查后体积可能变大: 超过已确认总量须重新确认
            confirm_reused(a, plan, fq, excl)
            if a.confirmed_now:
                plan.update(confirmed=True, confirmed_total_gb=plan["total_gb"])
        plan_mod.save(d, plan)
    except OSError as e:
        print(f"[06_download] 警告: 无法写入 download_plan.json ({e})", file=sys.stderr)



def _wid(s):
    """终端显示宽度: 东亚全角/宽字符算 2 列."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def _fit(s, width):
    """按显示宽度截断到 width 列, 超出加 …"""
    if _wid(s) <= width:
        return s
    out, w = "", 0
    for c in s:
        cw = _wid(c)
        if w + cw > width - 1:
            break
        out, w = out + c, w + cw
    return out + "…"


def _pad(s, width):
    return s + " " * (width - _wid(s))


def print_types(rows, verbose=False):
    """--list-types: 默认两列 (名称 + 说明, 单行不折行); verbose 才附底层条件, 条目间空行."""
    cols = min(shutil.get_terminal_size((100, 24)).columns, 100)
    head, body = rows[0], rows[1:]
    w = max(_wid(r[0]) for r in rows)
    room = max(cols - w - 2, 20)
    if not verbose:
        for n, desc, _ in [head] + body:
            print(f"{_pad(n, w)}  {_fit(desc, room)}")
        return
    for i, (n, desc, cond) in enumerate(body):
        if i:
            print()
        print(f"{n}  {desc}\n    {cond}")



def run(a, eutils=None):
    if a.list_types:
        rows = typedict.list_types(typedict.load(a.type_dict))
        print_types(rows, bool(getattr(a, "verbose", False)))
        return 0
    if a.check_env:
        print("\n".join(doctor.report(a.conda_env or a.kingfisher_bin)))
        return 0
    prepare(a)
    if a.methods and "auto" in a.methods:                            # -m auto = 内置回退链 (不指定 kingfisher 方法)
        if len(a.methods) > 1:
            raise UsageError("-m auto 不能与具体方法同用")
        a.methods = None
    check_long_read(a)
    merge.check_args(a)
    a.partial = partial.spec_from_args(a)
    cfg = config.load_download()                                     # 配置文件错误在这里报 UsageError (退出码 2)
    for k in config.LIST_KEYS:                                       # 命令行给了就整体替换配置里的值
        if getattr(a, k) is None:
            setattr(a, k, cfg.get(k, []))
    a.backend_args_list = backends.split_args(a.backend_args)       # 引号不匹配在这里就报 UsageError (退出码 2)
    a.fasterq_args_list = backends.split_args(a.fasterq_args)
    a.max_rate_bytes = downloaders.parse_rate(a.max_rate)
    a.ena_sra_cache = {}
    a.ena_cache = {}
    a.confirmed_now = False
    if a.table_mode:                                                 # 已盘点目录: 先筛选 (--dry-run 到此为止)
        rc = tablemode.run_selection(a)
        if rc is not None:
            return rc
    # 输入先解析: 非法 Run / 项目号 (退出码 2) 与找不到清单 (1) 都在建任何目录之前报错
    ids = None
    dec = plan_mod.Decision("none")
    inputs = {}
    use_plan = not a.check_only and (planned(a) or a.runs or a.run_identifiers or a.bioprojects) \
        and not (planned(a) and (a.dry_run or a.merge != "none"))      # 计划模式的 dry-run / 合并依赖 plan_meta, 不复用
    if planned(a):
        source.check(a)
        if not a.runinfo_file:
            source.read_inputs(a)
    elif a.runs or a.run_identifiers or a.bioprojects:
        source.check(a)
        ids = source.read_inputs(a)
    if use_plan:
        inputs = plan_mod.fingerprint_inputs(a)
        dec = plan_mod.decide(outdir_of(a), inputs, refresh=a.refresh_plan)
        for m in dec.msgs:
            print(f"[06_download] {m}")
    if dec.reused:
        d = data_dir(a)
        runs, projects = [x["run"] for x in dec.plan["runs"]], []
        srcs = [dec.plan.get("src_desc", "")]
    elif planned(a):
        try:
            runs, d, src = run_long_read(a, eutils)
        except (EutilsError, OSError) as e:
            print(f"[06_download] 下载计划失败: {e}")
            return 1
        if runs is None:
            return d
        projects, srcs = [], [f"{layout.at(d, f'run_list_{plan_stem(a)}.txt')} ({src})"]
    elif ids is not None:
        runs, projects = list(ids.runs), list(ids.projects)
        srcs = ([str(a.runs)] if a.runs else []) + (["-r"] if a.run_identifiers else []) + \
            (["-p"] if a.bioprojects else [])
    if not planned(a) and not dec.reused:
        d = data_dir(a)
    if ids is None and not planned(a):
        path = layout.at(d, f"run_list_{a.tag or 'default'}.txt")
        if not path.exists():
            print(f"[06_download] 找不到 run 清单 {path}: 先运行 organise-sra select, 或用 --runs / -r / -p")
            return 1
        if not a.tag:
            print(f"[06_download] 没有给 --runs / -r / -p 和筛选条件: 使用盘点时的默认清单 {path}")
        from ..core.io.intable import read_ids
        got = read_ids(path, a.column, a.sheet)
        if got.invalid:
            raise UsageError(f"{path} 有非法 Run / 项目号: " + " ".join(got.invalid[:10]))
        runs, projects, srcs = got.runs, got.projects, [str(path)]
    proj_rows = []
    if dec.reused and dec.plan.get("runinfo_expanded"):
        proj_rows = read_tsv(d / dec.plan["runinfo_expanded"], required=False)[1]
    if projects:
        try:
            cb, close = progress.query_progress("查询 RunInfo", len(projects))
            try:
                proj_rows, by_proj = bioproject_runs(eutils or Eutils(*identity(a)), projects, a.max_runs, cb)
            finally:
                close()
        except (EutilsError, OSError) as e:
            print(f"[06_download] 查询项目 {' '.join(projects)} 失败: {e}")
            return 1
        empty = [x for x in projects if not by_proj[x]]
        if empty:
            print(f"[06_download] 项目没有查到可下载的 run: {' '.join(empty)}; 未开始下载 (去掉这些项目号后重跑)")
            return 1
        zero_runs = {r["Run"] for r in split_empty(proj_rows)[1]}
        for line in empty_notice([r for r in proj_rows if r["Run"] in zero_runs], "下载候选"):
            print("[06_download] " + line)
        proj_rows = [r for r in proj_rows if r["Run"] not in zero_runs]
        for x in projects:
            runs += [y for y in by_proj[x] if y not in zero_runs]
        print("[06_download] 项目展开: " + "; ".join(f"{x} -> {len(by_proj[x])} run" for x in projects))
    src_desc = " + ".join(srcs) + (f" (含项目 {' '.join(projects)})" if projects else "")
    runs = list(dict.fromkeys(runs))
    if not planned(a):
        export_plan(a, d, runs)
    excl = read_exclude(a.exclude)
    todo = [r for r in runs if r not in excl]
    fq = Path(a.fastq_dir) if a.fastq_dir else d / "fastq"
    if dec.reused:
        kept = plan_mod.done_runs(fq, todo)
        rem = len(todo) - len(kept)
        if dec.kind == "reuse":
            print(f"[06_download] 复用已有下载计划 ({len(runs)} runs, 已完成 {len(kept)}, 剩余 {rem})，"
                  f"如需重查请加 --refresh-plan")
            a.ena_cache, a.ena_sra_cache = plan_mod.ena_of(dec.plan)
            confirm_reused(a, dec.plan, fq, excl)
        else:
            print(f"[06_download] 下载计划 URL 已过 {plan_mod.PLAN_URL_TTL_H}h, 仅重新查询 URL ({len(runs)} runs)")
    if projects:
        layout.out(d, "run_list_expanded.txt").write_text("".join(x + "\n" for x in runs))
        if proj_rows:   # 项目展开拿到的完整 RunInfo (含 BioSample/SampleName/ScientificName/Library*/Platform/bases/size_MB) 一并落盘
            write_tsv(d / "runinfo_expanded.tsv", columns(proj_rows, first=("input_bioproject", "Run")), proj_rows)
        if not (a.check_only or a.dry_run):
            wanted = set(todo)
            mib = sum(int(num(r.get("size_MB"))) for r in proj_rows if r["Run"] in wanted)
            print(f"[06_download] 项目展开的待下载 run 共 {mib / 1024:.1f} GiB (RunInfo size_MB)")
            if mib / 1024 > a.confirm_gb:
                confirm_long_read(a, mib)

    if not a.check_only:
        summary_mod.preflight(a, runs, todo, len(runs) - len(todo), fq)
    merge_key = merge_meta = None
    if a.merge != "none":      # 缺 BioSample / BioProject 时在下载前就报错
        merge_key, merge_meta = merge.collect_meta(
            runs, a.merge, [proj_rows, getattr(a, "plan_meta", []), *merge.read_runinfo_files(d)])
    kf, env = None, None

    a.backend_name, a.tools = "kingfisher", {}
    if a.partial:
        a.backend_name, a.tools = "partial", backends.discover(a.conda_env or a.kingfisher_bin)
        print(f"[06_download] 部分下载: {a.partial.label}, 模式 {a.partial.mode} (不校验官方 MD5)")
    elif not a.check_only:
        kf = backends.kingfisher_path(a)
        a.tools = backends.discover(a.conda_env or a.kingfisher_bin)
        try:
            a.backend_name, how = backends.choose(a, a.tools, kf)
        except UsageError as e:
            print(f"[06_download] {e}")
            return 1
        print(f"[06_download] 下载后端: {a.backend_name} ({how}); 数据源: {a.source}")
        a.fallbacks = backends.fallbacks(a, a.tools, kf, a.backend_name)
        if a.fallbacks:
            print(f"[06_download] 失败回退顺序: {a.backend_name} -> {' -> '.join(a.fallbacks)}")
        if a.max_rate_bytes and a.backend_name in ("kingfisher", "sra-tools", "iseq"):
            print(f"[06_download] 后端 {a.backend_name} 忽略 --max-rate (只对 aria2 / axel / curl / wget 生效)", file=sys.stderr)
        if a.methods and a.backend_name != "kingfisher":
            print(f"[06_download] 后端 {a.backend_name} 忽略 -m {' '.join(a.methods)} (-m 只对 kingfisher 生效)", file=sys.stderr)
    if not a.check_only and a.backend_name == "kingfisher":
        if not kf:
            print("[06_download] 找不到 kingfisher. 安装: bash scripts/install_kingfisher.sh, 或 mamba create -n "
                  "kingfisher -c conda-forge -c bioconda kingfisher; 已装在别处用 --conda-env / --kingfisher-bin, 或 organise-sra config set conda_env <环境名或路径> / "
                  "organise-sra config set tools.kingfisher /path/to/kingfisher")
            return 1
        info = check(kf, probe=not a.no_check and not a.methods and not a.dry_run)
        env = info["_env"]
        a.ascp_key = a.ascp_key or config.tool_path("ascp_key") or info["ascp_key"]
        if not a.methods:
            a.methods = (auto_methods(info) if not a.no_check else []) or DEFAULT_METHODS
        print("[06_download] " + "\n   ".join(report(info)[:3]) + f"\n   使用方法: {' '.join(a.methods)}")
        if not info["methods_ok"]:
            print("[06_download] 警告: 没有检查到可用下载方法所需的程序 (fasterq-dump/curl/aria2c)")
    a.methods = a.methods or DEFAULT_METHODS
    for sub in ("", ".done", "logs"):
        (fq / sub).mkdir(parents=True, exist_ok=True)
    hist = layout.out(d, "download_history.tsv")
    if not hist.exists():
        hist.write_text("time\tRun\tevent\tmethod\tseconds\tnote\n")

    def history(run, event, method, sec, note):
        with LOCK, open(hist, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now():%F %T}\t{run}\t{event}\t{method}\t{sec}\t{note}\n")

    ran_batch = False
    if a.backend_name in downloaders.ENGINES and a.source in ("auto", "ena-fastq", "ena-sra") and not a.check_only:
        # ENA 文件信息在并发池之前批量查好
        need = [r for r in todo if (a.force or not (fq / ".done" / f"{r}.json").exists()) and r not in a.ena_cache]
        ran_batch = bool(need)
        try:
            nchunk = -(-len(need) // backends.ENA_CHUNK)
            cb, close = progress.query_progress("ENA 批量查询", nchunk)
            try:
                a.ena_cache.update(backends.ena_batch(need, sra=a.ena_sra_cache, progress=cb) if need else {})
            finally:
                close()
            print(f"[06_download] ENA 批量查询 {len(need)} 个 run (每批 {backends.ENA_CHUNK})")
        except OSError as e:
            print(f"[06_download] ENA 批量查询失败 ({e}); 改为每个 run 单独查询", file=sys.stderr)
    sizes = plan_mod.sizes_of(dec.plan) if dec.reused else {}
    sizes.update({r["Run"]: num(r.get("size_MB")) * 1024 ** 2 for r in proj_rows if r.get("size_MB")})
    for r in todo:
        if not sizes.get(r) and a.ena_cache.get(r):
            sizes[r] = sum(int(x[2] or 0) for x in a.ena_cache[r])
    if use_plan:
        save_plan(a, d, fq, inputs, dec, runs, projects, src_desc, sizes, proj_rows, excl, ran_batch)
    a.reporter = Reporter(todo, a.jobs, fq, sizes, backend=a.backend_name, source=a.source,
                          live=not getattr(a, "no_live", False))
    if a.max_consecutive_failures < 0:
        raise UsageError("--max-consecutive-failures 不能为负数 (0 = 不熔断)")
    pool_state = {}

    def flush_status(snap):
        """第二次 Ctrl-C 强退前: 落盘 download_status.tsv 并还原终端."""
        status.write_status(d, snap, runs, excl)
        a.reporter.__exit__(None, None, None)

    with a.reporter:
        rows, interrupted = run_pool(todo, lambda r: download_one(r, a, kf, env, fq, history), a.jobs, a.reporter,
                                     max_fail=a.max_consecutive_failures, state=pool_state, flush=flush_status)
    return status.finalize(a, d, fq, rows, runs, excl, src_desc, merge_key, merge_meta, interrupted,
                           pool_state.get("breaker"))
