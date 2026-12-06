"""外部 HTTPS 下载引擎: aria2c / axel / curl / wget (+ urllib 兜底).

  auto 探测顺序: aria2c > axel > curl > wget (只看程序在不在, 不联网).
  续传: aria2 保留 .aria2 控制文件; axel 保留 .st; curl 用 -C -; wget 用 -c.
  限速 --max-rate (50M / 500K / 1G / 字节数): 每个下载进程各自限速, 总限速约等于 -j x --max-rate.
  慢速熔断 --min-speed (同样的写法, 先解析成整数字节/秒) + --min-speed-time (秒):
    aria2c: --lowest-speed-limit (按连接计, 所以取 min_speed // 连接数; aria2c 没有时间窗参数) + --max-tries=1, 慢了退出码 5;
    curl:   --speed-limit + --speed-time + --retry 0, 慢了退出码 28;
    urllib: 子进程里按滑动窗口 (min_speed_time 秒) 自查, 慢了以 "Too slow" 退出;
    wget / axel: 没有「低于某速率就中止」的原生参数, 不传任何参数 (--min-speed 对它们不生效; 要熔断请用 aria2c / curl / urllib).
"""
import sys
from pathlib import Path

from ...core import network
from .base import MAX_CONNECTIONS
from .urllib import URLGET

ENGINES = ["aria2", "axel", "curl", "wget", "urllib"]
EXE = {"aria2": "aria2c", "axel": "axel", "curl": "curl", "wget": "wget", "urllib": "python"}
FIXED = {
    "aria2c": ["-c", "--auto-file-renaming=false", "--console-log-level=warn", "--summary-interval=0",
               "--max-tries=5", "--retry-wait=3", "--auto-save-interval=5"],
    "axel": ["-q"],
    "curl": ["-L", "-f", "-sS", "-C", "-", "--retry", "3"],
    "wget": ["-c", "-nv"],
}


def engine_cmd(name, url, dest, connections, max_rate=None, extra=(), min_speed=None, min_time=30):
    """某个引擎下载 url -> dest (完整文件路径) 的命令; max_rate / min_speed 为字节/秒整数或 None; extra (--backend-args) 放在网址之前.
    cmd[0] 是程序名, 调用方换成探测到的完整路径."""
    dest = Path(dest)
    n = str(max(1, min(connections, MAX_CONNECTIONS)))
    if name == "aria2":
        rate = [f"--max-download-limit={max_rate}"] if max_rate else []
        slow = [f"--lowest-speed-limit={max(1, min_speed // int(n))}", "--max-tries=1"] if min_speed else []
        return ["aria2c", *FIXED["aria2c"], *network.external_args(name), "-x", n, "-s", n, *rate, *slow, *extra, "-d", str(dest.parent), "-o", dest.name, url]
    if name == "axel":
        rate = ["--max-speed", str(max_rate)] if max_rate else []
        return ["axel", *FIXED["axel"], "-n", n, *rate, *extra, "-o", str(dest), url]
    if name == "curl":
        rate = ["--limit-rate", str(max_rate)] if max_rate else []
        slow = ["--speed-limit", str(min_speed), "--speed-time", str(min_time), "--retry", "0"] if min_speed else []
        return ["curl", *FIXED["curl"], *network.external_args(name), *rate, *slow, *extra, "-o", str(dest), url]
    if name == "urllib":
        return [sys.executable, "-c", URLGET, url, str(dest), str(max_rate or 0), str(min_speed or 0), str(min_time), *extra]
    rate = [f"--limit-rate={max_rate}"] if max_rate else []
    where = ["-P", str(dest.parent)] if url.rsplit("/", 1)[1] == dest.name else ["-O", str(dest)]
    return ["wget", *FIXED["wget"], *network.external_args(name), *rate, *extra, *where, url]
