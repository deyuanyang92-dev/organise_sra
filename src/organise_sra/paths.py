"""各步骤共用: 命令行公共参数、输出目录、日期、NCBI 身份、终端摘要."""
import datetime
import os
from pathlib import Path

from . import runlog
from .ncbi.eutils import load_identity


def today():
    """今天的日期 (YYYY-MM-DD); 环境变量 ORGANISE_SRA_TODAY 可固定它 (测试用)."""
    return os.environ.get("ORGANISE_SRA_TODAY") or datetime.date.today().isoformat()


def add_common(p):
    p.add_argument("taxon", help="类群名 (如 Polynoidae); --runs/--runinfo-file 模式下作项目名")
    p.add_argument("-o", "--outdir", help="输出目录, 默认 ./<taxon>_sra")
    p.add_argument("--report-dir", help="Excel 输出目录, 默认同 --outdir")
    add_ncbi(p, taxon=False)


def add_ncbi(p, taxon=True):
    """NCBI 身份与连接选项; taxon=True 时也加类群位置参数 (没有项目目录的命令用)."""
    if taxon:
        p.add_argument("taxon", help="类群名 (如 Polynoidae) 或项目名")
    p.add_argument("--email", help="NCBI 联系邮箱 (也可用 NCBI_EMAIL)")
    p.add_argument("--api-key", help="NCBI API key, 有 key 快 3 倍 (也可用 NCBI_API_KEY)")
    p.add_argument("--ncbi-proxy", choices=["auto", "direct", "env"],
                   help="连 NCBI: auto 先试直连 (默认), direct 不走代理, env 用 http(s)_proxy (也可 ORGANISE_SRA_PROXY)")


def data_dir(a):
    d = Path(a.outdir or f"{a.taxon}_sra")
    d.mkdir(parents=True, exist_ok=True)
    runlog.params(a)
    return d


def report_dir(a):
    if not a.report_dir:
        return data_dir(a)
    d = Path(a.report_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d


def identity(a):
    if getattr(a, "ncbi_proxy", None):
        import os
        os.environ["ORGANISE_SRA_PROXY"] = a.ncbi_proxy
    return load_identity(a.email, a.api_key)


_QUIET = False


def set_quiet(on):
    global _QUIET
    _QUIET = bool(on)


def summary(step, lines):
    """每个步骤结束时打印的简短摘要 (≤5 行); -q 时不打印."""
    if _QUIET:
        return
    print(f"[{step}] " + lines[0])
    for x in lines[1:5]:
        print("   " + x)
