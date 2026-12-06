"""速率写法解析: 50M / 200K / 1.5G / 纯数字 -> 字节/秒整数 (--max-rate、--min-speed 与配置里的同名键共用)."""

import re

from .exceptions import UsageError

_UNITS = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30}


def parse(s, opt="--max-rate"):
    """'50M' / '500K' / '1.5G' / '1048576' -> 字节/秒 (整数); 空值 -> None; 非法写法或 <= 0 报 UsageError (opt 写进提示)."""
    if s is None or str(s).strip() == "":
        return None
    if opt.endswith("min_speed") or opt == "--min-speed":
        if str(s).strip().lower() in ("0", "0.0", "off"):
            return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGkmg]?)[Bb]?", str(s).strip())
    if not m:
        raise UsageError(f"{opt} {s!r} 写法不对: 用 50M / 500K / 1G 或纯数字 (字节/秒)")
    n = int(float(m.group(1)) * _UNITS[m.group(2).upper()])
    if n <= 0:
        raise UsageError(f"{opt} {s!r} 必须大于 0")
    return n
