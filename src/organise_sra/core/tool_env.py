"""外部工具的发现与环境 (download / doctor / config 共用; 不依赖 fetch/ 与 reports/).

顺序: config.json 的 tools.<名> -> PATH -> conda 环境 (先名为 srabench / kingfisher / iseq 的, 再其余).
DEFAULTS / DOWNLOAD_DEFAULTS: 下载命令行参数的内置默认值 (可被 config.json 覆盖, 见 config.py).
"""
import os
import shutil
import subprocess
from pathlib import Path

from . import config, procs

CONDA_BASES = ("~/miniforge3", "~/mambaforge", "~/miniconda3", "~/anaconda3", "/opt/conda")
NAMED_ENVS = ("srabench", "kingfisher", "iseq")        # 先查这几个名字的 conda 环境, 再扫全部环境
TOOLS = ("aria2c", "axel", "curl", "wget", "prefetch", "fasterq-dump", "pigz", "gzip", "iseq")
# 2026-10-28 实测: kingfisher 自带的 asperaweb_id_dsa.openssh 被 EBI 拒绝 (Permission denied);
# Aspera Transfer SDK (ascli config ascp install) 的 aspera_bypass_rsa.pem 可通过认证
ASCP_KEYS = ("~/.aspera/sdk/aspera_bypass_rsa.pem", "~/.aspera/connect/etc/aspera_bypass_rsa.pem",
             "~/.aspera/connect/etc/asperaweb_id_dsa.openssh")
# 所有默认值集中在这里 (2026-12-05 用户定: 不散落硬编码). 命令行参数默认取自 DEFAULTS
DEFAULTS = {
    "jobs": 4,                 # -j  并行 run 数
    "threads": 8,              # -t  单 run CPU 线程: fasterq-dump -e, pigz -p, kingfisher -t / --download-threads
    "connections": 4,          # --connections  aria2c / axel 单文件连接数; 4 个 run x 4 = 16, 避免 ENA 限流
    "retries": 1,              # --retries
    "min_free_gb": 50,         # --min-free-gb
    "min_speed_time": 30,      # --min-speed-time  慢速熔断的时间窗 (秒)
}
# download 段全部键的内置默认 (config show / doctor 回显用, 不必建 download 解析器)
DOWNLOAD_DEFAULTS = {**DEFAULTS, "source": "auto", "downloader": "auto", "backend": "auto", "conda_env": None,
                     "kingfisher_bin": None, "max_rate": None, "outdir": None,
                     "formats": ["fastq.gz"], "methods": None, "backend_args": [], "fasterq_args": [],
                     "sources": None, "benchmark_at": None, "min_speed": ""}


def conda_bases():
    out = []
    for k in ("CONDA_EXE", "MAMBA_EXE"):
        if os.environ.get(k):
            out.append(Path(os.environ[k]).resolve().parent.parent)
    if os.environ.get("CONDA_PREFIX"):
        p = Path(os.environ["CONDA_PREFIX"])
        out.append(p.parent.parent if p.parent.name == "envs" else p)
    out += [Path(b).expanduser() for b in CONDA_BASES]
    return list(dict.fromkeys(out))


_INFO_BASE = []  # type: list   # conda info --base 的结果缓存 (进程内只问一次)


def conda_info_base():
    """固定目录都找不到环境时的最后手段: 问 conda 本身 (`conda info --base`). 失败 / 超时 -> None, 不抛错."""
    if _INFO_BASE:
        return _INFO_BASE[0]
    res = None
    exes = [os.environ.get(k) for k in ("CONDA_EXE", "MAMBA_EXE")] + [shutil.which("conda"), shutil.which("mamba")]
    for exe in dict.fromkeys(e for e in exes if e):
        try:
            r = procs.capture([exe, "info", "--base"], timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        line = r.stdout.strip().splitlines()[-1].strip() if r.returncode == 0 and r.stdout.strip() else ""
        if line and Path(line).is_dir():
            res = Path(line)
            break
    _INFO_BASE.append(res)
    return res


def env_prefix(name):
    """conda 环境名 -> 目录 (找不到返回 None). 名字含 / 时当作路径; 固定目录找不到再试 conda info --base."""
    if "/" in name:
        p = Path(name).expanduser()
        return p if p.is_dir() else None
    for b in conda_bases():
        p = b / "envs" / name
        if (p / "bin").is_dir():
            return p
    b = conda_info_base()
    if b is not None and (b / "envs" / name / "bin").is_dir():
        return b / "envs" / name
    return None


def ascp_key():
    for k in ASCP_KEYS:
        p = Path(k).expanduser()
        if p.is_file():
            return str(p)
    return None


def find_tool(name, hint=None):
    """config.json 的 tools.<名> -> PATH -> hint 环境目录 (--conda-env / --kingfisher-bin) -> 名为 srabench / kingfisher / iseq
    的 conda 环境 -> 其余环境."""
    p = (os.environ.get("KINGFISHER") if name == "kingfisher" else None) or config.tool_path(name) or shutil.which(name)
    if p and not (Path(p).is_file() and os.access(p, os.X_OK)):
        p = None
    if p:
        return p
    dirs = []
    if hint:
        h = Path(hint).expanduser()
        dirs.append(h if h.is_dir() and (h / "bin").is_dir() else h.parent.parent)
    for b in conda_bases():
        dirs += [b / "envs" / n for n in NAMED_ENVS]
    for b in conda_bases():
        if (b / "envs").is_dir():
            dirs += sorted((b / "envs").iterdir())
    for d in dirs:
        c = d / "bin" / name
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def discover(hint=None):
    """-> {程序名: 路径或 None}."""
    return {t: find_tool(t, hint) for t in TOOLS}


def subprocess_env(exe, conda_prefix=False):
    """子进程环境: 把 exe 所在目录放到 PATH 最前 (等同 conda activate); socks 形式 all_proxy 去掉 (aria2c 不支持).
    conda_prefix=True (kingfisher): 另设 CONDA_PREFIX, 并把 ~/.aspera/sdk 等含 ascp 的目录加进 PATH."""
    env = dict(os.environ)
    bin_dir = str(Path(exe).parent)
    dirs = list(dict.fromkeys([bin_dir, *config.tool_dirs()]))     # 配置过的其它工具 (ascp / prefetch ...) 的目录一并放进去
    if conda_prefix:
        dirs += [str(d) for d in (Path(x).expanduser() for x in ("~/.aspera/sdk", "~/.aspera/connect/bin"))
                 if (d / "ascp").exists() and str(d) not in dirs]
        env["CONDA_PREFIX"] = str(Path(bin_dir).parent)
    env["PATH"] = os.pathsep.join([*dirs, env.get("PATH", "")])
    for k in ("all_proxy", "ALL_PROXY"):
        if env.get(k, "").lower().startswith("socks"):
            env.pop(k)
    return env
