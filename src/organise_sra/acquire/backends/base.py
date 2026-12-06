"""下载后端协议、能力声明、注册表, 以及各后端共用的小工具 (Outcome / 日志偏移 / 参数拆分 / 每 run 临时目录)."""
import contextlib
import os
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol

from ...core.exceptions import UsageError

FIXED = {
    "prefetch": ["--max-size", "u"],
    "fasterq-dump": ["--split-3"],
    "pigz": ["-f"],
    "gzip": ["-f"],
    "kingfisher": ["--hide-download-progress"],
}


@dataclass(frozen=True)
class Capabilities:
    """后端能力声明 (choose / doctor / check 读它, 不再散落判断)."""
    formats: frozenset                  # {"fastq.gz", "fastq", "sra", "fasta", "fasta.gz"} 的子集
    resume: bool                        # 文件级断点续传
    rate_limit: bool                    # 支持 --max-rate
    connections: bool                   # 单文件多连接
    partial: bool                       # --head-gb / --max-spots 由本后端直接完成
    sources: tuple                      # 支持的数据源名
    native_md5: bool                    # 后端自己校验 md5


@dataclass
class Probe:
    """doctor 并排展示用的探测结果."""
    name: str
    ok: bool
    path: str = ""
    version: str = ""
    detail: list = field(default_factory=list)
    hints: list = field(default_factory=list)


@dataclass
class FetchContext:
    """一个 run 的下载上下文: a = download 参数命名空间; 其余由 engine 准备."""
    a: Any
    fq: Path
    log: Any
    tools: dict
    kf: Optional[str] = None
    env: Optional[dict] = None
    gz_check: Any = None
    runner: Any = None
    dry: bool = False
    force: bool = False
    extra: tuple = ()
    fetch: Any = None


class DownloaderBackend(Protocol):
    name: str

    def capabilities(self) -> Capabilities: ...

    def probe(self, a: Any, deep: bool = False) -> Probe: ...

    def check(self, a: Any) -> list: ...

    def fetch(self, run: str, ctx: FetchContext) -> "Outcome": ...

    def dry_run_cmd(self, run: str, ctx: FetchContext) -> str: ...


REGISTRY = {}  # type: dict


def register(backend):
    REGISTRY[backend.name] = backend
    return backend


class Outcome:
    def __init__(self, ok, why="", missing=False, verified=False, method="", hops=None):
        self.ok, self.why, self.missing, self.verified, self.method = ok, why, missing, verified, method
        self.hops = hops or []              # 回退链上被跳过 / 失败的源及原因 [(源, 原因)] (成功时是成功之前的, 失败时不含最后一个)
        self.attempts = []                  # 失败时: 链上每个源的失败原因 [(源, 原因)] (含最后一个), 写进 download_status.tsv
        self.failed = set()                 # hops 里「找到了文件但下载 / 校验失败」的源 (其余是「没有这个 run / 缺工具」)


def log_pos(log):
    try:
        log.flush()
        return os.path.getsize(log.name)
    except (OSError, AttributeError, TypeError, ValueError):
        return 0


def log_since(log, pos):
    try:
        log.flush()
        with open(log.name, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(pos, fh.tell() - 8192))
            return fh.read().decode("utf-8", errors="replace")
    except (OSError, AttributeError, TypeError, ValueError):
        return ""


def split_args(items):
    """--backend-args / --fasterq-args (可多次给, 每次是一整串) -> 参数列表; 用 shlex 拆, 引号不匹配报 UsageError."""
    out = []
    for s in items or []:
        try:
            out += shlex.split(s)
        except ValueError as e:
            raise UsageError(f"参数串 {s!r} 无法按 shell 引号规则拆开: {e}") from e
    return out


@contextlib.contextmanager
def run_tmp(fq, run):
    """每个 run 独占的临时目录 <fq>/.tmp/<run>: 并发的 kingfisher / fasterq-dump 不会踩同一个文件. 结束后删除."""
    d = Path(fq) / ".tmp" / run
    d.mkdir(parents=True, exist_ok=True)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)
        with contextlib.suppress(OSError):
            d.parent.rmdir()
