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

from ...acquire import merge, partial
from ...acquire.choose import BACKENDS
from ...acquire.engine import run
from ...acquire.request import FORMATS, METHODS, OLD_METHODS
from ...acquire.sources.base import SOURCES
from ...acquire.transports.external import ENGINES
from ...catalog.source import add_file_argument, add_list_arguments, add_taxon_arguments
from ...core import config, progress, tool_env
from ...core.args import parse_strict
from ...core.paths import add_common
from ...curate import exportruns, selection
from ...taxonomy.wormsmap import add_worms_argument

DEFAULT_CONFIRM_GB = 200
CORE_DESTS = ("target", "taxon", "outdir", "formats", "type", "top", "worms", "merge", "head_gb", "dry_run", "force", "use_kingfisher", "use_native", "use_iseq", "backend")   # -h 精简帮助里列出的参数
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


class ConnectionsAction(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        setattr(namespace, self.dest, values)
        namespace.connections_forced = True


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
    dft = tool_env.DEFAULTS
    bk.add_argument("--source", choices=SOURCES, default="auto",
                    help="数据源 [auto: ena-fastq (ENA 的 fastq.gz) -> aws-http (NCBI SDL 的 S3 .sra, 官方 md5) -> ena-sra "
                         "(ENA 的 .sra) -> sra-tools (prefetch + fasterq-dump), 前一个没有该 run 才换下一个]. "
                         "aws-http / ena-sra 下完 .sra 用 fasterq-dump --split-3 + pigz 转 fastq.gz (显式指定而缺 "
                         "fasterq-dump 报错, auto 则跳过)")
    bk.add_argument("--downloader", choices=["auto", *ENGINES], default="auto",
                    help="HTTPS 下载引擎 [auto: aria2c > axel > curl > wget 取第一个装了的 (PATH 或 conda 环境); "
                         "kingfisher 排在 axel 之后, 给了 -m / --kingfisher-bin 时 kingfisher 优先]; 三个 HTTPS 数据源共用, "
                         "断点续传 (aria2 .aria2 / axel .st / curl -C - / wget -c), 完整但校验失败的文件删后重下")
    bk.add_argument("--min-speed", default=dft["min_speed"], metavar="SPEED",
                    help="慢速熔断: 低于此速率 (如 200K / 1M, 字节/秒) 持续 --min-speed-time 秒就放弃当前源, 立刻换回退链下一个源; "
                         f"[默认 {dft['min_speed']}]; 0 / off 关闭. aria2c 的慢速阈值按连接均分")
    bk.add_argument("--min-speed-time", type=int, default=dft["min_speed_time"], metavar="SEC",
                    help=f"--min-speed 的时间窗 (秒) [{dft['min_speed_time']}]")
    bk.add_argument("--max-rate", help="每个下载进程的限速, 如 50M / 500K / 1G (字节/秒); 总限速约等于 -j x --max-rate; "
                                       "只对 aria2 / axel / curl / wget 生效 [不限]")
    bk.add_argument("--backend", choices=["auto", *BACKENDS], default="auto",
                    help="公开参数 (--native / --kingfisher / --iseq 是它的快捷开关; 取值来自后端注册表) (iseq = 调用 iseq -i RUN -g, 路径可由 config 的 tools.iseq 指定): aria2 / axel / curl / wget = --source auto --downloader 该引擎; sra-tools = "
                         "--source sra-tools; kingfisher = 独立后端 (-m 选方法, 自动顺序 aws-http > prefetch > ena-ftp > "
                         "ena-ascp). 显式给出且与显式 --source / --downloader 冲突时报错 [auto]")
    bk.add_argument("--native", dest="use_native", action="store_true",
                    help="等价 --backend native (原生直连: --source 数据源链 + HTTPS 引擎; 与 --kingfisher / --iseq 互斥)")
    bk.add_argument("--iseq", dest="use_iseq", action="store_true",
                    help="等价 --backend iseq (调用 iseq -i RUN -g; 与 --native / --kingfisher 互斥)")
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
    kfo.add_argument("--download-threads", dest="connections", type=int, action=ConnectionsAction, default=dft["connections"],
                     help=f"aria2c / axel 单文件连接数 (上限 16); 总连接数约 -j x 本值 [{dft['connections']}]")
    kfo.add_argument("--connections", dest="connections", type=int, action=ConnectionsAction, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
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
    run.add_argument("--proxy-fallback-direct", action="store_true",
                     help="auto 策略下，代理连接均被拒时允许本进程回退为直连 [默认关闭]")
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
    args = parse_strict(argv, add_arguments, "download")
    live = progress.live_output.set(progress.live_output.get() and not args.no_live)
    try:
        return run(args, eutils=eutils)
    finally:
        progress.live_output.reset(live)
