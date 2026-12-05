"""HTTPS 下载引擎: aria2c / axel / curl / wget (与数据源无关).

数据源 (ena-fastq / aws-http / ena-sra) 决定「下什么、校验值是多少」, 这里只管「怎么把一个 URL 下到一个文件」.
  auto 探测顺序: aria2c > axel > curl > wget (只看程序在不在, 不联网).
  续传: aria2 保留 .aria2 控制文件; axel 保留 .st; curl 用 -C -; wget 用 -c.
  限速 --max-rate (50M / 500K / 1G / 字节数): 每个下载进程各自限速, 总限速约等于 -j x --max-rate.
"""
import re
from pathlib import Path

from ..exceptions import UsageError

ENGINES = ["aria2", "axel", "curl", "wget"]
EXE = {"aria2": "aria2c", "axel": "axel", "curl": "curl", "wget": "wget"}
SIDECARS = (".aria2", ".st")           # 续传控制文件后缀 (aria2 / axel)
MAX_CONNECTIONS = 16                   # aria2c -x / axel -n 上限
FIXED = {
    "aria2c": ["-c", "--auto-file-renaming=false", "--console-log-level=warn", "--summary-interval=0",
               "--max-tries=5", "--retry-wait=3", "--auto-save-interval=5"],
    "axel": ["-q"],
    "curl": ["-L", "-f", "-sS", "-C", "-", "--retry", "3"],
    "wget": ["-c", "-nv"],
}
_UNITS = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30}


def parse_rate(s):
    """'50M' / '500K' / '1.5G' / '1048576' -> 字节/秒 (整数); 空值 -> None; 非法写法报 UsageError."""
    if s is None or str(s).strip() == "":
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGkmg]?)[Bb]?", str(s).strip())
    if not m:
        raise UsageError(f"--max-rate {s!r} 写法不对: 用 50M / 500K / 1G 或纯数字 (字节/秒)")
    n = int(float(m.group(1)) * _UNITS[m.group(2).upper()])
    if n <= 0:
        raise UsageError(f"--max-rate {s!r} 必须大于 0")
    return n


def engine_cmd(name, url, dest, connections, max_rate=None, extra=()):
    """某个引擎下载 url -> dest (完整文件路径) 的命令; max_rate 为字节/秒整数或 None; extra (--backend-args) 放在网址之前.
    cmd[0] 是程序名, 调用方换成探测到的完整路径."""
    dest = Path(dest)
    n = str(max(1, min(connections, MAX_CONNECTIONS)))
    if name == "aria2":
        rate = [f"--max-download-limit={max_rate}"] if max_rate else []
        return ["aria2c", *FIXED["aria2c"], "-x", n, "-s", n, *rate, *extra, "-d", str(dest.parent), "-o", dest.name, url]
    if name == "axel":
        rate = ["--max-speed", str(max_rate)] if max_rate else []
        return ["axel", *FIXED["axel"], "-n", n, *rate, *extra, "-o", str(dest), url]
    if name == "curl":
        rate = ["--limit-rate", str(max_rate)] if max_rate else []
        return ["curl", *FIXED["curl"], *rate, *extra, "-o", str(dest), url]
    rate = [f"--limit-rate={max_rate}"] if max_rate else []
    where = ["-P", str(dest.parent)] if url.rsplit("/", 1)[1] == dest.name else ["-O", str(dest)]
    return ["wget", *FIXED["wget"], *rate, *extra, *where, url]


def leftover(path):
    """路径旁的续传控制文件 (.aria2 / .st), 存在的列表."""
    return [p for p in (path.with_name(path.name + s) for s in SIDECARS) if p.exists()]
