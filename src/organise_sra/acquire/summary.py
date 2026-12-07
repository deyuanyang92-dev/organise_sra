"""download 开始前的两段回显: 环境能力摘要 (体检缓存失效时才打印) 与本次生效的配置摘要. -q 时都不打印."""
from ..core import network, progress
from ..core.paths import emit
from ..ncbi.eutils import load_identity
from . import envprobe
from .formats import sra_only
from .sources.base import effective_chain
from .transports.base import connection_count

ENGINE_EXE = (("aria2", "aria2c"), ("axel", "axel"), ("curl", "curl"), ("wget", "wget"))


def run_preview(todo, sizes, plan):
    if not todo:
        return
    lines = [f"  {run:<14} {progress.fmt_size(sizes.get(run))}" for run in todo[:20]]
    if len(todo) > 20:
        lines.append("  ...")
    lines.append(f"[06_download] 待处理 {len(todo)} 个 run（? 表示大小未知）" + (f" | 清单或计划 {plan}" if plan else ""))
    emit(lines)


def _ready(info, name):
    return bool(info and info["tools"].get(name, {}).get("ready"))


def source_chain(a, info):
    """-> (可用数据源, [(被跳过的源, 原因)])."""
    names = effective_chain(a)
    engine = any(_ready(info, e) for e in ("aria2c", "axel", "curl", "wget"))
    need_fq = not sra_only(a)
    use, skip = [], []
    for s in names:
        miss = []
        if s in ("ena-fastq", "aws-http", "ena-sra") and not engine:
            miss.append("无下载引擎")
        if s in ("aws-http", "ena-sra", "sra-tools") and need_fq and not _ready(info, "fasterq-dump"):
            miss.append("无 fasterq-dump")
        if s == "sra-tools" and not _ready(info, "prefetch"):
            miss.append("无 prefetch")
        (skip if miss else use).append(s if not miss else (s, "、".join(miss)))
    return use, skip


def engine_chain(a, info):
    pick = [(n, e) for n, e in ENGINE_EXE if a.downloader in ("auto", None) or a.downloader == n]
    use = [e for _, e in pick if _ready(info, e)]
    skip = [e for _, e in pick if not _ready(info, e)]
    return use, skip


def config_lines(a, runs, todo, excluded, info, fq):
    """生效配置摘要 (3-6 行); API key 只显示是否配置, 绝不输出值."""
    nproj = len(getattr(a, "bioprojects", None) or [])
    out = [f"目标   : {(f'{nproj} BioProject / ' if nproj else '')}{len(runs)} run -> {fq}"]
    flt = [f"{k} {v}" for k, v in (("--type", a.type), ("--platform", a.platform), ("--max-project-gb", a.max_gb),
                                   ("--max-run-gb", a.max_run_gb), ("--long-read", a.long_read)) if v]
    if flt:
        out.append(f"筛选   : {'  '.join(flt)}  (待下载 {len(todo)}, 已排除 {excluded})")
    use, skip = source_chain(a, info)
    out.append("数据源 : " + (" > ".join(use) or "无") + (
        "   (跳过: " + "; ".join(f"{s} {why}" for s, why in skip) + ")" if skip else ""))
    use, skip = engine_chain(a, info)
    out.append("后端   : " + (" > ".join(use) or "无") + (
        "   (跳过: " + " ".join(f"{e} 未安装" for e in skip) + ")" if skip else ""))
    transport = a.backend if a.backend in ("aria2", "axel", "curl", "wget", "urllib") else a.downloader
    if transport in ("auto", None):
        transport = next((n for n, exe in ENGINE_EXE if _ready(info, exe)), "urllib")
    forced = getattr(a, "connections_forced", False)
    counts = {src: connection_count(transport, a.connections, src, forced)
              for src in effective_chain(a) if src != "sra-tools"}
    links = ", ".join(f"{src}={count}" for src, count in counts.items())
    out.append(f"并发   : -j {a.jobs}  线程 {a.threads}  单文件连接 {links or a.connections}  限速 {a.max_rate or '无'}  "
               f"重试 {a.retries}  磁盘余量 >={a.min_free_gb:g} GiB")
    key = load_identity(getattr(a, "email", None), getattr(a, "api_key", None))[1]
    out.append(f"网络   : 代理 {network.current_policy()}  NCBI API key {'已配置' if key else '未配置'}")
    return out


def preflight(a, runs, todo, excluded, fq):
    """体检 (缓存有效则不重测, 也不打印能力摘要) + 配置摘要. 体检出任何异常都不影响下载."""
    try:
        info = envprobe.probe(a.conda_env or a.kingfisher_bin)
    except Exception:       # noqa: BLE001 - 体检是辅助信息, 绝不能让下载失败
        return None
    if info.get("fresh"):
        emit(["[06_download] " + envprobe.capability_lines(info)[0],
              *envprobe.capability_lines(info)[1:]])
    emit(["[06_download] " + x if i == 0 else "   " + x for i, x in enumerate(config_lines(a, runs, todo, excluded, info, fq))])
    return info
