"""ENA filereport / search 解析与批量查询 (ena-fastq 与 ena-sra 数据源)."""
import re
import urllib.parse
import urllib.request

from ...core import network
from .ncbi_sdl import row_sra_files

_ENA_FIELDS = "run_accession,fastq_ftp,fastq_md5,fastq_bytes,submitted_ftp,submitted_md5,sra_ftp,sra_md5,sra_bytes"


ENA_API = ("https://www.ebi.ac.uk/ena/portal/api/filereport?accession={run}&result=read_run"
           f"&fields={_ENA_FIELDS}&format=tsv")


ENA_SEARCH = ("https://www.ebi.ac.uk/ena/portal/api/search?result=read_run&query={query}"
              f"&fields={_ENA_FIELDS}&format=tsv&limit=0")


ENA_CHUNK = 50                                   # 一次 ENA 查询的 run 数 (URL 长度上限内)


def http_text(url, timeout=60):
    with network.opener().open(url, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def row_files(row):
    """filereport 的一行 (dict) -> [(https 网址, md5, 字节数)]; 没有 fastq 使用已提交的 FASTQ 直链."""
    urls, md5s, sizes = (row.get(k, "").split(";") for k in ("fastq_ftp", "fastq_md5", "fastq_bytes"))
    if not urls or not urls[0]:
        submitted = [u for u in row.get("submitted_ftp", "").split(";") if u and re.search(r"\.(?:fastq|fq)\.gz$", u, re.I)]
        checksums = row.get("submitted_md5", "").split(";")
        if not submitted:
            return []
        return [("https://" + re.sub(r"^(ftp|https?)://", "", u), checksums[i] if len(checksums) == len(row.get("submitted_ftp", "").split(";")) else "", 0)
                for i, u in enumerate(row.get("submitted_ftp", "").split(";")) if u in submitted]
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
    return row_sra_files(rows[0]) if rows else []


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
    a.ena_sra_cache.setdefault(run, row_sra_files(rows[0]) if rows else [])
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
                sra[acc] = row_sra_files(row)
        for r in part:
            out.setdefault(r, [])
            if sra is not None:
                sra.setdefault(r, [])
    return out
