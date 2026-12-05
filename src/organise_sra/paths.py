"""各步骤共用: 命令行公共参数、输出目录、日期、NCBI 身份、终端摘要."""
import datetime
import os
from pathlib import Path

from . import layout, project, runlog
from .exceptions import UsageError
from .ncbi.eutils import load_identity


def today():
    """今天的日期 (YYYY-MM-DD); 环境变量 ORGANISE_SRA_TODAY 可固定它 (测试用)."""
    return os.environ.get("ORGANISE_SRA_TODAY") or datetime.date.today().isoformat()


def add_name(p):
    p.add_argument("--name", help="项目名, 只用于输出目录 (默认 ./<name>_sra) 与文件名; 缺省取 --taxon、"
                                  "清单文件名或第一个项目号")


def add_project_dir(p):
    """已有项目目录的命令: 目录作位置参数 (organise-sra select Annelida_sra); --name / -o 仍可用."""
    p.add_argument("project_dir", nargs="?", help="项目目录, 如 Annelida_sra (缺省: 当前目录是项目目录时用它; 也可用 --name / -o)")


def add_common(p):
    add_name(p)
    p.add_argument("-o", "--outdir", "--output-directory", dest="outdir", help="输出目录, 默认 ./<name>_sra (清单模式 --runs/-r/-p 为当前目录)")
    p.add_argument("--report-dir", help="Excel 输出目录, 默认 <outdir>/reports")
    add_ncbi(p)


def add_format(p):
    """报告输出格式 (reports/ 下的交付表); 数据 TSV 不受影响, 始终写."""
    p.add_argument("--report-format", choices=["xlsx", "tsv", "csv", "all"], default="xlsx",
                   help="reports/ 下交付表的格式: xlsx、tsv、csv 或 all (多工作表时 tsv/csv 每表一个文件) [%(default)s]")


def add_ncbi(p):
    """NCBI 身份与连接选项."""
    p.add_argument("--email", help="NCBI 联系邮箱 (也可用 NCBI_EMAIL)")
    p.add_argument("--api-key", help="NCBI API key, 有 key 快 3 倍 (也可用 NCBI_API_KEY)")
    p.add_argument("--ncbi-proxy", choices=["auto", "direct", "env"],
                   help="连 NCBI: auto 先试直连 (默认), direct 不走代理, env 用 http(s)_proxy (也可 ORGANISE_SRA_PROXY)")


def name_of(a):
    """项目名: --name > --taxon > --taxid > --runs/--runinfo-file 的文件名 > 第一个项目号 > runs (只给 -r) > -o 目录名."""
    g = lambda k: getattr(a, k, None)  # noqa: E731
    if g("name"):
        return g("name")
    if g("taxon"):
        return g("taxon")
    if g("taxid"):
        return f"taxid{g('taxid')}"
    for k in ("runs", "runinfo_file"):
        if g(k):
            return Path(g(k)).stem
    if g("bioprojects"):
        return g("bioprojects")[0].upper()
    if g("run_identifiers"):
        return "runs"
    for k in ("outdir", "project_dir"):
        if g(k):
            n = Path(g(k)).resolve().name
            return n[:-4] if n.endswith("_sra") else n
    found = project.detect()
    if found is not None:
        return project.name_of(found)
    raise UsageError("没有项目名: 请给 --name、--taxon、--taxid、--runs、--runinfo-file、-p 或 -o")


def list_mode(a):
    """清单模式: 输入是 --runs / -r / -p (不是类群检索, 也不是 --runinfo-file)."""
    g = lambda k: getattr(a, k, None)  # noqa: E731
    return bool(g("runs") or g("run_identifiers") or g("bioprojects")) and not (
        g("taxon") or g("taxid") or g("query") or g("runinfo_file"))


def _has_name(a):
    """命令行里有没有能推出项目名的参数 (没有时 outdir_of 才去找已有的项目目录)."""
    return any(getattr(a, k, None) for k in ("name", "taxon", "taxid", "runs", "runinfo_file", "bioprojects",
                                             "run_identifiers"))


def outdir_of(a):
    """-o 缺省: 类群模式 ./<name>_sra; 清单模式 (--runs/-r/-p) 为当前目录."""
    if a.outdir:
        return Path(a.outdir)
    if getattr(a, "project_dir", None):
        return Path(a.project_dir)
    if list_mode(a):
        return Path(".")
    if not _has_name(a):
        found = project.detect()
        if found is not None:
            return found
    return Path(f"{name_of(a)}_sra")


def data_dir(a):
    d = outdir_of(a)
    d.mkdir(parents=True, exist_ok=True)
    runlog.params(a)
    return d


def report_dir(a):
    d = Path(a.report_dir) if a.report_dir else data_dir(a) / layout.REPORTS
    d.mkdir(parents=True, exist_ok=True)
    return d


def identity(a):
    if getattr(a, "ncbi_proxy", None):
        os.environ["ORGANISE_SRA_PROXY"] = a.ncbi_proxy
    return load_identity(a.email, a.api_key)


_QUIET = False


def set_quiet(on):
    global _QUIET
    _QUIET = bool(on)


def emit(lines):
    """逐行打印 (-q 时不打印)."""
    if not _QUIET:
        for x in lines:
            print(x)


def summary(step, lines):
    """每个步骤结束时打印的简短摘要 (≤5 行); -q 时不打印."""
    if _QUIET:
        return
    print(f"[{step}] " + lines[0])
    for x in lines[1:5]:
        print("   " + x)
