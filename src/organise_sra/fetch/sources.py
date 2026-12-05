"""download 的数据源解析 (只解析, 不下载): NCBI SDL (aws-http) 与 ENA sra_ftp (ena-sra).

数据源回退链 (--source auto): ena-fastq -> aws-http -> ena-sra -> sra-tools. 这里的函数都不碰网络,
文本由调用方取得后传入, 便于离线测试.
  SDL: https://locate.ncbi.nlm.nih.gov/sdl/2/retrieve?&acc=<run>&accept-alternate-locations=yes (2026-12-05 实测 JSON 结构)
    result[].files[]: type (sra / vdbcache / bam ...), name, size, md5, noqual (lite 版为 true), locations[]:
    service (s3 / gs / ncbi), link, payRequired (请求者付费链接为 true).
"""
import json
import re

SDL_API = "https://locate.ncbi.nlm.nih.gov/sdl/2/retrieve?&acc={run}&accept-alternate-locations=yes"


def sdl_sra(text):
    """SDL 的 JSON 文本 -> (https 链接, md5, 字节数) 或 None (无可用的免费 S3 完整 .sra / 响应不是合法 JSON).
    只取 type == sra、非 noqual (非 lite)、service == s3、payRequired 不为 true 的 https 链接."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    for bundle in data.get("result", []) if isinstance(data, dict) else []:
        if not isinstance(bundle, dict) or bundle.get("status", 200) != 200:
            continue
        for f in bundle.get("files", []):
            if f.get("type") != "sra" or f.get("noqual") or str(f.get("name", "")).endswith(".lite"):
                continue
            for loc in f.get("locations", []):
                link = str(loc.get("link", ""))
                if loc.get("service") == "s3" and not loc.get("payRequired") and link.startswith("https://"):
                    size = f.get("size")
                    return link, str(f.get("md5") or ""), int(size) if str(size).isdigit() else 0
    return None


def row_sra_files(row):
    """ENA filereport / search 的一行 (dict) -> [(https 网址, md5, 字节数)] (sra_ftp, 排除 lite); 没有返回 [].
    md5 / 字节数缺失或与网址数不一致时给 ("", 0), 此时只能按大小以外的方式校验 (调用方按 md5 为空处理)."""
    urls = [u for u in row.get("sra_ftp", "").split(";") if u]
    if not urls:
        return []
    md5s, sizes = row.get("sra_md5", "").split(";"), row.get("sra_bytes", "").split(";")
    same = len(md5s) == len(sizes) == len(urls)
    out = []
    for i, u in enumerate(urls):
        if re.search(r"lite", u.rsplit("/", 1)[-1], re.I):
            continue
        out.append(("https://" + re.sub(r"^(ftp|https?)://", "", u), md5s[i] if same else "",
                    int(sizes[i]) if same and sizes[i].isdigit() else 0))
    return out
