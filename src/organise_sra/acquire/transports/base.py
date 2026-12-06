"""传输层公共件: 续传控制文件、连接数上限、限速解析."""
from ...core import progress, speed

SIDECARS = (".aria2", ".st")           # 续传控制文件后缀 (aria2 / axel)
SLOW_RC = {"aria2": 5, "curl": 28}      # aria2c "Too slow download speed" / curl "Operation too slow" 的退出码
MAX_CONNECTIONS = 16                   # aria2c -x / axel -n 上限


def connection_count(name, requested, source=None, forced=False):
    if name not in ("aria2", "axel"):
        return 1
    limit = 4 if source in ("ena-fastq", "ena-sra") and not forced else MAX_CONNECTIONS
    return max(1, min(requested, limit))


def parse_rate(s):
    """'50M' / '500K' / '1.5G' / '1048576' -> 字节/秒 (整数); 空值 -> None; 非法写法报 UsageError."""
    return speed.parse(s, "--max-rate")


def leftover(path):
    """路径旁的续传控制文件 (.aria2 / .st), 存在的列表."""
    return [p for p in (path.with_name(path.name + s) for s in SIDECARS) if p.exists()]


def hit_slow(name, rc, text=""):
    """开了 --min-speed 的引擎失败后: 是不是被慢速熔断 (aria2c 退出码 5, curl 退出码 28, 或日志里有 too slow / slow_speed)."""
    return rc == SLOW_RC.get(name) or progress.classify_failure(rc, text) == "slow_speed"
