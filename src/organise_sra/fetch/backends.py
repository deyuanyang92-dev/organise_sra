"""download 的下载后端: 数据源 (--source) 与下载引擎 (--downloader) 解耦; 另有 sra-tools 与 kingfisher 两个独立后端.

计划、限量、.done 标记与重试仍在 download.py; 这里只管「怎么把一个 run 的 fastq.gz 弄到 fastq 目录」.

  --backend (旧参数, 兼容): aria2 / axel / curl / wget = --source auto + --downloader 该引擎; sra-tools = --source sra-tools;
    kingfisher 独立 (kingfisher.py). 显式 --backend 与显式 --source / --downloader 冲突时报 UsageError.
  auto 探测顺序 (只看程序在不在, 不联网): aria2 > axel > kingfisher > curl > wget > sra-tools > urllib (标准库兜底, 永远可用).
  数据源回退链 (--source auto): ena-fastq -> aws-http -> ena-sra -> sra-tools. 只有「该源没有这个 run / 缺工具」才换下一个源;
    已找到文件但下载或校验失败不换源, 由外层重试 (--retries) 重跑整条链.
    ena-fastq: ENA filereport 取 fastq_ftp (转 https)、fastq_md5、fastq_bytes, 逐个文件下载.
    aws-http:  NCBI SDL API 取 S3 上的 .sra (免费链接 + 官方 md5), 下载校验后 fasterq-dump --split-3 + pigz / gzip, 删 .sra.
    ena-sra:   ENA 的 sra_ftp (排除 lite), 同样下 .sra 再转换. (2026-12-05 实测 SRR390728 / ERR3335404 的 sra_ftp 为空, 尽力而为)
    sra-tools: prefetch --max-size u -> fasterq-dump --split-3 -> pigz (没有则 gzip) -> 删 .sra.
  HTTPS 三个源共用 downloaders.py 的引擎与续传: 有 .aria2 / .st 控制文件或文件小于预期大小 -> 保留残留续传;
    大小已够但 md5 / gzip 校验失败 -> 删掉坏文件重下 (否则 -c 会把已满的坏文件当成已完成而跳过).
"""
import contextlib
import gzip
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from time import sleep

from .. import progress as progress_mod
from ..exceptions import UsageError
from . import config, downloaders, procs, sources
from .downloaders import ENGINES
from .kingfisher import conda_bases, find_kingfisher

BACKENDS = [*ENGINES, "sra-tools", "kingfisher", "iseq"]
# 原生直连下载 (HTTPS 引擎) 在前, kingfisher / iseq / sra-tools 在后 (它们也是原生下载失败后的回退, 见 fallbacks);
# urllib: 标准库兜底, 永远可用
AUTO_ORDER = ["aria2", "axel", "curl", "wget", "kingfisher", "iseq", "sra-tools", "urllib"]
FALLBACK_ORDER = ["kingfisher", "iseq", "sra-tools"]
SOURCES = ["auto", "ena-fastq", "aws-http", "ena-sra", "sra-tools"]
SOURCE_CHAIN = ["ena-fastq", "aws-http", "ena-sra", "sra-tools"]      # --source auto 的回退顺序
_ENA_FIELDS = "run_accession,fastq_ftp,fastq_md5,fastq_bytes,sra_ftp,sra_md5,sra_bytes"
ENA_API = ("https://www.ebi.ac.uk/ena/portal/api/filereport?accession={run}&result=read_run"
           f"&fields={_ENA_FIELDS}&format=tsv")
NAMED_ENVS = ("srabench", "kingfisher", "iseq")        # 先查这几个名字的 conda 环境, 再扫全部环境
FILE_TRIES = 4
RETRY_WAIT = 2
TOOLS = ("aria2c", "axel", "curl", "wget", "prefetch", "fasterq-dump", "pigz", "gzip", "iseq")
ENA_SEARCH = ("https://www.ebi.ac.uk/ena/portal/api/search?result=read_run&query={query}"
              f"&fields={_ENA_FIELDS}&format=tsv&limit=0")
ENA_CHUNK = 50                                   # 一次 ENA 查询的 run 数 (URL 长度上限内)

# 所有默认值与各工具的固定参数集中在这里 (2026-12-05 用户定: 不散落硬编码). 命令行参数默认取自 DEFAULTS
# (可被 ~/.config/organise_sra/config.json 覆盖, 见 config.py); 用户额外参数经 --backend-args / --fasterq-args
# 原样追加在命令末尾 (网址之前, 见 downloaders.engine_cmd).
DEFAULTS = {
    "jobs": 4,                 # -j  并行 run 数
    "threads": 8,              # -t  单 run CPU 线程: fasterq-dump -e, pigz -p, kingfisher -t / --download-threads
    "connections": 4,          # --connections  aria2c / axel 单文件连接数; 4 个 run x 4 = 16, 避免 ENA 限流
    "retries": 1,              # --retries
    "min_free_gb": 50,         # --min-free-gb
}
MAX_CONNECTIONS = downloaders.MAX_CONNECTIONS
FIXED = {
    "prefetch": ["--max-size", "u"],
    "fasterq-dump": ["--split-3"],
    "pigz": ["-f"],
    "gzip": ["-f"],
    "kingfisher": ["--hide-download-progress"],
}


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


def env_for(exe):
    """把 exe 所在目录放到 PATH 最前 (等同 conda activate); socks 形式 all_proxy 去掉 (aria2c 不支持)."""
    env = dict(os.environ)
    dirs = list(dict.fromkeys([str(Path(exe).parent), *config.tool_dirs()]))     # 配置过的其它工具 (ascp / prefetch ...) 的目录一并放进去
    env["PATH"] = os.pathsep.join([*dirs, env.get("PATH", "")])
    for k in ("all_proxy", "ALL_PROXY"):
        if env.get(k, "").lower().startswith("socks"):
            env.pop(k)
    return env


def engine_exe(name, tools):
    """引擎的可执行文件: urllib 用当前 Python, 其余取探测到的路径."""
    return sys.executable if name == "urllib" else tools[downloaders.EXE[name]]


def formats_of(a):
    return set(getattr(a, "formats", None) or ["fastq.gz"])


def sra_only(a):
    """-f 只要 .sra (没有 fastq / fastq.gz): 只走 .sra 数据源, 不转换."""
    f = formats_of(a)
    return "sra" in f and not ({"fastq", "fastq.gz"} & f)


def plain_fastq(a):
    """-f 要 fastq 而不要 fastq.gz: 下载或转换后解压."""
    f = formats_of(a)
    return "fastq" in f and "fastq.gz" not in f


def gunzip_outputs(run, fq, log):
    """把 <run>*.fastq.gz 流式解压成 .fastq 并删掉 .gz (先写临时文件再替换)."""
    for p in sorted(fq.glob(f"{run}*.fastq.gz")):
        if not re.match(rf"^{run}(_[12])?\.fastq\.gz$", p.name):
            continue
        out, tmp = p.with_name(p.name[:-3]), p.with_name(p.name[:-3] + ".part")
        log.write(f"# gunzip {p.name}\n")
        with gzip.open(p, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp, out)
        p.unlink()


def available(name, tools, kf):
    if name == "urllib":
        return True
    if name in downloaders.EXE:
        return bool(tools[downloaders.EXE[name]])
    if name == "sra-tools":
        return bool(tools["prefetch"] and tools["fasterq-dump"])
    if name == "iseq":
        return bool(tools.get("iseq"))
    return bool(kf)


NEED = {**{n: e for n, e in downloaders.EXE.items()}, "sra-tools": "prefetch + fasterq-dump", "kingfisher": "kingfisher",
        "iseq": "iseq"}


def choose(a, tools, kf):
    """-> (后端名, 说明); 后端名是 aria2 / axel / curl / wget (HTTPS 数据源 + 该引擎) / sra-tools / kingfisher.
    显式 --backend 缺程序报 UsageError, 且与显式 --source / --downloader 冲突时也报错; 显式 --downloader 或
    --source 时不用 kingfisher; 都是 auto 时按 AUTO_ORDER 取第一个可用的 (给了 -m 或 --kingfisher-bin 时 kingfisher 提到最前).
    显式 --source aws-http / ena-sra 缺 fasterq-dump 报 UsageError (auto 回退链里则只是跳过该源)."""
    backend = getattr(a, "backend", "auto")
    source = getattr(a, "source", "auto")
    dl = getattr(a, "downloader", "auto")
    if backend != "auto":
        if backend in downloaders.EXE and dl not in ("auto", backend):
            raise UsageError(f"--backend {backend} 与 --downloader {dl} 冲突 (--backend {backend} 就是用 {backend} 下载)")
        if backend in downloaders.EXE and source == "sra-tools":
            raise UsageError(f"--backend {backend} 与 --source sra-tools 冲突 (sra-tools 不用 HTTPS 下载引擎)")
        if backend == "sra-tools" and source not in ("auto", "sra-tools"):
            raise UsageError(f"--backend sra-tools 与 --source {source} 冲突")
        if backend == "kingfisher" and (source != "auto" or dl != "auto"):
            raise UsageError("--backend kingfisher 不能与 --source / --downloader 同用 (kingfisher 自带数据源与下载方法, 见 -m)")
        if backend == "iseq" and (source != "auto" or dl != "auto"):
            raise UsageError("--backend iseq 不能与 --source / --downloader 同用 (iseq 自带数据源)")
        name, how = backend, "指定"
    elif source == "sra-tools":
        name, how = "sra-tools", "--source sra-tools"
    elif dl != "auto":
        name, how = dl, "指定 --downloader"
    else:
        order = list(AUTO_ORDER)
        if source != "auto":
            for n in ("kingfisher", "iseq", "sra-tools"):
                order.remove(n)
        pinned = source == "auto" and bool(getattr(a, "methods", None) or getattr(a, "kingfisher_bin", None))
        if pinned:
            order.remove("kingfisher")
            order.insert(0, "kingfisher")
        for n in order:
            if available(n, tools, kf):
                return _need_fasterq(name=n, source=source, tools=tools, a=a), (
                    "auto 探测 " + " > ".join(order) + (" (-m / --kingfisher-bin 指定, kingfisher 优先)" if pinned else ""))
        raise UsageError("auto: aria2c、axel、kingfisher、curl、wget、prefetch+fasterq-dump 一个都没找到 "
                         "(查过 PATH 与 conda 环境; 用 --conda-env 指定所在环境)")
    if not available(name, tools, kf):
        raise UsageError(f"{'--backend' if backend != 'auto' else '--downloader / --source'} {name}: "
                         f"找不到 {NEED[name]} (查过 config.json、PATH 与 conda 环境; 用 --conda-env 指定所在环境"
                         + (f", 或 organise-sra config set tools.{name} /path/to/{name}" if name in ("kingfisher", "iseq") else "") + ")")
    return _need_fasterq(name=name, source=source, tools=tools, a=a), how


def _need_fasterq(name, source, tools, a=None):
    if source in ("aws-http", "ena-sra") and not tools["fasterq-dump"] and not (a is not None and sra_only(a)):
        raise UsageError(f"--source {source}: 下载 .sra 后需要 fasterq-dump 转成 fastq.gz, 但找不到 "
                         "(查过 PATH 与 conda 环境; 用 --conda-env 指定所在环境)")
    return name


# ---- ENA ------------------------------------------------------------------------------------------------

def http_text(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:     # 走环境里的 http(s)_proxy
        return r.read().decode("utf-8", errors="replace")


def row_files(row):
    """filereport 的一行 (dict) -> [(https 网址, md5, 字节数)]; 没有 fastq 返回 []."""
    urls, md5s, sizes = (row.get(k, "").split(";") for k in ("fastq_ftp", "fastq_md5", "fastq_bytes"))
    if not urls or not urls[0] or not (len(urls) == len(md5s) == len(sizes)):
        return []
    return [("https://" + re.sub(r"^(ftp|https?)://", "", u), m, int(s)) for u, m, s in zip(urls, md5s, sizes)]


def parse_rows(text):
    lines = [x for x in text.splitlines() if x.strip()]
    if len(lines) < 2:
        return []
    head = lines[0].split("\t")
    return [dict(zip(head, ln.split("\t") + [""] * len(head))) for ln in lines[1:]]


def ena_files(run, fetch=http_text):
    """ENA filereport -> [(https 网址, md5, 字节数)]; 查不到或没有 fastq 返回 []."""
    rows = parse_rows(fetch(ENA_API.format(run=run)))
    return row_files(rows[0]) if rows else []


def ena_sra_files(run, fetch=http_text):
    """ENA filereport -> [(https 网址, md5, 字节数)] 的 sra_ftp (排除 lite); 没有返回 []."""
    rows = parse_rows(fetch(ENA_API.format(run=run)))
    return sources.row_sra_files(rows[0]) if rows else []


def ena_lookup(run, a, kind, fetch=None):
    """单个 run 的 ENA 文件信息 (kind: "fastq" | "sra"), 先读 a.ena_cache / a.ena_sra_cache (批量查询或下载计划复用而来);
    缓存里没有才查一次 filereport, 并同时回填 fastq 与 sra 两个缓存, 同一个 run 的后续查询 (换源 / 重试) 不再请求 ENA.
    网络错误抛 OSError, 不写缓存 (下次还会再试)."""
    for attr in ("ena_cache", "ena_sra_cache"):
        if getattr(a, attr, None) is None:
            setattr(a, attr, {})
    cache = a.ena_cache if kind == "fastq" else a.ena_sra_cache
    if run in cache:
        return cache[run]
    rows = parse_rows((fetch or http_text)(ENA_API.format(run=run)))
    a.ena_cache.setdefault(run, row_files(rows[0]) if rows else [])
    a.ena_sra_cache.setdefault(run, sources.row_sra_files(rows[0]) if rows else [])
    return cache[run]


def ena_batch(runs, fetch=None, chunk=ENA_CHUNK, sra=None, progress=None):
    """一批 run 的 ENA 文件信息, 每 chunk 个 run 一次查询 (放在并发池之前, worker 里不再逐条打 API).
    -> {run: [(url, md5, bytes)]} (fastq); 查询成功但没返回的 run 记为 [] (ENA 没有). 给 sra (dict) 时同时填入
    {run: [(url, md5, bytes)]} 的 sra_ftp 结果. 网络错误抛 OSError, 调用方回退逐条查."""
    fetch = fetch or http_text
    out = {}
    runs = list(dict.fromkeys(runs))
    for i in range(0, len(runs), chunk):
        part = runs[i:i + chunk]
        if progress:
            progress(i // chunk + 1, -(-len(runs) // chunk), f"{len(part)} 个 run")
        q = urllib.parse.quote(" OR ".join(f'run_accession="{r}"' for r in part), safe="")
        for row in parse_rows(fetch(ENA_SEARCH.format(query=q))):
            acc = row.get("run_accession", "")
            out[acc] = row_files(row)
            if sra is not None:
                sra[acc] = sources.row_sra_files(row)
        for r in part:
            out.setdefault(r, [])
            if sra is not None:
                sra.setdefault(r, [])
    return out


def md5_file(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 24), b""):
            h.update(b)
    return h.hexdigest()


def prepare_file(path, md5, size, no_md5, gz_check):
    """下载前处理已有文件 -> 'done' (已完整且校验通过) | 'resume' (保留残留续传) | 'fresh' (无文件或已删坏文件).
    md5 为空 (数据源没给) 时按 no_md5 处理; size 为 0 (未知) 时只有控制文件在才续传, 否则重下."""
    sides = [path.with_name(path.name + s) for s in downloaders.SIDECARS]
    if not path.exists():
        for sd in sides:
            sd.unlink(missing_ok=True)
        return "fresh"
    n = path.stat().st_size
    if any(sd.exists() for sd in sides) or (size and n < size):
        return "resume"
    no_md5 = no_md5 or not md5
    if size and n == size:
        if (not no_md5 and md5_file(path) == md5) or (no_md5 and gz_check(path)):
            return "done"
    path.unlink()                          # 已满但校验失败, 或比 fastq_bytes 还大, 或大小未知: 删掉重下
    for sd in sides:
        sd.unlink(missing_ok=True)
    return "fresh"


def ena_cmd(name, url, fq, connections, extra=(), max_rate=None):
    """aria2 / axel / curl / wget 下载 url 到 fq/<网址文件名> 的完整命令; extra (--backend-args) 放在网址之前."""
    return downloaders.engine_cmd(name, url, Path(fq) / url.rsplit("/", 1)[1], connections, max_rate, extra)


def kingfisher_cmd(kf, run, a, fq, force, extra=()):
    cmd = [kf, "get", "-r", run, "-m", *a.methods, "-f", *a.formats, "--output-directory", str(fq),
           "--download-threads", str(max(1, min(a.threads, MAX_CONNECTIONS))), "-t", str(a.threads),
           *FIXED["kingfisher"]]
    if not a.no_md5:
        cmd.append("--check-md5sums")
    if force:
        cmd.append("--force")
    if "ena-ascp" in a.methods and a.ascp_key and "--ascp-ssh-key" not in extra:
        cmd += ["--ascp-ssh-key", a.ascp_key]
    return cmd + list(extra)


class Outcome:
    def __init__(self, ok, why="", missing=False, verified=False, method="", hops=None):
        self.ok, self.why, self.missing, self.verified, self.method = ok, why, missing, verified, method
        self.hops = hops or []              # 回退链上被跳过 / 失败的源及原因 [(源, 原因)] (成功时是成功之前的, 失败时不含最后一个)
        self.attempts = []                  # 失败时: 链上每个源的失败原因 [(源, 原因)] (含最后一个), 写进 download_status.tsv
        self.failed = set()                 # hops 里「找到了文件但下载 / 校验失败」的源 (其余是「没有这个 run / 缺工具」)


def _log_pos(log):
    try:
        log.flush()
        return os.path.getsize(log.name)
    except (OSError, AttributeError, TypeError, ValueError):
        return 0


def _log_since(log, pos):
    try:
        log.flush()
        with open(log.name, "rb") as fh:
            fh.seek(pos)
            return fh.read()[-8192:].decode("utf-8", errors="replace")
    except (OSError, AttributeError, TypeError, ValueError):
        return ""


def fetch_file(name, exe, url, dest, a, log, runner, extra=(), md5="", size=0, gz_check=None):
    """用引擎 name 把 url 下到 dest, 带原地快速重试 (代理下 TLS 握手会偶发失败, 续传无损) 与大小 / md5 校验.
    -> (是否成功, 失败原因, 命令串); 通过校验后文件已就位. md5 校验失败当场删文件."""
    env = env_for(exe)
    state = prepare_file(dest, md5, size, a.no_md5, gz_check or (lambda p: True))
    if state == "done":
        return True, "", ""
    cmd = downloaders.engine_cmd(name, url, dest, a.connections, getattr(a, "max_rate_bytes", None), extra)
    cmd[0] = exe
    log.write(f"# {state}: {' '.join(cmd)}\n")
    log.flush()
    rc = 1
    pos = _log_pos(log)
    for k in range(FILE_TRIES):
        rc = runner(cmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
        if rc == 0 or procs.STOP.is_set():
            break
        log.write(f"# 退出码 {rc}, 第 {k + 1}/{FILE_TRIES} 次\n")
        log.flush()
        sleep(RETRY_WAIT)
    if rc != 0:
        tail = progress_mod.summarize_error(_log_since(log, pos))
        return False, f"{name} 退出码 {rc}: {dest.name}" + (f" ({tail})" if tail else ""), " ".join(cmd)
    got = dest.stat().st_size if dest.exists() else -1
    if size and got != size:
        return False, f"{dest.name} 大小 {got} != 预期 {size}", " ".join(cmd)
    if md5 and not a.no_md5 and md5_file(dest) != md5:
        dest.unlink()                      # 坏文件当场删, 下一次重试从头下
        return False, f"{dest.name} md5 不符, 已删除", " ".join(cmd)
    return True, "", " ".join(cmd)


def run_ena(name, run, a, tools, fq, log, gz_check, fetch=None, runner=None, dry=False, extra=()):
    """ena-fastq 数据源: 用引擎 name (aria2 / axel / curl / wget) 下载一个 run 的全部 fastq. -> Outcome;
    dry 时 why 里放将执行的命令. 文件信息优先取 a.ena_cache (download 在并发前批量查好的); 缓存里没有才逐条查."""
    try:
        files = ena_lookup(run, a, "fastq", fetch)
    except OSError as e:
        return Outcome(False, f"查询 ENA 失败: {e}")
    if not files:
        return Outcome(False, f"ENA 没有 {run} 的 fastq 文件", missing=True)
    runner = runner or procs.run
    exe = engine_exe(name, tools)
    cmds = []
    for url, md5, size in files:
        path = fq / url.rsplit("/", 1)[1]
        if dry:
            cmd = ena_cmd(name, url, fq, a.connections, extra, getattr(a, "max_rate_bytes", None))
            cmd[0] = exe
            cmds.append(" ".join(cmd))
            continue
        ok, why, _ = fetch_file(name, exe, url, path, a, log, runner, extra, md5, size, gz_check)
        if not ok:
            return Outcome(False, why, method=f"ena-{name}")
    if dry:
        return Outcome(True, "; ".join(cmds), method=f"ena-{name}")
    return Outcome(True, verified=not a.no_md5, method=f"ena-{name}")


def run_sra_http(src, name, run, a, tools, fq, log, locate, runner=None, dry=False, extra=()):
    """aws-http / ena-sra 数据源: 引擎下载 .sra (校验 md5 与大小) -> fasterq-dump --split-3 -> pigz / gzip -> 删 .sra.
    locate() -> (url, md5, size) 或 (None, 原因, 0) 表示该源没有这个 run (missing, 回退链换下一个源)."""
    if not tools["fasterq-dump"] and not sra_only(a):
        return Outcome(False, f"{src}: 缺 fasterq-dump, 无法把 .sra 转成 fastq.gz", missing=True)
    try:
        url, md5, size = locate()
    except OSError as e:
        return Outcome(False, f"{src}: 查询失败 ({e})", missing=True)
    if not url:
        return Outcome(False, md5, missing=True)
    runner = runner or procs.run
    sra_dir = fq / ".sra" / run
    sra = sra_dir / f"{run}.sra"
    method = f"{src}-{name}"
    exe = engine_exe(name, tools)
    if dry:
        cmd = downloaders.engine_cmd(name, url, sra, a.connections, getattr(a, "max_rate_bytes", None), extra)
        cmd[0] = exe
        conv = [tools["fasterq-dump"], *FIXED["fasterq-dump"], "-e", str(max(1, a.threads)), "-O", str(fq), str(sra)]
        return Outcome(True, "; ".join(" ".join(c) for c in (cmd, conv)), method=method)
    sra_dir.mkdir(parents=True, exist_ok=True)
    ok, why, _ = fetch_file(name, exe, url, sra, a, log, runner, extra, md5, size)
    if not ok:
        return Outcome(False, why, method=method)       # .sra 残留保留, 重试时续传
    out = finish_sra(run, sra, a, tools, fq, log, runner, sra_dir, method)
    return out


def finish_sra(run, sra, a, tools, fq, log, runner, sra_dir, method):
    """.sra -> fasterq-dump --split-3 -> pigz / gzip -> 删 sra_dir. 每个 run 用自己的 sra_dir/.tmp, 并发互不干扰."""
    if sra_only(a):                                        # -f sra: 只留 .sra, 不转换
        os.replace(sra, fq / f"{run}.sra")
        shutil.rmtree(sra_dir, ignore_errors=True)
        with contextlib.suppress(OSError):
            sra_dir.parent.rmdir()
        return Outcome(True, method=method)
    th = str(max(1, a.threads))
    env = env_for(tools["fasterq-dump"])
    fq_extra = list(getattr(a, "fasterq_args_list", []) or [])
    (sra_dir / ".tmp").mkdir(parents=True, exist_ok=True)
    c = [tools["fasterq-dump"], *FIXED["fasterq-dump"], "-e", th, *fq_extra, "-O", str(fq), "-t", str(sra_dir / ".tmp"), str(sra)]
    log.write("# " + " ".join(c) + "\n")
    log.flush()
    rc = runner(c, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
    if rc != 0:
        return Outcome(False, f"{Path(c[0]).name} 退出码 {rc}", method=method)
    fastqs = sorted(p for p in fq.glob(f"{run}*.fastq") if re.match(rf"^{run}(_[12])?\.fastq$", p.name))
    if not fastqs:
        return Outcome(False, "fasterq-dump 没有产出 fastq", method=method)
    if plain_fastq(a):                                     # -f fastq: 不压缩
        shutil.rmtree(sra_dir, ignore_errors=True)
        with contextlib.suppress(OSError):
            sra_dir.parent.rmdir()
        return Outcome(True, method=method)
    zipper = ([tools["pigz"], *FIXED["pigz"], "-p", th] if tools["pigz"] else [tools["gzip"] or "gzip", *FIXED["gzip"]])
    zcmd = [*zipper, *map(str, fastqs)]
    log.write("# " + " ".join(zcmd) + "\n")
    log.flush()
    rc = runner(zcmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
    if rc != 0:
        return Outcome(False, f"压缩退出码 {rc}", method=method)
    shutil.rmtree(sra_dir, ignore_errors=True)
    with contextlib.suppress(OSError):
        sra_dir.parent.rmdir()                 # 别的 run 还在用 .sra 时 rmdir 失败, 忽略
    return Outcome(True, method=method)


def run_sratools(run, a, tools, fq, log, runner=None, dry=False, extra=()):
    """prefetch --max-size u -> fasterq-dump --split-3 -> pigz / gzip -> 删 .sra. prefetch 自带续传, 失败时 .sra 残留保留.
    每个 run 用自己的 <fq>/.sra/<run>/ (含 fasterq-dump 的 -t 临时目录), 并发时互不干扰.
    extra = --backend-args (给 prefetch); a.fasterq_args_list = --fasterq-args (给 fasterq-dump)."""
    runner = runner or procs.run
    sra_dir = fq / ".sra" / run
    th = str(max(1, a.threads))
    fq_extra = list(getattr(a, "fasterq_args_list", []) or [])
    pre = [tools["prefetch"], *FIXED["prefetch"], *extra, "-O", str(sra_dir), run]
    sra = sra_dir / run / f"{run}.sra"
    if dry:
        conv = [tools["fasterq-dump"], *FIXED["fasterq-dump"], "-e", th, *fq_extra, "-O", str(fq),
                "-t", str(sra_dir / ".tmp"), str(sra)]
        return Outcome(True, "; ".join(" ".join(c) for c in (pre, conv)), method="sra-tools")
    sra_dir.mkdir(parents=True, exist_ok=True)
    log.write("# " + " ".join(pre) + "\n")
    log.flush()
    rc = runner(pre, stdout=log, stderr=subprocess.STDOUT, env=env_for(tools["prefetch"])).returncode
    if rc != 0:
        return Outcome(False, f"{Path(pre[0]).name} 退出码 {rc}", method="sra-tools")
    return finish_sra(run, sra, a, tools, fq, log, runner, sra_dir, "sra-tools")


def run_http(name, run, a, tools, fq, log, gz_check, fetch=None, runner=None, dry=False, extra=()):
    """HTTPS 引擎 name + 数据源回退链 (a.source: auto = ena-fastq -> aws-http -> ena-sra -> sra-tools, 或单个源).
    只有某个源「没有这个 run / 缺工具」才换下一个; 已找到文件但下载校验失败直接返回失败 (外层重试). -> Outcome,
    .hops 记录被跳过的源. 最后一个源也没有时返回 missing=True 的 Outcome, why 汇总全部原因."""
    runner = runner or procs.run
    fetch = fetch or http_text
    src_opt = getattr(a, "source", "auto")
    chain = SOURCE_CHAIN if src_opt == "auto" else [src_opt]
    hops, failed = [], set()
    out = Outcome(False, "没有可用数据源", missing=True)
    for src in chain:
        if src == "ena-fastq" and sra_only(a):
            out = Outcome(False, "ena-fastq: -f sra 只要 .sra, 该源只有 fastq.gz", missing=True)
        elif src == "ena-fastq":
            out = run_ena(name, run, a, tools, fq, log, gz_check, fetch, runner, dry, extra)
        elif src == "aws-http":
            def locate():
                got = sources.sdl_sra(fetch(sources.SDL_API.format(run=run)))
                return got if got else (None, f"aws-http: SDL 没有 {run} 的免费 S3 .sra (或响应无法解析)", 0)
            out = run_sra_http(src, name, run, a, tools, fq, log, locate, runner, dry, extra)
        elif src == "ena-sra":
            def locate():
                files = ena_lookup(run, a, "sra", fetch)
                return files[0] if files else (None, f"ena-sra: ENA 没有 {run} 的 sra_ftp", 0)
            out = run_sra_http(src, name, run, a, tools, fq, log, locate, runner, dry, extra)
        else:
            if not available("sra-tools", tools, None):
                out = Outcome(False, "未装 sra-tools (prefetch + fasterq-dump), 无法回退 "
                                     "(--source sra-tools 或 --conda-env 指定所在环境)", missing=True)
            else:
                out = run_sratools(run, a, tools, fq, log, runner, dry, extra=[])    # --backend-args 是给 HTTPS 引擎的
        if out.ok:
            if not dry and plain_fastq(a):
                gunzip_outputs(run, fq, log)
            out.hops, out.failed = hops, failed
            return out
        if out.missing:
            hops.append((src, out.why))
        else:
            # 找到了文件但下载 / md5 / 大小 / 转换失败: 记下原因, 继续换下一个源 (坏文件已由 fetch_file 删除或留作续传).
            # 磁盘满、Ctrl-C 换源没有意义, 直接结束; 外层 (download_backend) 仍会按 --retries 整条链重试.
            hops.append((src, f"{src}/{name} ({out.why})" if out.why else src))
            failed.add(src)
            if procs.STOP.is_set() or progress_mod.classify_failure(None, out.why) in ("disk", "interrupted"):
                break
    if failed:
        out = Outcome(False, "; ".join(w for _, w in hops), method=out.method, hops=hops[:-1])
        out.attempts, out.failed = list(hops), failed
        return out
    out.hops = hops[:-1]
    out.why = "; ".join(w for _, w in hops)
    out.attempts = list(hops)
    return out


def fallbacks(a, tools, kf, chosen):
    """auto 模式 (--backend / --source / --downloader 都没指定) 下, 原生下载失败后依次回退的后端: 已可用的 kingfisher、iseq、sra-tools."""
    if any(getattr(a, k, "auto") != "auto" for k in ("backend", "source", "downloader")):
        return []
    return [n for n in FALLBACK_ORDER if n != chosen and available(n, tools, kf)]


def iseq_cmd(exe, run, a, fq, extra=()):
    """iseq -i <run> -o <fq> -t <线程> [-g]: -g 输出 fastq.gz (-f 只要 fastq 时不加); extra = --backend-args 原样追加."""
    cmd = [exe, "-i", run, "-o", str(fq), "-t", str(max(1, a.threads))]
    if not plain_fastq(a):
        cmd.append("-g")
    return cmd + list(extra)


def run_iseq(run, a, tools, fq, log, runner=None, dry=False, extra=()):
    """iseq 下载一个 run 到 <fq>: 日志、完成标记、gzip 校验与其它后端共用 (调用方负责). -f sra 不支持, 返回 missing."""
    runner = runner or procs.run
    if sra_only(a):
        return Outcome(False, "iseq 只输出 fastq / fastq.gz, 不支持 -f sra", missing=True, method="iseq")
    cmd = iseq_cmd(tools["iseq"], run, a, fq, extra)
    if dry:
        return Outcome(True, " ".join(cmd), method="iseq")
    log.write("# " + " ".join(cmd) + "\n")
    log.flush()
    pos = _log_pos(log)
    with run_tmp(fq, run) as tmp:
        env = env_for(tools["iseq"])
        env["TMPDIR"] = str(tmp)
        rc = runner(cmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
    if rc != 0:
        tail = progress_mod.summarize_error(_log_since(log, pos))
        return Outcome(False, f"iseq 退出码 {rc}" + (f": {tail}" if tail else ""), method="iseq")
    return Outcome(True, method="iseq")


def kingfisher_path(a):
    return find_kingfisher(a.kingfisher_bin, a.conda_env)
