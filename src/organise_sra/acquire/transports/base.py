"""传输层公共件: 续传控制文件、连接数上限、限速解析."""
import re

from ...core.exceptions import UsageError

SIDECARS = (".aria2", ".st")           # 续传控制文件后缀 (aria2 / axel)
MAX_CONNECTIONS = 16                   # aria2c -x / axel -n 上限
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


def leftover(path):
    """路径旁的续传控制文件 (.aria2 / .st), 存在的列表."""
    return [p for p in (path.with_name(path.name + s) for s in SIDECARS) if p.exists()]
