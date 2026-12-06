"""环境体检: 检查下载要用的外部工具 (路径、版本、可用性), 并回显配置文件状态.

  organise-sra doctor                 # 强制重测并打印; 配置只列非默认键
  organise-sra doctor --all-config    # 展开 download 段全部键 (含默认值)
  organise-sra doctor --conda-env kf2 # 到指定 conda 环境里找工具
  organise-sra doctor --benchmark     # 实测各 HTTP 数据源速率与 aria2c 多连接增益, 打印推荐回退链 (不改配置)
  organise-sra doctor --benchmark --apply   # 同上, 并把推荐写进 config.json (native.sources 等)
下载命令也可用 download --check-env 做同样的检查. 结果缓存在 <缓存目录>/env_probe.json (6 小时).
"""
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

from ..core import config, debug, network, tool_env
from ..core.args import parse_strict
from ..core.exceptions import UsageError
from ..core.tool_env import DOWNLOAD_DEFAULTS
from ..ncbi.eutils import identity_sources, mask_key
from . import benchmark, envprobe
from .backends import kingfisher
from .registry import REGISTRY


def add_arguments(p):
    p.add_argument("--conda-env", "--conda_env", help="到这个 conda 环境名或目录里找工具")
    p.add_argument("--kingfisher-bin", help="kingfisher 可执行文件或其环境目录 (其环境也会被搜索)")
    p.add_argument("--all-config", action="store_true", help="展开 download 段全部键 (默认只列非默认键)")
    p.add_argument("--no-probe", action="store_true", help="不试下载 ascp (可用性未知时不启用 ena-ascp)")
    p.add_argument("--reprobe", action="store_true", help=f"忽略 {kingfisher.PROBE_HOURS} 小时内的 ascp 试下载结果, 重新测")
    p.add_argument("--json", action="store_true", help="以 JSON 输出下载方法检查结果 (不含配置回显)")
    bm = p.add_argument_group("测速 (只在显式给 --benchmark 时联网, download 不会自动测速)")
    bm.add_argument("--benchmark", action="store_true", help="实测 ena-fastq / aws-http / ena-sra 的真实吞吐 (Range 读入内存丢弃, 不写盘) "
                    "与 aria2c 单 / 多连接增益, 打印排序与推荐回退链")
    bm.add_argument("--apply", action="store_true", help="把测速推荐写进 config.json (native.sources / kingfisher.methods / "
                    "native.transport / native.benchmark_at); 不加则只打印")
    bm.add_argument("--run", default=benchmark.DEFAULT_RUN, metavar="SRR", help="测速用的 Run [%(default)s]")
    bm.add_argument("--mb", type=float, default=benchmark.DEFAULT_MB, help="每个源读多少 MiB [%(default)s]")
    bm.add_argument("--timeout", type=float, default=benchmark.DEFAULT_TIMEOUT, help="每个源的超时秒数 [%(default)s]")


def config_lines(all_config=False):
    """配置回显: 路径、非默认键 (或全部键)、脱敏状态. 绝不输出 API key 的值."""
    p = config.path()
    lines = [f"配置文件: {p}" + ("" if p.is_file() else " (不存在, 全部用内置默认值)")]
    cfg = config.read()
    dl, tools = cfg["download"], cfg["tools"]
    if all_config:
        for k in config.DOWNLOAD_KEYS:
            mark = "*" if k in dl and dl[k] != DOWNLOAD_DEFAULTS.get(k) else " "
            lines.append(f" {mark} download.{k} = {dl.get(k, DOWNLOAD_DEFAULTS.get(k))!r}")
    else:
        changed = {k: v for k, v in dl.items() if v != DOWNLOAD_DEFAULTS.get(k)}
        lines += [f"  download.{k} = {v!r}" for k, v in changed.items()] or ["  (download 段全部为默认值)"]
    lines += [f"  tools.{k} = {v}" for k, v in tools.items() if v.strip()]
    ids = identity_sources()
    (email, esrc), (key, ksrc) = ids["email"], ids["api_key"]
    lines.append(f"  NCBI email  : {email or '未配置'} [{esrc}]")
    lines.append(f"  NCBI api_key: {'已配置 ' + mask_key(key) if key else '未配置'} [{ksrc}]")
    if not email:
        lines.append("  提示: 未配置邮箱; NCBI 建议提供联系邮箱: organise-sra config set ncbi.email you@example.org")
    return lines


def _env_of(path):
    """kingfisher 可执行文件 -> (环境名, 前缀目录); 不在 <prefix>/bin/ 下则 (None, None)."""
    path = Path(path) if path else None
    if path and path.parent.name == "bin":
        return path.parent.parent.name, path.parent.parent
    return None, None


def resolution_lines(conda_env=None, kingfisher_bin=None):
    """默认后端与 conda_env 的解析来源 (命令行 / config / 自动查找), 自动找到时标出环境名与前缀."""
    dl = config.read()["download"]
    cfg_be = dl.get("backend")
    lines = ["默认下载后端: " + (f"{cfg_be} [config]" if cfg_be else "auto [default]")]
    cfg_env = dl.get("conda_env")
    env, src = (conda_env, "命令行") if conda_env else ((cfg_env, "config") if cfg_env else (None, None))
    if env:
        pre = tool_env.env_prefix(env)
        lines.append(f"conda_env: {env} [{src}] → {pre if pre else '找不到 (查过 ' + ', '.join(str(b) for b in tool_env.conda_bases()) + ', conda info --base)'}")
        kf = (pre / "bin" / "kingfisher") if pre else None
        if kf is not None:
            lines.append(f"  bin/kingfisher: {kf} [{'可执行' if kf.is_file() and os.access(kf, os.X_OK) else '不存在或不可执行'}]")
        return lines
    try:
        found = kingfisher.find_kingfisher(kingfisher_bin or dl.get("kingfisher_bin"), None)
    except Exception:
        found = None
    name, pre = _env_of(found)
    if name:
        lines.append(f"conda_env: 未配置, 自动查找 → {name} ({pre})")
    else:
        lines.append("conda_env: 未配置 (自动查找未命中; 指定: organise-sra config set conda_env <环境名或路径>)")
    return lines


def backend_lines(conda_env=None, kingfisher_bin=None):
    """三个下载后端 (native / kingfisher / iseq) 平级各一段, 每个只出现一次: 状态、路径、版本、配置来源."""
    dl = config.read()["download"]
    a = SimpleNamespace(conda_env=conda_env, kingfisher_bin=kingfisher_bin, tools=tool_env.discover(conda_env or kingfisher_bin))
    lines = ["下载后端 (--backend / --native / --kingfisher / --iseq):"]
    for name in ("native", "kingfisher", "iseq", *sorted(set(REGISTRY) - {"native", "kingfisher", "iseq"})):
        p = REGISTRY[name].probe(a)
        lines.append(f"  {'✓' if p.ok else '✗'} {name:<10} {p.path or '未找到'}  {p.version}".rstrip())
        lines += [f"      {x}" for x in p.detail if not x.startswith(f"{name}:")]
        lines += [f"      安装: {h}" for h in p.hints]
        if name == "kingfisher" and kingfisher_bin:
            lines.append(f"      路径来源: --kingfisher-bin {kingfisher_bin}")
        elif name == "kingfisher" and dl.get("kingfisher_bin"):
            lines.append(f"      路径来源: config download.kingfisher_bin = {dl['kingfisher_bin']}")
        elif name == "iseq" and config.read()["tools"].get("iseq", "").strip():
            lines.append(f"      路径来源: config tools.iseq = {config.read()['tools']['iseq']}")
    lines.append("  · native 原生 ascp 传输: 未启用 (只预留接口, 现用 kingfisher 的 ascp)")
    return lines


def report(hint=None, all_config=False, refresh=True, conda_env=None, kingfisher_bin=None):
    info = envprobe.probe(hint, refresh=refresh)
    lines = [f"环境体检 (缓存 {envprobe.cache_path()})", *envprobe.tool_lines(info), envprobe.ascp_line(info)]
    miss = sorted({envprobe.HINTS[n] for n, v in info["tools"].items() if not v["ready"] and n in envprobe.HINTS})
    if miss:
        lines.append("安装缺失: mamba install -c bioconda -c conda-forge " + " ".join(miss))
    mkfg = Path.home() / ".ncbi" / "user-settings.mkfg"
    proxy_setting = debug.sratoolkit_proxy_setting()
    try:
        proxy_status = network.status()
    except OSError as exc:
        proxy_status = {"policy": config.read().get("network", {}).get("proxy", "auto"),
                        "probe": f"unavailable: {type(exc).__name__}: {exc}"}
    lines += [f"网络代理: {debug.sanitize(proxy_status)}", f"SRA Toolkit /http/proxy/enabled: {proxy_setting} ({mkfg})"]
    configured_proxy = config.read().get("network", {}).get("proxy", "auto")
    lines.append(f"network.proxy: {debug.sanitize(configured_proxy)} [config/default]")
    configured_ipv4 = config.read().get("network", {}).get("ipv4_only", "auto")
    lines.append(f"network.ipv4_only: {configured_ipv4} [config/default]")
    if debug.ENABLED:
        debug.emit(f"doctor network diagnostics: {debug.proxy_snapshot(network.status())}; NCBI toolkit proxy enabled={proxy_setting}")
    return lines + backend_lines(conda_env, kingfisher_bin) + resolution_lines(conda_env, kingfisher_bin) + config_lines(all_config)


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "doctor"))


GENERIC_DOWNLOADERS = ("aria2c", "curl", "wget", "axel")


def has_download_means(info, env_info=None):
    """是否有任何可用下载手段: kingfisher 的方法、aria2c/curl/wget/axel, 或内置 urllib (始终可用)."""
    if info.get("kingfisher") and info.get("methods_ok"):
        return True
    tools = (env_info or {}).get("tools", {})
    if any(tools.get(t, {}).get("ready") for t in GENERIC_DOWNLOADERS):
        return True
    return True                              # urllib 兜底引擎随 Python 自带


def run_benchmark(a):
    """doctor --benchmark: 测速 + 排序 (+ --apply 写回). 退出码: 至少一个 HTTP 源可用 0, 否则 1."""
    if not all(math.isfinite(value) and value > 0 for value in (a.mb, a.timeout)):
        raise UsageError("--mb 与 --timeout 必须为有限正数")
    config.read()                                   # 配置文件有错先报 (退出码 2), 不白测
    rows = benchmark.run_sources(a.run, a.mb, a.timeout)
    comp = benchmark.compare_connections(rows)
    rec = benchmark.recommend(rows, comp)
    print("\n".join(benchmark.format_report(a.run, a.mb, a.timeout, rows, comp, rec)))
    ok = any(r["status"] == "ok" for r in rows)
    if a.apply and ok:
        print("\n".join(benchmark.apply_recommendation(rec)))
    elif a.apply:
        print("没有可用的 HTTP 源, 不写配置")
    else:
        print("(未加 --apply, 配置未改动)")
    return 0 if ok else 1


def run(a):
    """体检 + 下载方法检查. 退出码: 有任一可用下载手段即 0 (kingfisher 只是可选后端)."""
    if a.apply and not a.benchmark:
        raise UsageError("--apply 只能与 --benchmark 同用")
    if a.benchmark:
        return run_benchmark(a)
    info = kingfisher.check(kingfisher.find_kingfisher(a.kingfisher_bin, a.conda_env),
                            probe=not a.no_probe, refresh=a.reprobe)
    ok = has_download_means(info, envprobe.probe(a.conda_env or a.kingfisher_bin))
    if a.json:
        print(json.dumps({k: v for k, v in info.items() if not k.startswith("_")}, ensure_ascii=False, indent=1))
        return 0 if ok else 1
    print("\n".join(report(a.conda_env or a.kingfisher_bin, a.all_config, conda_env=a.conda_env,
                           kingfisher_bin=a.kingfisher_bin)))
    return 0 if ok else 1
