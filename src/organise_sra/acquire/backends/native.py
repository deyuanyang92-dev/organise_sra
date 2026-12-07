"""native 后端: 数据源回退链 (ena-fastq -> aws-http -> ena-sra -> sra-tools) x HTTPS 传输 (aria2 / axel / curl / wget / urllib).

  ena-fastq: ENA filereport 取 fastq_ftp (转 https)、fastq_md5、fastq_bytes, 逐个文件下载.
  aws-http:  NCBI SDL API 取 S3 上的 .sra (免费链接 + 官方 md5), 下载校验后 fasterq-dump --split-3 + pigz / gzip, 删 .sra.
  ena-sra:   ENA 的 sra_ftp (排除 lite), 同样下 .sra 再转换. (2026-12-05 实测 SRR390728 / ERR3335404 的 sra_ftp 为空, 尽力而为)
  sra-tools: prefetch --max-size u -> fasterq-dump --split-3 -> pigz (没有则 gzip) -> 删 .sra.
只有「该源没有这个 run / 缺工具」才换下一个源; 已找到文件但下载校验失败也换源, 但整条链的重试由 engine (--retries) 负责.
有 .aria2 / .st 控制文件或文件小于预期大小 -> 保留残留续传; 大小已够但 md5 / gzip 校验失败 -> 删坏文件重下.
"""
import gzip
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from time import sleep
from urllib.parse import urlsplit

from ...core import debug, procs
from ...core import progress as progress_mod
from ...core.tool_env import subprocess_env
from ..formats import plain_fastq, sra_only
from ..reporter import current, record_fallback, record_tool
from ..sources import ena
from ..sources.base import SOURCE_CHAIN, effective_chain
from ..sources.ncbi_sdl import SDL_API, sdl_sra
from ..sources.sratools import finish_sra, run_sratools
from ..sourcestate import is_slow_or_timeout
from ..transports.base import SIDECARS, connection_count, hit_slow
from ..transports.external import EXE, engine_cmd
from .base import FIXED, Capabilities, Outcome, Probe, log_pos, log_since, register

HTTP_AUTH_ERROR = re.compile(
    r"\b(?:HTTP(?:/\d(?:\.\d)?)?(?:\s+error)?\s+|(?:status|error)\s*[:=]?\s*|response\s+)40[137]\b"
    r"|\b(?:401\s+Unauthorized|403\s+Forbidden|407\s+Proxy Authentication Required)\b",
    re.I,
)


def md5_file(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 24), b""):
            h.update(b)
    return h.hexdigest()


def prepare_file(path, md5, size, no_md5, gz_check):
    """下载前处理已有文件 -> 'done' (已完整且校验通过) | 'resume' (保留残留续传) | 'fresh' (无文件或已删坏文件).
    md5 为空 (数据源没给) 时按 no_md5 处理; size 为 0 (未知) 时只有控制文件在才续传, 否则重下."""
    sides = [path.with_name(path.name + s) for s in SIDECARS]
    if not path.exists():
        for sd in sides:
            sd.unlink(missing_ok=True)
        return "fresh"
    n = path.stat().st_size
    if any(sd.exists() for sd in sides) or (size and n < size):
        return "resume"
    no_md5 = no_md5 or not md5
    if n and (n == size or (not size and not no_md5)):
        if (not no_md5 and md5_file(path) == md5) or (no_md5 and gz_check(path)):
            return "done"
    path.unlink()                          # 已满但校验失败, 或比 fastq_bytes 还大, 或大小未知: 删掉重下
    for sd in sides:
        sd.unlink(missing_ok=True)
    return "fresh"


def speed_kw(a):
    """--min-speed / --min-speed-time -> engine_cmd 的关键字参数 (没开就是 None)."""
    return {"min_speed": getattr(a, "min_speed_bytes", None), "min_time": getattr(a, "min_speed_time", 30) or 30}


def ena_cmd(name, url, fq, connections, extra=(), max_rate=None, **slow):
    """aria2 / axel / curl / wget 下载 url 到 fq/<网址文件名> 的完整命令; extra (--backend-args) 放在网址之前."""
    return engine_cmd(name, url, Path(fq) / url.rsplit("/", 1)[1], connections, max_rate, extra, **slow)


def connections_for(a, name, source):
    requested = a.connections
    # Preserve explicit large requests so the engine can report its legal limit.
    if getattr(a, "connections_forced", False) or source not in ("ena-fastq", "ena-sra"):
        return requested
    return connection_count(name, requested, source)


def fetch_file(name, exe, url, dest, a, log, runner, extra=(), md5="", size=0, gz_check=None, source=None, run=None):
    """用引擎 name 把 url 下到 dest, 带原地快速重试 (代理下 TLS 握手会偶发失败, 续传无损) 与大小 / md5 校验.
    -> (是否成功, 失败原因, 命令串); 通过校验后文件已就位. md5 校验失败当场删文件."""
    env = subprocess_env(exe)
    state = prepare_file(dest, md5, size, a.no_md5, gz_check or (lambda p: True))
    if state == "done":
        return True, "", ""
    cmd = engine_cmd(name, url, dest, connections_for(a, name, source), getattr(a, "max_rate_bytes", None), extra, **speed_kw(a))
    cmd[0] = exe
    watchdog = watch_options(name, dest, a)
    details = [f"max-rate={cmd[5]}", f"min-speed={cmd[6]}", f"window={cmd[7]}s"] if name == "urllib" else None
    log.write(f"# {state}: {dest.name}\n")
    rc, slow, output, terminal_error = 1, False, "", ""
    for k in range(FILE_TRIES):
        record_tool(a, run or dest.name, source or "https", cmd, log,
                    tool="urllib" if name == "urllib" else EXE[name], details=details)
        pos = log_pos(log)
        rc = runner(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, **watchdog).returncode
        output = log_since(log, pos)
        if rc == 0 or procs.STOP.is_set():
            break
        kind = progress_mod.classify_failure(rc, output)
        if kind == "interrupted":
            break
        if kind in ("notfound", "disk") or HTTP_AUTH_ERROR.search(output):
            terminal_error = next((line for line in reversed(output.splitlines())
                                   if (kind in ("notfound", "disk") and progress_mod.classify_failure(None, line) == kind)
                                   or HTTP_AUTH_ERROR.search(line)), "")
            log.write("# 确定性错误，停止文件重试\n")
            log.flush()
            break
        if speed_kw(a)["min_speed"] and hit_slow(name, rc, output):
            slow = True                    # 慢速熔断: 原地重试只会继续慢, 直接放弃这个源 (残留文件保留续传)
            log.write("# slow_speed: 慢速熔断, 不原地重试, 换下一个源\n")
            log.flush()
            break
        if "connection refused" in output.lower() or is_slow_or_timeout(output):
            break
        log.write(f"# 退出码 {rc}, 第 {k + 1}/{FILE_TRIES} 次\n")
        log.flush()
        if k + 1 < FILE_TRIES:
            sleep(RETRY_WAIT)
    if rc != 0:
        tail = debug.sanitize(progress_mod.summarize_error(terminal_error or output))
        if slow:
            return False, (f"slow_speed: {name} 低于 {a.min_speed_bytes} B/s 持续 {speed_kw(a)['min_time']}s: {dest.name}"
                           + (f" ({tail})" if tail else "")), " ".join(cmd)
        return False, f"{name} exit {rc}: {dest.name}" + (f" ({tail})" if tail else ""), " ".join(cmd)
    got = dest.stat().st_size if dest.exists() else -1
    if got <= 0:
        return False, f"{dest.name}: empty or missing download", " ".join(cmd)
    if size and got != size:
        return False, f"{dest.name} 大小 {got} != 预期 {size}", " ".join(cmd)
    if md5 and not a.no_md5 and md5_file(dest) != md5:
        dest.unlink()                      # 坏文件当场删, 下一次重试从头下
        return False, f"{dest.name} md5 不符, 已删除", " ".join(cmd)
    return True, "", " ".join(cmd)


def watch_options(name, dest, a):
    limit = speed_kw(a)
    if name not in ("wget", "axel") or not limit["min_speed"]:
        return {}

    def observe():
        try:
            stat = dest.stat()
        except FileNotFoundError:
            return 0
        if name == "axel" and hasattr(stat, "st_blocks"):
            return min(stat.st_size, stat.st_blocks * 512)
        return stat.st_size

    return {"transfer_watch": (observe, limit["min_time"], limit["min_speed"])}


def ena_output_names(run, files):
    names = [urlsplit(url).path.rsplit("/", 1)[-1] for url, _, _ in files]
    if len(set(names)) == len(names) and all(re.fullmatch(rf"{run}(?:_[12])?\.fastq\.gz", n) for n in names):
        return names
    if len(files) == 1:
        return [f"{run}.fastq.gz"]
    return [f"{run}_{i}.fastq.gz" for i in range(1, len(files) + 1)]


def run_ena(name, run, a, tools, fq, log, gz_check, fetch=None, runner=None, dry=False, extra=()):
    """ena-fastq 数据源: 用引擎 name (aria2 / axel / curl / wget) 下载一个 run 的全部 fastq. -> Outcome;
    dry 时 why 里放将执行的命令. 文件信息优先取 a.ena_cache (download 在并发前批量查好的); 缓存里没有才逐条查."""
    try:
        files = ena.ena_lookup(run, a, "fastq", fetch)
    except OSError as e:
        return Outcome(False, f"查询 ENA 失败: {e}")
    if not files:
        return Outcome(False, f"ENA 没有 {run} 的 fastq 文件", missing=True)
    runner = runner or procs.run
    exe = engine_exe(name, tools)
    cmds = []
    total = sum(size for _, _, size in files) if all(size for _, _, size in files) else None
    finished = 0
    rep = current(a)
    for (url, md5, size), output in zip(files, ena_output_names(run, files)):
        path = fq / output
        if dry:
            cmd = engine_cmd(name, url, path, connections_for(a, name, "ena-fastq"),
                             getattr(a, "max_rate_bytes", None), extra, **speed_kw(a))
            cmd[0] = exe
            cmds.append(" ".join(debug.redact_command(cmd)))
            continue
        if rep and len(files) > 1:
            rep.transfer_file(run, finished, total)
        ok, why, _ = fetch_file(name, exe, url, path, a, log, runner, extra, md5, size, gz_check, "ena-fastq", run)
        if not ok:
            return Outcome(False, why, method=f"ena-{name}")
        finished += size or path.stat().st_size
    if dry:
        return Outcome(True, debug.sanitize("; ".join(cmds)), method=f"ena-{name}")
    return Outcome(True, verified=not a.no_md5 and all(md5 for _, md5, _ in files), method=f"ena-{name}")


def run_sra_http(src, name, run, a, tools, fq, log, locate, runner=None, dry=False, extra=()):
    """aws-http / ena-sra 数据源: 引擎下载 .sra (校验 md5 与大小) -> fasterq-dump --split-3 -> pigz / gzip -> 删 .sra.
    locate() -> (url, md5, size) 或 (None, 原因, 0) 表示该源没有这个 run (missing, 回退链换下一个源)."""
    if not tools["fasterq-dump"] and not sra_only(a) and not dry:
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
        cmd = engine_cmd(name, url, sra, connections_for(a, name, src), getattr(a, "max_rate_bytes", None), extra, **speed_kw(a))
        cmd[0] = exe
        description = " ".join(debug.redact_command(cmd))
        if not sra_only(a):
            conv = [tools["fasterq-dump"] or "fasterq-dump", *FIXED["fasterq-dump"],
                    "-e", str(max(1, a.threads)), "-O", str(fq), str(sra)]
            description += "; " + " ".join(debug.redact_command(conv))
        return Outcome(True, debug.sanitize(description), method=method)
    sra_dir.mkdir(parents=True, exist_ok=True)
    ok, why, _ = fetch_file(name, exe, url, sra, a, log, runner, extra, md5, size, source=src, run=run)
    if not ok:
        return Outcome(False, why, method=method)       # .sra 残留保留, 重试时续传
    out = finish_sra(run, sra, a, tools, fq, log, runner, sra_dir, method, source=src)
    return out


def run_http(name, run, a, tools, fq, log, gz_check, fetch=None, runner=None, dry=False, extra=()):
    """HTTPS 引擎 name + 数据源回退链 (a.source: auto = ena-fastq -> aws-http -> ena-sra -> sra-tools, 或单个源).
    只有某个源「没有这个 run / 缺工具」才换下一个; 已找到文件但下载校验失败直接返回失败 (外层重试). -> Outcome,
    .hops 记录被跳过的源. 最后一个源也没有时返回 missing=True 的 Outcome, why 汇总全部原因."""
    runner = runner or procs.run
    fetch = fetch or ena.http_text
    chain = effective_chain(a)
    state = getattr(a, "source_state", None)           # 批内降级 (只在内存): 慢速 / 超时的源挪到队尾
    if state:
        chain = state.order(chain)
    hops, failed = [], set()
    out = Outcome(False, "没有可用数据源", missing=True)
    debug.trace(
        f"download route run={run} transport={name} sources={chain} "
        f"min_speed={getattr(a, 'min_speed', None)} min_speed_time={getattr(a, 'min_speed_time', None)}"
    )
    for src in chain:
        if hops and not dry:
            previous, why = hops[-1]
            record_fallback(a, run, previous, why, src, log, failed=previous in failed)
        debug.trace(f"source attempt run={run} source={src} transport={name}")
        if src == "ena-fastq" and sra_only(a):
            out = Outcome(False, "ena-fastq: -f sra 只要 .sra, 该源只有 fastq.gz", missing=True)
        elif src == "ena-fastq":
            out = run_ena(name, run, a, tools, fq, log, gz_check, fetch, runner, dry, extra)
        elif src == "aws-http":
            def locate():
                got = sdl_sra(fetch(SDL_API.format(run=run)))
                return got if got else (None, f"aws-http: SDL 没有 {run} 的免费 S3 .sra (或响应无法解析)", 0)
            out = run_sra_http(src, name, run, a, tools, fq, log, locate, runner, dry, extra)
        elif src == "ena-sra":
            def locate():
                files = ena.ena_lookup(run, a, "sra", fetch)
                return files[0] if files else (None, f"ena-sra: ENA 没有 {run} 的 sra_ftp", 0)
            out = run_sra_http(src, name, run, a, tools, fq, log, locate, runner, dry, extra)
        else:
            if not (tools["prefetch"] and tools["fasterq-dump"]):
                out = Outcome(False, "未装 sra-tools (prefetch + fasterq-dump), 无法回退 "
                                     "(--source sra-tools 或 --conda-env 指定所在环境)", missing=True)
            else:
                out = run_sratools(run, a, tools, fq, log, runner, dry, extra=[])    # --backend-args 是给 HTTPS 引擎的
        if state and not dry and not out.missing:
            state.record(src, run, not out.ok and is_slow_or_timeout(out.why))
        if out.ok:
            debug.trace(f"source selected run={run} source={src} method={out.method}")
            if not dry and plain_fastq(a):
                gunzip_outputs(run, fq, log)
            out.hops, out.failed = hops, failed
            return out
        if out.missing:
            debug.trace(f"source fallback {run}: {src}: {out.why} (resource missing)")
            hops.append((src, out.why))
        else:
            # 找到了文件但下载 / md5 / 大小 / 转换失败: 记下原因, 继续换下一个源 (坏文件已由 fetch_file 删除或留作续传).
            # 磁盘满、Ctrl-C 换源没有意义, 直接结束; 外层 (download_backend) 仍会按 --retries 整条链重试.
            hops.append((src, f"{src}/{name} ({out.why})" if out.why else src))
            debug.trace(f"source fallback {run}: {src}: {out.why} (attempt failed)")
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


def engine_exe(name, tools):
    """引擎的可执行文件: urllib 用当前 Python, 其余取探测到的路径."""
    return sys.executable if name == "urllib" else tools[EXE[name]]


def gunzip_outputs(run, fq, log):
    """把 <run>*.fastq.gz 流式解压成 .fastq 并删掉 .gz (先写临时文件再替换)."""
    for p in sorted(fq.glob(f"{run}*.fastq.gz")):
        if not re.match(rf"^{run}(_[1-9]\d*)?\.fastq\.gz$", p.name):
            continue
        out, tmp = p.with_name(p.name[:-3]), p.with_name(p.name[:-3] + ".part")
        log.write(f"# gunzip {p.name}\n")
        with gzip.open(p, "rb") as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        os.replace(tmp, out)
        p.unlink()


FILE_TRIES = 4


RETRY_WAIT = 2


class NativeBackend:
    name = "native"

    def capabilities(self):
        return Capabilities(formats=frozenset({"fastq.gz", "fastq", "sra"}), resume=True, rate_limit=True, connections=True,
                            partial=False, sources=tuple(SOURCE_CHAIN), native_md5=False)

    def probe(self, a, deep=False):
        tools = getattr(a, "tools", None) or {}
        engines = [n for n, exe in EXE.items() if n != "urllib" and tools.get(exe)]
        return Probe("native", True, sys.executable, "", [f"HTTPS 引擎: {' '.join(engines + ['urllib'])}"],
                     [] if engines else ["未装 aria2c / axel / curl / wget, 只用内置 urllib (较慢)"])

    def check(self, a):
        return []

    def fetch(self, run, ctx):
        a = ctx.a
        if a.backend_name == "sra-tools":                       # --backend-args 是给 HTTPS 引擎的, sra-tools 照旧也带上 (旧行为)
            return run_sratools(run, a, ctx.tools, ctx.fq, ctx.log, ctx.runner, ctx.dry, extra=ctx.extra)
        return run_http(a.backend_name, run, a, ctx.tools, ctx.fq, ctx.log, ctx.gz_check, ctx.fetch, ctx.runner, ctx.dry, ctx.extra)

    def dry_run_cmd(self, run, ctx):
        return self.fetch(run, ctx).why


register(NativeBackend())
