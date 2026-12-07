"""终端进度与报错摘要的公共件 (零依赖, 不碰 download_status.tsv / run.log / .done 的格式).

- StepProgress: 元数据查询阶段的 "[i/N] 查询 RunInfo: PRJ...  已用 mm:ss" 进度 (TTY 原地刷新, 非 TTY 按步长换行)
- summarize_error: 从子进程日志尾部取最后一条有效报错行 (aria2 / curl / wget / kingfisher / Python 异常)
- parse_progress: 从 aria2c / curl / wget / ascp 的进度行取 已下 / 总量 / 速度
- fmt_size / fmt_speed / fmt_time: 统一的人类可读格式
"""
import contextvars
import os
import re
import sys
import time

from . import paths

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
UNITS = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4, "P": 1024 ** 5}
_SZ = r"([\d.]+)\s*([KMGTP]?)i?B?"
live_output = contextvars.ContextVar("live terminal output", default=True)


def fmt_size(n):
    """字节 -> '10.7 GiB'; 未知 (None / <=0) -> '?'."""
    if not n or n <= 0:
        return "?"
    n = float(n)
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or u == "TiB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return "?"


def fmt_speed(bps):
    """字节/秒 -> '18.4 MB/s' (按 MiB 换算, 与 aria2 / curl 的显示一致)."""
    if bps is None or bps < 0:
        return "?"
    if bps < 1024 * 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{bps / 1024 ** 2:.1f} MB/s"


def fmt_time(sec):
    """秒 -> 'mm:ss' (>=1 小时 'h:mm:ss')."""
    s = int(max(0, sec))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _bytes(num, unit):
    return float(num) * UNITS.get(unit.upper(), 1)


# ---------------------------------------------------------------- 报错摘要

_NOISE = [
    re.compile(r"^\s*$"),
    re.compile(r"^\s*[-=+|\s]{4,}$"),                         # 分隔线
    re.compile(r"\[#[0-9a-f]+\s"),                            # aria2 进度行
    re.compile(r"^\s*\*{3}|Download Progress Summary|Status Legend|^\s*gid\s*\|?|\(OK\):|\(ERR\):|\(INPR\)"),
    re.compile(r"^\s*%\s+Total|Dload\s+Upload|^\s*\d+\s+[\d.]+[kMGTP]?\s+\d+\s+[\d.]+[kMGTP]?\s"),   # curl 进度表
    re.compile(r"^\s*\d+K[ .]+[. ]*\d*%?|^[\s.]+\d+%"),             # wget 点阵进度
    re.compile(r"^\s*#\s*(attempt|resume|partial|[a-z]+:)", re.I),      # 本工具写进日志的头部注释
    re.compile(r"^\s*[\d.]+\s*[KMGT]?i?B(/s)?\s*$"),
]
_ERR = re.compile(r"error|fail|exception|refused|denied|timed? ?out|not found|abort|unable|cannot|can't|no such|"
                  r"unreachable|reset by peer|errno|traceback|\b[45]\d\d\b|ssl|certificate|disk|space", re.I)
_STRONG = re.compile(r"\bERROR\b|\bException\b|\w+Error\b|^curl: \(\d+\)|errorCode=|exit status|exited with|Traceback")
_PREFIX = re.compile(r"^\s*(?:\d{1,4}[-/]\d{2}(?:[-/]\d{2,4})?[ T]*)?(?:\d{2}:\d{2}:\d{2}[.,\d]*\s*)?"
                     r"(?:\[?(?:ERROR|WARN(?:ING)?|INFO|CRITICAL|NOTICE)\]?:?\s*)?", re.I)


def _lines(text):
    text = ANSI.sub("", text or "")
    return [x.strip() for x in re.split(r"[\r\n]+", text)]


def is_noise(line):
    return any(p.search(line) for p in _NOISE)


def clean_line(line, width=120):
    """去掉时间戳 / 级别前缀, 提取 aria2 errorCode 的文字部分, 截断到 width."""
    m = re.search(r".*errorCode=(\d+)\s+(.*)$", line)
    if m:
        line = f"aria2 errorCode={m.group(1)} {m.group(2)}"
    else:
        line = _PREFIX.sub("", line, count=1) or line
    line = re.sub(r"\s+", " ", line).strip()
    return line if len(line) <= width else line[:width - 1] + "…"


def summarize_error(text, width=120):
    """日志尾部 -> 最后 1 条有效报错行 (过滤空行与进度条噪声); 没有像报错的行时退回最后 1 条非噪声行; 都没有 -> ''.
    Python traceback 取最后一行 'XxxError: msg'; aria2 取 errorCode 之后的描述; curl 取 'curl: (N) ...'."""
    rows = [x for x in _lines(text) if x and not is_noise(x)]
    if not rows:
        return ""
    for pat in (_STRONG, _ERR):                    # 先找明确的报错行, 再找像报错的行
        for x in reversed(rows):
            if pat.search(x):
                return clean_line(x, width)
    return clean_line(rows[-1], width)


_FAIL_KINDS = (
    ("disk", re.compile(r"No space left|Disk quota|disk full|磁盘剩余|ENOSPC", re.I)),
    ("checksum", re.compile(r"md5 不符|checksum|md5sum|gzip 校验|CRC|unexpected end of file|not in gzip", re.I)),
    ("notfound", re.compile(r"\b404\b|Not Found|ENA 没有|not found|does not exist|无资源|cannot be found", re.I)),
    ("slow_speed", re.compile(r"too slow|slow_speed|慢速熔断", re.I)),      # 必须在 network 前: curl: (28) 也算网络类
    ("network", re.compile(r"timed? ?out|Connection (?:refused|reset|closed)|Could not resolve|Name or service|"
                           r"TLS|SSL|curl: \((?:6|7|18|28|35|52|56)\)|errorCode=(?:1|2|6|7|8|19|22)\b|"
                           r"Network|unreachable|proxy|HTTP Error 5\d\d|\b50[0-4]\b", re.I)),
)


def classify_failure(returncode, text=""):
    """失败 -> 类别: interrupted | disk | checksum | notfound | slow_speed | network | other.
    returncode 为信号 (负数) 或 130/143 -> interrupted; 否则按日志文字匹配, 都不像 -> other."""
    if returncode in (130, 143) or (isinstance(returncode, int) and returncode < 0):
        return "interrupted"
    t = text or ""
    for kind, pat in _FAIL_KINDS:
        if pat.search(t):
            return kind
    return "other"


# ---------------------------------------------------------------- 进度解析

_ARIA = re.compile(r"\[#\w+\s+(?:SIZE:)?" + _SZ + r"/" + _SZ + r"\((\d+)%\)(?:.*?DL:" + _SZ + r")?")
_CURL = re.compile(r"^\s*(\d+)\s+([\d.]+)([kMGTP]?)\s+\d+\s+([\d.]+)([kMGTP]?)\s+\d+\s+[\d.]+[kMGTP]?\s+([\d.]+)([kMGTP]?)\s")
_WGET = re.compile(r"\s(\d+)%\s+([\d.]+)([KMG])\s")
_ASCP = re.compile(r"(\d+)%\s+" + _SZ + r"\s+([\d.]+)\s*([KMGT]?)b/s")


def parse_progress(text):
    """日志尾部文本 -> {'done': 字节|None, 'total': 字节|None, 'speed': 字节/秒|None, 'pct': 0-100|None} 或 None.
    取最后一条能识别的进度行 (aria2c / curl 进度表 / wget / ascp)."""
    for x in reversed(_lines(text)):
        m = _ARIA.search(x)
        if m:
            sp = _bytes(m.group(6), m.group(7)) if m.group(6) else None
            return {"done": _bytes(m.group(1), m.group(2)), "total": _bytes(m.group(3), m.group(4)),
                    "speed": sp, "pct": int(m.group(5))}
        m = _ASCP.search(x)
        if m:
            return {"done": _bytes(m.group(2), m.group(3)), "total": None,
                    "speed": _bytes(m.group(4), m.group(5)) / 8, "pct": int(m.group(1))}
        m = _CURL.match(x)
        if m:
            kk = {"k": "K"}
            u = [kk.get(m.group(i), m.group(i)) for i in (3, 5, 7)]
            return {"done": _bytes(m.group(4), u[1]), "total": _bytes(m.group(2), u[0]),
                    "speed": _bytes(m.group(6), u[2]), "pct": int(m.group(1))}
        m = _WGET.search(x)
        if m:
            return {"done": None, "total": None, "speed": _bytes(m.group(2), m.group(3)), "pct": int(m.group(1))}
    return None


# ---------------------------------------------------------------- 查询阶段进度

class StepProgress:
    """查询阶段的 "[i/N] 动作: 对象..." 进度. TTY 原地刷新 (\\r); 非 TTY 只在第 1 条、最后 1 条和每 stride 条换行打印.
    -q 时不输出. out / tty / quiet 可注入 (测试用)."""

    def __init__(self, action, total, out=None, tty=None, quiet=None, stride=None, now=time.time):
        self.action, self.total = action, total
        self.now, self.t0 = now, now()
        self.out = out or sys.stdout
        is_tty = bool(self.out.isatty()) if tty is None else tty
        self.tty = is_tty and live_output.get() and os.environ.get("TERM") != "dumb"
        self.quiet = paths._QUIET if quiet is None else quiet
        self.stride = stride or max(1, total // 10)
        self._open = False

    def tick(self, i, item=""):
        if self.quiet:
            return
        msg = f"[{i}/{self.total}] {self.action}: {item}..." if item else f"[{i}/{self.total}] {self.action}..."
        msg += f"  已用 {fmt_time(self.now() - self.t0)}"
        if self.tty:
            self.out.write("\r\x1b[K" + msg)
            self._open = True
        elif i == 1 or i == self.total or i % self.stride == 0:
            self.out.write(msg + "\n")
        self.out.flush()

    def close(self):
        if self._open:
            self.out.write("\n")
            self.out.flush()
            self._open = False


def query_progress(action, total, **kw):
    """-> (回调 f(i, n, item), 关闭函数); 回调签名对应 source.expand_projects(progress=...) / backends.ena_batch."""
    sp = StepProgress(action, total, **kw)

    def cb(i, n, item=""):
        sp.total = n
        sp.tick(i, item)
    return cb, sp.close
