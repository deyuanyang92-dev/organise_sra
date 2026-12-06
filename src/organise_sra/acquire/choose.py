"""选后端: 显式 --backend / --source / --downloader 的冲突检查、auto 探测顺序、auto 模式下的回退后端.

  --backend: aria2 / axel / curl / wget (= 原生 + 该引擎) / sra-tools (= --source sra-tools) / kingfisher / iseq / native.
  显式 --backend 与显式 --source / --downloader 冲突时报 UsageError.
  auto 探测顺序 (只看程序在不在, 不联网): aria2 > axel > curl > wget > kingfisher > iseq > sra-tools > urllib.
"""
from ..core.exceptions import UsageError
from .formats import sra_only
from .transports.external import ENGINES, EXE

BACKENDS = ["native", *ENGINES, "sra-tools", "kingfisher", "iseq"]
# 原生直连下载 (HTTPS 引擎) 在前, kingfisher / iseq / sra-tools 在后 (它们也是原生下载失败后的回退, 见 fallbacks);
# urllib: 标准库兜底, 永远可用
AUTO_ORDER = ["aria2", "axel", "curl", "wget", "kingfisher", "iseq", "sra-tools", "urllib"]
NATIVE_ENGINES = ("aria2", "axel", "curl", "wget", "urllib")
FALLBACK_ORDER = ["kingfisher", "iseq", "sra-tools"]
NEED = {**EXE, "sra-tools": "prefetch + fasterq-dump", "kingfisher": "kingfisher", "iseq": "iseq"}


def available(name, tools, kf):
    if name == "urllib":
        return True
    if name in EXE:
        return bool(tools[EXE[name]])
    if name == "sra-tools":
        return bool(tools["prefetch"] and tools["fasterq-dump"])
    if name == "iseq":
        return bool(tools.get("iseq"))
    return bool(kf)


def choose(a, tools, kf):
    """-> (后端名, 说明); 后端名是 aria2 / axel / curl / wget (HTTPS 数据源 + 该引擎) / sra-tools / kingfisher.
    显式 --backend 缺程序报 UsageError, 且与显式 --source / --downloader 冲突时也报错; 显式 --downloader 或
    --source 时不用 kingfisher; 都是 auto 时按 AUTO_ORDER 取第一个可用的 (给了 -m 或 --kingfisher-bin 时 kingfisher 提到最前).
    显式 --source aws-http / ena-sra 缺 fasterq-dump 报 UsageError (auto 回退链里则只是跳过该源)."""
    backend = getattr(a, "backend", "auto")
    source = getattr(a, "source", "auto")
    dl = getattr(a, "downloader", "auto")
    if backend != "auto":
        if backend in EXE and dl not in ("auto", backend):
            raise UsageError(f"--backend {backend} 与 --downloader {dl} 冲突 (--backend {backend} 就是用 {backend} 下载)")
        if backend in EXE and source == "sra-tools":
            raise UsageError(f"--backend {backend} 与 --source sra-tools 冲突 (sra-tools 不用 HTTPS 下载引擎)")
        if backend == "sra-tools" and source not in ("auto", "sra-tools"):
            raise UsageError(f"--backend sra-tools 与 --source {source} 冲突")
        if backend == "kingfisher" and (source != "auto" or dl != "auto"):
            raise UsageError("--backend kingfisher 不能与 --source / --downloader 同用 (kingfisher 自带数据源与下载方法, 见 -m)")
        if backend == "iseq" and (source != "auto" or dl != "auto"):
            raise UsageError("--backend iseq 不能与 --source / --downloader 同用 (iseq 自带数据源)")
        name, how = backend, "指定"
        if backend == "native":                      # 原生直连: 取第一个可用的 HTTPS 引擎 (urllib 兜底), 或 --downloader 指定的
            name = dl if dl != "auto" else next(n for n in AUTO_ORDER if n in NATIVE_ENGINES and available(n, tools, kf))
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
                         + (f", 或 organise-sra config set tools.{name} /path/to/{name}" if name in ("kingfisher", "iseq") else "")
                         + ("; kingfisher 在 conda 环境里: organise-sra config set conda_env <环境名或路径>" if name == "kingfisher" else "") + ")")
    return _need_fasterq(name=name, source=source, tools=tools, a=a), how


def _need_fasterq(name, source, tools, a=None):
    if source in ("aws-http", "ena-sra") and not tools["fasterq-dump"] and not (a is not None and sra_only(a)):
        raise UsageError(f"--source {source}: 下载 .sra 后需要 fasterq-dump 转成 fastq.gz, 但找不到 "
                         "(查过 PATH 与 conda 环境; 用 --conda-env 指定所在环境)")
    return name


# ---- ENA ------------------------------------------------------------------------------------------------


def fallbacks(a, tools, kf, chosen):
    """auto 模式 (--backend / --source / --downloader 都没指定) 下, 原生下载失败后依次回退的后端: 已可用的 kingfisher、iseq、sra-tools."""
    if any(getattr(a, k, "auto") != "auto" for k in ("backend", "source", "downloader")):
        return []
    return [n for n in FALLBACK_ORDER if n != chosen and available(n, tools, kf)]
