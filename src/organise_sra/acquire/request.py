"""download 请求校验 (纯函数: 常量、TARGET 展开、--kingfisher 标志解析; 不碰网络和文件系统以外的任何步骤)."""
import sys
from pathlib import Path

from ..catalog import source
from ..core import layout
from ..core.exceptions import UsageError
from ..core.io.intable import classify, split_cell

# 不给 -m 时自动: 检查各方法所需程序 (tools.py), 按 ena-ascp > aws-http > prefetch > ena-ftp 取可用的;
# ena-ascp 只在 ascp + 可用密钥 + EBI 33001 可达时加入. 2026-10-28 本机实测 (SRR12118866, 经 http 代理):
# aws-http 18 s, prefetch 27 s, ena-ftp 102 s, ena-ascp 直连被阻断. 详见 docs/kingfisher.md
DEFAULT_METHODS = ["aws-http", "prefetch", "ena-ftp"]      # 检查失败时的回退
OLD_METHODS = ["aws-http", "aws-cp", "gcp-cp", "ena-ascp", "ena-ftp", "prefetch"]   # 旧脚本默认
METHODS = ["aws-http", "prefetch", "aws-cp", "gcp-cp", "ena-ascp", "ena-ftp", "ngdc-ascp", "ngdc-http"]
FORMATS = ["sra", "fastq", "fastq.gz", "fasta", "fasta.gz"]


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


SHORTCUTS = {"native": "use_native", "kingfisher": "use_kingfisher", "iseq": "use_iseq"}


def resolve_backend_flags(a):
    """--native / --kingfisher / --iseq = --backend 该后端 (幂等, 三者互斥); 与显式 --backend <其它> 冲突 -> UsageError.
    kingfisher / iseq 自带数据源, 不能与 --source / --downloader 同用; native 可以 (它们就是 native 的参数)."""
    given = [n for n, dest in SHORTCUTS.items() if getattr(a, dest, False)]
    if not given:
        return
    if len(given) > 1:
        raise UsageError("--" + " / --".join(given) + " 互斥, 只能选一个")
    name = given[0]
    if a.backend not in ("auto", name):
        raise UsageError(f"--{name} 与 --backend {a.backend} 冲突")
    if name != "native":
        for opt in ("source", "downloader"):
            if getattr(a, opt, "auto") != "auto":
                raise UsageError(f"--{name} 不能与 --{opt} {getattr(a, opt)} 同用 ({name} 自带数据源与下载方法)")
    a.backend = name


def planned(a):
    """是否走 "先算计划再下载" 的模式 (--long-read / --type / --max-gb / --max-run-gb 任一)."""
    return bool(a.long_read or a.type or a.platform or a.max_gb is not None or a.max_run_gb is not None)
