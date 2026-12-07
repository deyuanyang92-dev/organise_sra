"""download 的单 run 部分下载: 只取前 N Gb 碱基或前 N 个 spot, 用于快速组装线粒体或抽样测试.

模式 (--partial-mode):
  ena-stream  ENA 的 fastq.gz 经 HTTPS 流式解压, 累计碱基数首次 >= 目标 (或 spot 数 = 目标) 时在完整 read 处停止,
              重新压缩 (pigz, 没有则 gzip), 主动关闭连接. 双端两路同步读, 两端 read 数严格相等; 碱基数按两端合计.
  sra-chunks  fastq-dump --split-3 --gzip -N <起> -X <止> 远程按 spot 区间取; --chunks N>1 时把目标量均分到头/中/尾
              N 个等距区间 (需总 spots, 来自 ENA read_count), 再把各段 gzip 成员拼接成一个合法 .fastq.gz.
  auto        --chunks > 1 或 ENA 没有 fastq.gz -> sra-chunks, 否则 ena-stream.
部分下载不校验官方 MD5, 只做 gzip 完整性检查 + 双端 read 数一致; .done/<run>.json 记 partial: true 与目标/实际量.
"""
import contextlib
import gzip
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

from ..core import network, procs, tool_env
from ..core.exceptions import DataError, UsageError
from .backends.base import run_tmp
from .reporter import record_tool
from .sources import ena

MODES = ["auto", "ena-stream", "sra-chunks"]
META_API = ("https://www.ebi.ac.uk/ena/portal/api/filereport?accession={run}&result=read_run"
            "&fields=run_accession,fastq_ftp,read_count,base_count&format=tsv")
# curl 退出码 23 = 写出端提前关闭 (我们主动断开), 调用外部命令流式读取时视为预期信号, 不算失败
CURL_EARLY_CLOSE = 23


class Spec:
    """部分下载的目标: head_bases (碱基数) 或 max_spots 二选一."""

    def __init__(self, head_gb=None, max_spots=None, mode="auto", chunks=1):
        self.head_gb, self.max_spots, self.mode, self.chunks = head_gb, max_spots, mode, chunks

    @property
    def head_bases(self):
        return int(round(self.head_gb * 1e9)) if self.head_gb else 0

    @property
    def label(self):
        t = f"head_gb={self.head_gb:g}" if self.head_gb else f"max_spots={self.max_spots}"
        return t + (f" chunks={self.chunks}" if self.chunks > 1 else "")


def spec_from_args(a):
    """命令行 -> Spec 或 None (没给 --head-gb / --max-spots). 非法组合报 UsageError."""
    head, spots, chunks = a.head_gb, a.max_spots, a.chunks
    if head is not None and spots is not None:
        raise UsageError("--head-gb 与 --max-spots 互斥, 只能给一个")
    if head is None and spots is None:
        if chunks != 1 or a.partial_mode != "auto":
            raise UsageError("--chunks / --partial-mode 只在给了 --head-gb 或 --max-spots 时有意义")
        return None
    if head is not None and head <= 0:
        raise UsageError("--head-gb 必须大于 0")
    if spots is not None and spots <= 0:
        raise UsageError("--max-spots 必须大于 0")
    if chunks < 1:
        raise UsageError("--chunks 必须 >= 1")
    if chunks > 1 and a.partial_mode == "ena-stream":
        raise UsageError("--chunks > 1 只能用 --partial-mode sra-chunks (或 auto): ena-stream 是顺序流, 取不了中段和尾段")
    return Spec(head, spots, a.partial_mode, chunks)


# ---- FASTQ 流 -----------------------------------------------------------------------------------------

def read_record(f):
    """读一条 4 行 FASTQ -> (4 行 bytes 的元组, 序列长度); 干净结束返回 None; 残缺 (不足 4 行) 报 DataError."""
    head = f.readline()
    if not head:
        return None
    rest = [f.readline() for _ in range(3)]
    if (not all(rest) or not head.startswith(b"@") or not rest[1].startswith(b"+")
            or len(rest[0].rstrip(b"\r\n")) != len(rest[2].rstrip(b"\r\n"))):
        raise DataError("FASTQ 记录残缺或格式不对: " + head[:60].decode("utf-8", "replace").strip())
    return (head, *rest), len(rest[0].rstrip(b"\r\n"))


class Writer:
    """gzip 写出: 有 pigz 用 pigz -c (多线程), 否则 gzip 模块."""

    def __init__(self, path, pigz=None, threads=4, on_tool=None):
        self.path = Path(path)
        self.proc = None
        if pigz:
            self.fh = open(self.path, "wb")
            cmd = [pigz, "-c", "-p", str(threads)]
            if on_tool:
                on_tool(cmd, "pigz")
            self.proc = procs.spawn(cmd, stdin=subprocess.PIPE, stdout=self.fh)
            self.out = self.proc.stdin
        else:
            self.out = gzip.open(self.path, "wb")

    def write(self, rec):
        self.out.write(b"".join(rec))

    def close(self):
        try:
            self.out.close()
        except BrokenPipeError:
            pass
        if self.proc:
            rc = self.proc.wait()
            self.fh.close()
            if rc:
                raise DataError(f"pigz 退出码 {rc}")


def truncate(readers, writers, head_bases=0, max_spots=0):
    """多路 (单端 1 路, 双端 2 路) 同步读 FASTQ, 写到对应 writer, 直到累计碱基 >= head_bases 或 spot 数 = max_spots.
    停在完整 read (对) 之后, 所以实际量可能略多于目标, 不会少. -> (spots, bases, exhausted);
    exhausted = 流先于目标结束 (整个 run 比目标小). 双端某一路先结束报 DataError."""
    spots = bases = 0
    while True:
        if max_spots and spots >= max_spots or head_bases and bases >= head_bases:
            return spots, bases, False
        recs = [read_record(r) for r in readers]
        if all(x is None for x in recs):
            return spots, bases, True
        if any(x is None for x in recs):
            raise DataError(f"双端文件 read 数不一致 (第 {spots + 1} 条起一端已结束)")
        for w, (rec, _n) in zip(writers, recs):
            w.write(rec)
        spots += 1
        bases += sum(n for _rec, n in recs)


def count_fastq(path):
    """完整读一遍 gz: -> (spots, bases); gzip 损坏或 FASTQ 残缺抛 DataError (等价 gzip -t + 记录检查)."""
    spots = bases = 0
    try:
        with gzip.open(path, "rb") as f:
            while True:
                r = read_record(f)
                if r is None:
                    return spots, bases
                spots += 1
                bases += r[1]
    except (OSError, EOFError) as e:
        raise DataError(f"{Path(path).name} gzip 损坏: {e}") from e


def verify(paths):
    """部分下载的完整性: 每个文件 gzip 可读、记录完整; 双端各端 read 数相等. -> (spots, bases 两端合计)."""
    counts = [count_fastq(p) for p in paths]
    if len({c[0] for c in counts}) > 1:
        raise DataError("双端 read 数不一致: " + ", ".join(f"{p.name}={c[0]}" for p, c in zip(paths, counts)))
    return counts[0][0], sum(c[1] for c in counts)


# ---- 数据源 -------------------------------------------------------------------------------------------

def fetch_text(url):
    return ena.http_text(url)


def open_url(url):
    return network.open_url(url, timeout=60)


def run_cmd(cmd, log, env=None):
    return procs.run(cmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode


def run_meta(run):
    """ENA filereport -> {'files': [(url, 文件名)], 'spots': int, 'bases': int}; 查不到的字段为空/0."""
    rows = ena.parse_rows(fetch_text(META_API.format(run=run)))
    row = rows[0] if rows else {}
    urls = [u for u in row.get("fastq_ftp", "").split(";") if u]
    return {"files": [("https://" + u.split("://", 1)[-1], u.rsplit("/", 1)[-1]) for u in urls],
            "spots": int(row.get("read_count") or 0), "bases": int(row.get("base_count") or 0)}


def pick_files(run, files):
    """ENA 的 fastq 文件 -> 要流式读的文件: 有 _1 和 _2 取这两个 (忽略孤儿 reads 文件), 否则取 <run>.fastq.gz."""
    by = {n: u for u, n in files}
    if f"{run}_1.fastq.gz" in by and f"{run}_2.fastq.gz" in by:
        return [(by[f"{run}_1.fastq.gz"], f"{run}_1.fastq.gz"), (by[f"{run}_2.fastq.gz"], f"{run}_2.fastq.gz")]
    if f"{run}.fastq.gz" in by:
        return [(by[f"{run}.fastq.gz"], f"{run}.fastq.gz")]
    return [(u, n) for u, n in files][:1]


def resolve_mode(spec, meta):
    if spec.mode != "auto":
        return spec.mode
    return "sra-chunks" if spec.chunks > 1 or not meta["files"] else "ena-stream"


def chunk_ranges(total, target, chunks):
    """目标 target 个 spot, 总 total (0 = 未知) -> [(N, X)] 1 起算闭区间. chunks>1 时均分到头/中/尾等距区间,
    区间互不重叠; 总量未知或目标 >= 总量时退回单段."""
    if total and target >= total:
        return [(1, total)]
    if chunks <= 1 or not total:
        return [(1, target)]
    per = math.ceil(target / chunks)
    if per * chunks >= total:
        return [(1, total)]
    out = []
    for i in range(chunks):
        s = 1 + round(i * (total - per) / (chunks - 1))
        out.append((s, s + per - 1))
    return out


def target_spots(spec, meta):
    """sra-chunks 要取的 spot 数. --head-gb 用 总碱基/总 spots 换算 (近似); 缺这两个数直接报错, 不猜."""
    if spec.max_spots:
        return spec.max_spots
    if not (meta["spots"] and meta["bases"]):
        raise DataError("--head-gb 配 sra-chunks 需要该 run 的总 spots 与总碱基 (ENA read_count / base_count), "
                        "这次没查到; 改用 --max-spots, 或 --partial-mode ena-stream")
    return math.ceil(spec.head_bases / (meta["bases"] / meta["spots"]))


def fastq_dump_cmd(exe, run, n, x, outdir):
    return [exe, "--split-3", "--gzip", "-N", str(n), "-X", str(x), "-O", str(outdir), run]


# ---- 已有标记的取舍 -----------------------------------------------------------------------------------

def decide(info, spec):
    """已有 .done 内容 info (dict) 与本次目标 spec (None = 完整下载) -> (动作, 说明).
    动作: skip (沿用已有) / redo (删掉已有文件重下) / new (没有标记, 照常)."""
    if not info:
        return "new", ""
    if not info.get("partial"):
        return ("skip", "已有完整文件, 不做部分下载") if spec else ("skip", "")
    if spec is None:
        return "redo", "已有的是部分下载, 本次要完整下载: 删除后重下"
    if info.get("exhausted"):
        return "skip", "已有部分下载已含整个 run"
    if spec.head_gb and info.get("actual_bases", 0) >= spec.head_bases:
        return "skip", f"已有部分下载 ({info['actual_bases'] / 1e9:.3f} Gb) 已满足 --head-gb {spec.head_gb:g}"
    if spec.max_spots and info.get("actual_spots", 0) >= spec.max_spots:
        return "skip", f"已有部分下载 ({info['actual_spots']} spots) 已满足 --max-spots {spec.max_spots}"
    return "redo", "已有部分下载小于本次目标: 删除后重下"


def done_extra(spec, mode, spots, bases, exhausted):
    d = {"partial": True, "partial_mode": mode, "actual_bases": bases, "actual_spots": spots, "exhausted": exhausted}
    if spec.head_gb:
        d["target_head_gb"] = spec.head_gb
    else:
        d["target_max_spots"] = spec.max_spots
    if spec.chunks > 1:
        d["target_chunks"] = spec.chunks
    return d


# ---- 执行 ---------------------------------------------------------------------------------------------

def describe(run, spec, mode, meta, fq, exe=None):
    """--dry-run 的说明: 模式 / 目标 / 将用的网址或命令."""
    if mode == "ena-stream":
        fl = pick_files(run, meta["files"])
        tgt = f"head_gb={spec.head_gb:g} (>= {spec.head_bases} 碱基)" if spec.head_gb else f"max_spots={spec.max_spots}"
        return (f"partial ena-stream {tgt}: " + " + ".join(u for u, _ in fl) + f" -> {fq}/" + ",".join(n for _, n in fl))
    n = target_spots(spec, meta)
    rngs = chunk_ranges(meta["spots"], n, spec.chunks)
    cmds = " ; ".join(" ".join(fastq_dump_cmd(exe or "fastq-dump", run, s, x, "<tmp>")) for s, x in rngs)
    return f"partial sra-chunks {spec.label} (目标 {n} spots, 总 {meta['spots'] or '未知'}): {cmds}"


def stream_one(run, spec, meta, fq, tools, threads, on_tool=None):
    """ena-stream: -> (spots, bases, exhausted, [输出路径]). 先写 .partial 临时文件, 校验通过才改名."""
    fl = pick_files(run, meta["files"])
    if not fl:
        raise DataError(f"ENA 没有 {run} 的 fastq.gz 链接")
    tmps = [fq / (n + ".partial") for _, n in fl]
    resps, writers = [], []
    try:
        for url, _ in fl:
            if on_tool:
                on_tool(["urllib", url], "urllib", [spec.label])
            resps.append(open_url(url))
        readers = [gzip.GzipFile(fileobj=r) for r in resps]
        writers = [Writer(t, tools.get("pigz"), threads, on_tool) for t in tmps]
        try:
            spots, bases, exhausted = truncate(readers, writers, spec.head_bases, spec.max_spots or 0)
        except (OSError, EOFError) as e:
            raise DataError(f"ENA 流读取失败: {e}") from e
        finally:
            for r in [*readers, *resps]:
                with contextlib.suppress(OSError, BrokenPipeError):
                    r.close()                          # 主动断开连接, 提前关闭是预期信号
        for w in writers:
            w.close()
        writers = []
        vs, vb = verify(tmps)
        if (vs, vb) != (spots, bases):
            raise DataError(f"校验与写出不一致: 写出 {spots}/{bases}, 读回 {vs}/{vb}")
        outs = [fq / n for _, n in fl]
        for t, o in zip(tmps, outs):
            os.replace(t, o)
        return spots, bases, exhausted, outs
    finally:
        for w in writers:
            with contextlib.suppress(Exception):
                w.close()
        for t in tmps:
            if t.exists():
                t.unlink()


def chunks_one(run, spec, meta, fq, exe, env, log, on_tool=None):
    """sra-chunks: -> (spots, bases, exhausted, [输出路径])."""
    n = target_spots(spec, meta)
    rngs = chunk_ranges(meta["spots"], n, spec.chunks)
    parts = []
    with run_tmp(fq, run) as tmp:
        for i, (s, x) in enumerate(rngs):
            d = tmp / f"c{i}"
            d.mkdir()
            cmd = fastq_dump_cmd(exe, run, s, x, d)
            if on_tool:
                on_tool(cmd, "fastq-dump")
            rc = run_cmd(cmd, log, {**(env or os.environ), "TMPDIR": str(tmp)})
            if rc:
                raise DataError(f"fastq-dump 退出码 {rc} (区间 {s}-{x})")
            parts.append(d)
        names = [f"{run}_1.fastq.gz", f"{run}_2.fastq.gz"]
        if not all((parts[0] / x).exists() for x in names):
            names = [f"{run}.fastq.gz"]
        outs = []
        for nm in names:
            tgt = fq / (nm + ".partial")
            with open(tgt, "wb") as o:
                for d in parts:
                    if not (d / nm).exists():
                        raise DataError(f"fastq-dump 区间输出缺 {nm}")
                    with open(d / nm, "rb") as src:
                        shutil.copyfileobj(src, o)          # gzip 成员直接拼接仍是合法 gzip
            outs.append(tgt)
        try:
            spots, bases = verify(outs)
            finals = [fq / t.name[:-len(".partial")] for t in outs]
            for t, o in zip(outs, finals):
                os.replace(t, o)
        finally:
            for t in outs:
                if t.exists():
                    t.unlink()
    got_all = bool(meta["spots"]) and spots >= meta["spots"]
    return spots, bases, got_all, finals


def download_partial(run, a, fq, history, row, done, write_done, run_files, gb):
    """一个 run 的部分下载. 改写并返回 row (status: done / dry_run / failed)."""
    spec = a.partial
    row["partial_target"] = spec.label
    try:
        meta = run_meta(run)
    except OSError as e:
        row.update(status="failed", note=f"查询 ENA 失败: {e}")
        return row
    mode = resolve_mode(spec, meta)
    row["partial_mode"] = mode
    exe = tool_env.find_tool("fastq-dump", a.conda_env or a.kingfisher_bin) if mode == "sra-chunks" else None
    try:
        if a.dry_run:
            row.update(status="dry_run", note=describe(run, spec, mode, meta, fq, exe)
                       + ("" if mode != "sra-chunks" or exe else " [警告: 找不到 fastq-dump]"))
            return row
        if mode == "sra-chunks" and not exe:
            raise UsageError("--partial-mode sra-chunks 需要 fastq-dump (sra-tools), 找不到: 用 conda 装 sra-tools, "
                             "或改 --partial-mode ena-stream")
    except (DataError, UsageError) as e:
        row.update(status="failed", note=str(e)[:300])
        return row
    for p in run_files(fq, run, ["fastq.gz"]):             # 要覆盖的旧文件 (redo / --force)
        p.unlink()
    rep = getattr(a, "reporter", None)
    if rep:
        rep.start(run, mode, "python" if mode == "ena-stream" else "fastq-dump")
    log = fq / "logs" / f"{run}.log"
    why, sec = "", 0
    for attempt in range(1, a.retries + 2):
        t0 = time.time()
        try:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"\n# attempt {attempt}: partial {mode} {spec.label}\n")

                def on_tool(cmd, name, details=None):
                    record_tool(a, run, mode, cmd, fh, tool=name, details=details)

                if mode == "ena-stream":
                    spots, bases, exh, outs = stream_one(run, spec, meta, fq, a.tools, a.threads, on_tool)
                else:
                    spots, bases, exh, outs = chunks_one(run, spec, meta, fq, exe, None, fh, on_tool)
        except (DataError, OSError) as e:
            why = str(e)
            history(run, "failed", f"partial:{mode}", round(time.time() - t0), why)
            continue
        sec = round(time.time() - t0)
        write_done(done, run, f"partial:{mode}", outs, sec, done_extra(spec, mode, spots, bases, exh))
        row.update(status="done", method=f"partial:{mode}", seconds=sec, size_Gb=gb(outs), verify="gzip ok",
                   files=";".join(p.name for p in outs),
                   note=f"部分下载 {spots} spots / {bases / 1e9:.3f} Gb" + ("; 已含整个 run" if exh else ""))
        history(run, "done", f"partial:{mode}", sec, f"{spec.label}; {spots} spots {bases} bases")
        return row
    row.update(status="failed", note=f"{why} (见 logs/{run}.log)"[:300])
    return row
