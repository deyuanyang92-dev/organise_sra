"""doctor --benchmark: 实测各 HTTP 数据源的真实吞吐与 aria2c 多连接增益, 给出推荐回退链 (只读; --apply 才写 config.json).

每个源取一个公开测试 Run 的真实文件, 用 Range: bytes=0-<N-1> 流式读入内存丢弃 (不写盘), 量 TTFB 与 MB/s;
不做 ping / HEAD 假测速. 请求使用当前进程代理策略. 下载方式对比: aria2c 单连接 vs 多连接各跑
BENCH_SECONDS 秒 (经 core/procs, 超时杀进程组), 临时目录用后清理. 正常 download 不会调用本模块.

排序规则 (RULE_TEXT 在输出里明示):
  1. 实测可用 (ok) 的源排在失败的源前面;
  2. 可用的源按「有效速率」降序, 有效速率 = 实测 MB/s, fastq.gz 直出的源 (ena-fastq) 再除以 FASTQ_PREFERENCE (0.70),
     即 fastq.gz 源只要不低于 .sra 源速率的 70% 就排前面 (省去 fasterq-dump 转换与磁盘);
  3. 没测到的 / 失败的源按内置顺序排在可用源之后; sra-tools 固定垫底作兜底.
"""

import os
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from types import SimpleNamespace

from ..core import config, debug, network, procs, tool_env
from .sources import ena
from .sources.base import SOURCE_CHAIN
from .sources.ncbi_sdl import SDL_API, sdl_sra

DEFAULT_RUN = "SRR390728"  # 小而稳定的公开测试 Run (ENA / NCBI SDL 均有; 见 docs/design.md)
DEFAULT_MB = 8
DEFAULT_TIMEOUT = 8
FASTQ_PREFERENCE = 0.70  # fastq.gz 直出源的速率只要 >= 0.70 x .sra 源就优先
BENCH_SECONDS = 5  # aria2c 单 / 多连接对比各跑多久 (到时杀进程)
BENCH_CONNECTIONS = 8
GAIN_MIN = 1.3  # 多连接相对单连接至少快这么多倍才推荐 aria2
HTTP_SOURCES = ("ena-fastq", "aws-http", "ena-sra")
FORMAT_OF = {
    "ena-fastq": "fastq.gz",
    "aws-http": ".sra (需转换)",
    "ena-sra": ".sra (需转换)",
    "sra-tools": ".sra (需转换)",
}
KINGFISHER_OF = {"ena-fastq": "ena-ftp", "aws-http": "aws-http"}  # 源 -> kingfisher 方法 (ena-sra 没有对应方法)
RULE_TEXT = (
    f"排序规则: 先按实测有效速率降序, fastq.gz 直出源 (ena-fastq) 速率除以 {FASTQ_PREFERENCE:g} 再比 "
    f"(不低于 .sra 源 {FASTQ_PREFERENCE:.0%} 即排前, 省转换); 不可用的源排后; sra-tools 固定垫底."
)


def measure(url, mb=DEFAULT_MB, timeout=DEFAULT_TIMEOUT):
    """GET url 的前 mb MiB (Range) 读入内存丢弃 -> {status, ttfb_ms, mbps, bytes, note}.
    status: ok (收到数据; 到 timeout 秒时已收到的部分照样算速率) | timeout (一个字节都没收到) |
    blocked (401/403/429 或连接被拒) | unavailable (404 / 其它错误)."""
    want = max(1, int(mb * 1024 * 1024))
    req = urllib.request.Request(url, headers={"Range": f"bytes=0-{want - 1}"})
    t0 = time.monotonic()
    got, t1 = 0, t0
    try:
        with network.open_url(req, timeout=timeout) as r:
            t1 = time.monotonic()
            while got < want and time.monotonic() - t0 < timeout:
                b = r.read(min(1 << 16, want - got))
                if not b:
                    break
                got += len(b)
    except urllib.error.HTTPError as e:
        kind = "blocked" if e.code in (401, 403, 429) else "unavailable"
        return {"status": kind, "ttfb_ms": None, "mbps": None, "bytes": 0, "note": f"HTTP {e.code}"}
    except (socket.timeout, TimeoutError):
        debug.trace_exception(f"benchmark read timeout url={url} bytes={got} elapsed={time.monotonic() - t0:.3f}s")
        if got == 0:
            return {"status": "timeout", "ttfb_ms": None, "mbps": None, "bytes": 0, "note": f"{timeout}s 内无数据"}
    except (urllib.error.URLError, OSError) as e:
        debug.trace(f"benchmark failed url={url} bytes={got} elapsed={time.monotonic() - t0:.3f}s")
        why = str(getattr(e, "reason", e))
        kind = "timeout" if "timed out" in why else "blocked" if "refused" in why.lower() else "unavailable"
        return {"status": kind, "ttfb_ms": None, "mbps": None, "bytes": 0, "note": why[:80]}
    t2 = time.monotonic()
    if got == 0:
        return {"status": "timeout", "ttfb_ms": round((t1 - t0) * 1000), "mbps": None, "bytes": 0, "note": "无数据"}
    span = max(t2 - t1, 1e-6)
    return {
        "status": "ok",
        "ttfb_ms": round((t1 - t0) * 1000),
        "mbps": got / span / 1e6,
        "bytes": got,
        "note": "" if got >= want else f"仅 {got / 1e6:.1f} MB ({'到时限' if t2 - t0 >= timeout else '文件较小'})",
    }


def locate(run, fetch=None):
    """-> {源: (url 或 None, 原因)}: 复用 download 同一套解析 (ENA filereport / NCBI SDL), 每个源取第一个文件."""
    fetch = fetch or ena.http_text
    a = SimpleNamespace(ena_cache=None, ena_sra_cache=None)
    out = {}
    try:
        fq = ena.ena_lookup(run, a, "fastq", fetch)
        sra = ena.ena_lookup(run, a, "sra", fetch)
    except OSError as e:
        fq, sra = [], []
        out["ena-fastq"] = out["ena-sra"] = (None, f"ENA 查询失败: {e}"[:80])
    out.setdefault("ena-fastq", (fq[0][0], "") if fq else (None, "ENA 没有 fastq.gz"))
    out.setdefault("ena-sra", (sra[0][0], "") if sra else (None, "ENA 没有 sra_ftp"))
    try:
        got = sdl_sra(fetch(SDL_API.format(run=run)))
        out["aws-http"] = (got[0], "") if got else (None, "SDL 没有免费 S3 .sra")
    except OSError as e:
        out["aws-http"] = (None, f"SDL 查询失败: {e}"[:80])
    return out


def run_sources(run, mb, timeout, fetch=None, measure_fn=None):
    """逐源实测 -> [{source, format, url, status, ttfb_ms, mbps, bytes, note}] (顺序 = HTTP_SOURCES)."""
    measure_fn = measure_fn or measure
    urls = locate(run, fetch)
    rows = []
    for s in HTTP_SOURCES:
        url, why = urls[s]
        row = {"source": s, "format": FORMAT_OF[s], "url": url or ""}
        row.update(
            measure_fn(url, mb, timeout)
            if url
            else {"status": "unavailable", "ttfb_ms": None, "mbps": None, "bytes": 0, "note": why}
        )
        rows.append(row)
    return rows


def rank(rows):
    """实测行 -> 推荐回退链 [源, ...] (规则见模块文档); sra-tools 固定垫底."""
    ok = [r for r in rows if r["status"] == "ok" and r["mbps"]]
    ok.sort(key=lambda r: -(r["mbps"] / (FASTQ_PREFERENCE if r["format"] == "fastq.gz" else 1.0)))
    chain = [r["source"] for r in ok]
    chain += [s for s in SOURCE_CHAIN if s not in chain and s != "sra-tools"]
    return chain + ["sra-tools"]


def _dl_bytes(dirpath):
    """目录里文件实际落盘字节 (st_blocks, 稀疏文件按真实写入量; aria2 多连接按偏移写)."""
    return sum(os.stat(os.path.join(dirpath, f)).st_blocks * 512 for f in os.listdir(dirpath))


def _timed_aria(exe, url, n, seconds):
    """aria2c 下 url 共 seconds 秒 (超时由 procs.capture 杀进程组) -> 落盘字节 / 秒 (含握手). 临时目录必清理."""
    tmp = tempfile.mkdtemp(prefix="organise_sra_bench_")
    cmd = [
        exe,
        "--console-log-level=error",
        "--summary-interval=0",
        "--file-allocation=none",
        "--disk-cache=0",
        "--max-tries=1",
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "-x",
        str(n),
        "-s",
        str(n),
        "-k",
        "1M",
        "-d",
        tmp,
        "-o",
        "bench.bin",
        url,
    ]
    try:
        try:
            env = tool_env.subprocess_env(exe)
            cmd[1:1] = network.external_args("aria2")
            procs.capture(cmd, timeout=seconds, env=env)
        except subprocess.TimeoutExpired:
            pass  # 预期: 到时被杀
        return _dl_bytes(tmp) / seconds
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def compare_connections(rows, tool=None, seconds=BENCH_SECONDS, conns=BENCH_CONNECTIONS, timed=None):
    """最快的 HTTP 源上 aria2c 单连接 vs 多连接 -> dict(source, single, multi, gain, connections) 或 {skipped: 原因}.
    aria2c 经 core/tool_env.find_tool 跨环境查找, 找不到就跳过."""
    good = [r for r in rows if r["status"] == "ok" and r["mbps"]]
    if not good:
        return {"skipped": "没有可用的 HTTP 源"}
    exe = tool if tool is not None else tool_env.find_tool("aria2c")
    if not exe:
        return {"skipped": "未找到 aria2c (PATH / config tools.aria2c / conda 环境), 多连接增益未实测"}
    best = max(good, key=lambda r: r["mbps"])
    timed = timed or _timed_aria
    single, multi = timed(exe, best["url"], 1, seconds), timed(exe, best["url"], conns, seconds)
    return {
        "source": best["source"],
        "single": single / 1e6,
        "multi": multi / 1e6,
        "connections": conns,
        "gain": (multi / single) if single > 0 else None,
    }


def recommend(rows, comp):
    """-> {"sources": 链, "downloader": 引擎名或 None (None = 不改), "methods": kingfisher 方法链, "why": [说明]}."""
    chain = rank(rows)
    methods = [KINGFISHER_OF[s] for s in chain if s in KINGFISHER_OF] + ["prefetch"]
    why = []
    dl = None
    if comp.get("gain") is not None:
        if comp["gain"] >= GAIN_MIN:
            dl = "aria2"
            why.append(
                f"aria2c {comp['connections']} 连接比单连接快 {comp['gain']:.1f}x (>= {GAIN_MIN:g}) -> 推荐 aria2"
            )
        else:
            dl = "curl"
            why.append(f"多连接增益仅 {comp['gain']:.1f}x (< {GAIN_MIN:g}) -> 单连接 curl 足够")
    else:
        why.append("多连接增益未实测 -> 不改 native.transport")
    return {"sources": chain, "downloader": dl, "methods": methods, "why": why}


def format_report(run, mb, timeout, rows, comp, rec):
    proxy = (
        os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or os.environ.get("http_proxy") or "无 (直连)"
    )
    L = [
        f"下载测速 (Run {run}, 每源读 {mb:g} MiB, 超时 {timeout}s, 代理 {proxy})",
        f"  {'源':<10} {'格式':<14} {'状态':<12} {'TTFB ms':>8} {'MB/s':>8}  备注",
    ]
    for r in rows:
        t = "-" if r["ttfb_ms"] is None else str(r["ttfb_ms"])
        m = "-" if r["mbps"] is None else f"{r['mbps']:.2f}"
        L.append(f"  {r['source']:<10} {r['format']:<14} {r['status']:<12} {t:>8} {m:>8}  {r['note']}")
    if "skipped" in comp:
        L.append(f"下载方式对比: 跳过 ({comp['skipped']})")
    else:
        g = "-" if comp["gain"] is None else f"{comp['gain']:.2f}x"
        L.append(
            f"下载方式对比 (aria2c, 源 {comp['source']}, 各 {BENCH_SECONDS}s): 单连接 {comp['single']:.2f} MB/s, "
            f"{comp['connections']} 连接 {comp['multi']:.2f} MB/s, 增益 {g}"
        )
    L.append(RULE_TEXT)
    L.append("推荐回退链: " + " -> ".join(rec["sources"]))
    L.append("推荐 kingfisher.methods: " + " ".join(rec["methods"]))
    L.append("推荐 native.transport: " + (rec["downloader"] or "(不改)"))
    L += [f"  · {w}" for w in rec["why"]]
    return L


def apply_recommendation(rec, now=None):
    """把推荐写进 config.json (native.sources / native.transport / kingfisher.methods / native.benchmark_at);
    原来固定单源 (native.source != auto) 则重置为 auto. -> 提示行列表. 走 config.save (备份 .bak, 0600)."""
    cur = config.read()
    dl, notes = dict(cur["download"]), []
    dl["sources"] = list(rec["sources"])
    dl["methods"] = list(rec["methods"])
    dl["benchmark_at"] = (now or datetime.now()).strftime("%Y-%m-%dT%H:%M:%S")
    if rec["downloader"]:
        dl["downloader"] = rec["downloader"]
    if dl.get("backend") in (
        *config.TRANSPORT_BACKENDS,
        "sra-tools",
    ):  # v1 别名 (= native + 固定引擎 / 单源), 展开后再改
        if dl["backend"] in config.TRANSPORT_BACKENDS:
            dl.setdefault("downloader", dl["backend"])
        dl["backend"] = "native"
    if dl.get("source", "auto") != "auto":
        notes.append(f"原配置固定 native.source={dl['source']}, 已重置为 auto (否则推荐回退链不生效)")
        dl["source"] = "auto"
    p = config.save({"download": dl, "tools": cur["tools"], "ncbi": cur["ncbi"]})
    notes.append(
        f"已写入 {p}: native.sources={dl['sources']}, kingfisher.methods={dl['methods']}"
        + (f", native.transport={dl['downloader']}" if rec["downloader"] else "")
        + f", native.benchmark_at={dl['benchmark_at']}"
    )
    return notes
