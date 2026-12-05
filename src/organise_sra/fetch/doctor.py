"""环境体检: 检查下载要用的外部工具 (路径、版本、可用性), 并回显配置文件状态.

  organise-sra doctor                 # 强制重测并打印; 配置只列非默认键
  organise-sra doctor --all-config    # 展开 download 段全部键 (含默认值)
  organise-sra doctor --conda-env kf2 # 到指定 conda 环境里找工具
下载命令也可用 download --check-env 做同样的检查. 结果缓存在 <缓存目录>/env_probe.json (6 小时).
"""
from ..cli.parser import parse_strict
from ..ncbi.eutils import identity_sources, mask_key
from . import backends, config, envprobe

DOWNLOAD_DEFAULTS = {**backends.DEFAULTS, "source": "auto", "downloader": "auto", "backend": "auto",
                     "formats": ["fastq.gz"], "methods": None, "backend_args": [], "fasterq_args": []}


def add_arguments(p):
    p.add_argument("--conda-env", "--conda_env", help="到这个 conda 环境名或目录里找工具")
    p.add_argument("--kingfisher-bin", help="kingfisher 可执行文件或其环境目录 (其环境也会被搜索)")
    p.add_argument("--all-config", action="store_true", help="展开 download 段全部键 (默认只列非默认键)")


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


def report(hint=None, all_config=False, refresh=True):
    info = envprobe.probe(hint, refresh=refresh)
    lines = [f"环境体检 (缓存 {envprobe.cache_path()})", *envprobe.tool_lines(info), envprobe.ascp_line(info)]
    miss = sorted({envprobe.HINTS[n] for n, v in info["tools"].items() if not v["ready"] and n in envprobe.HINTS})
    if miss:
        lines.append("安装缺失: mamba install -c bioconda -c conda-forge " + " ".join(miss))
    return lines + config_lines(all_config)


def main(argv):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "doctor"))


def run(a):
    print("\n".join(report(a.conda_env or a.kingfisher_bin, a.all_config)))
    return 0
