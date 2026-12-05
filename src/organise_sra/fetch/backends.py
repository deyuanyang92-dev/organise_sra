"""download 的下载后端: aria2 / wget (ENA https) / sra-tools (prefetch + fasterq-dump) / kingfisher.

计划、限量、.done 标记与重试仍在 download.py; 这里只管「怎么把一个 run 的 fastq.gz 弄到 fastq 目录」.

  auto 探测顺序 (2026-12-05 用户定): aria2 -> kingfisher -> wget -> sra-tools; 只看程序在不在, 不联网.
  ENA 后端 (aria2 / wget): 先查 ENA filereport 取 fastq_ftp (转 https)、fastq_md5、fastq_bytes, 再逐个文件下载.
    续传: 有 .aria2 控制文件或文件小于 fastq_bytes -> 保留残留, 直接续传 (-c);
          大小已够但 md5 / gzip 校验失败 -> 删掉坏文件重下 (否则 -c 会把已满的坏文件当成已完成而跳过).
    ENA 查不到该 run (如刚提交) -> auto 回退 sra-tools, 没装则报错说明.
  sra-tools: prefetch --max-size u (不限单文件大小) -> fasterq-dump --split-3 -> pigz (没有则 gzip) -> 删 .sra.
"""
import hashlib
import os
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from time import sleep

from ..exceptions import UsageError
from .kingfisher import conda_bases, find_kingfisher

BACKENDS = ["aria2", "wget", "sra-tools", "kingfisher"]
AUTO_ORDER = ["aria2", "kingfisher", "wget", "sra-tools"]
ENA_API = ("https://www.ebi.ac.uk/ena/portal/api/filereport?accession={run}&result=read_run"
           "&fields=run_accession,fastq_ftp,fastq_md5,fastq_bytes&format=tsv")
NAMED_ENVS = ("srabench", "kingfisher")        # 先查这几个名字的 conda 环境, 再扫全部环境
FILE_TRIES = 4
RETRY_WAIT = 2
TOOLS = ("aria2c", "wget", "prefetch", "fasterq-dump", "pigz", "gzip")


def find_tool(name, hint=None):
    """PATH -> hint 环境目录 (--conda-env / --kingfisher-bin) -> 名为 srabench / kingfisher 的 conda 环境 -> 其余环境."""
    p = shutil.which(name)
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
    env["PATH"] = os.pathsep.join([str(Path(exe).parent), env.get("PATH", "")])
    for k in ("all_proxy", "ALL_PROXY"):
        if env.get(k, "").lower().startswith("socks"):
            env.pop(k)
    return env


def available(name, tools, kf):
    if name == "aria2":
        return bool(tools["aria2c"])
    if name == "wget":
        return bool(tools["wget"])
    if name == "sra-tools":
        return bool(tools["prefetch"] and tools["fasterq-dump"])
    return bool(kf)


def choose(a, tools, kf):
    """-> (后端名, 说明). 显式 --backend 缺程序报 UsageError; auto 按 AUTO_ORDER 取第一个可用的.
    给了 -m 或 --kingfisher-bin (只有 kingfisher 用得上) 时 auto 把 kingfisher 提到最前."""
    need = {"aria2": "aria2c", "wget": "wget", "sra-tools": "prefetch + fasterq-dump", "kingfisher": "kingfisher"}
    if a.backend != "auto":
        if not available(a.backend, tools, kf):
            raise UsageError(f"--backend {a.backend}: 找不到 {need[a.backend]} "
                             "(查过 PATH 与 conda 环境; 用 --conda-env 指定所在环境)")
        return a.backend, "指定"
    order = list(AUTO_ORDER)
    pinned = bool(a.methods or a.kingfisher_bin)
    if pinned:
        order.remove("kingfisher")
        order.insert(0, "kingfisher")
    for n in order:
        if available(n, tools, kf):
            return n, "auto 探测 " + " > ".join(order) + (" (-m / --kingfisher-bin 指定, kingfisher 优先)" if pinned else "")
    raise UsageError("auto: aria2c、kingfisher、wget、prefetch+fasterq-dump 一个都没找到 "
                     "(查过 PATH 与 conda 环境; 用 --conda-env 指定所在环境)")


# ---- ENA ------------------------------------------------------------------------------------------------

def http_text(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:     # 走环境里的 http(s)_proxy
        return r.read().decode("utf-8", errors="replace")


def ena_files(run, fetch=http_text):
    """ENA filereport -> [(https 网址, md5, 字节数)]; 查不到或没有 fastq 返回 []."""
    lines = [x for x in fetch(ENA_API.format(run=run)).splitlines() if x.strip()]
    if len(lines) < 2:
        return []
    head = lines[0].split("\t")
    row = dict(zip(head, lines[1].split("\t") + [""] * len(head)))
    urls, md5s, sizes = (row.get(k, "").split(";") for k in ("fastq_ftp", "fastq_md5", "fastq_bytes"))
    if not urls or not urls[0] or not (len(urls) == len(md5s) == len(sizes)):
        return []
    return [("https://" + re.sub(r"^(ftp|https?)://", "", u), m, int(s)) for u, m, s in zip(urls, md5s, sizes)]


def md5_file(p):
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 24), b""):
            h.update(b)
    return h.hexdigest()


def prepare_file(path, md5, size, no_md5, gz_check):
    """下载前处理已有文件 -> 'done' (已完整且校验通过) | 'resume' (保留残留续传) | 'fresh' (无文件或已删坏文件)."""
    side = path.with_name(path.name + ".aria2")
    if not path.exists():
        side.unlink(missing_ok=True)
        return "fresh"
    n = path.stat().st_size
    if side.exists() or n < size:
        return "resume"
    if n == size:
        if (not no_md5 and md5_file(path) == md5) or (no_md5 and gz_check(path)):
            return "done"
    path.unlink()                          # 已满但校验失败, 或比 fastq_bytes 还大: 删掉重下
    side.unlink(missing_ok=True)
    return "fresh"


def ena_cmd(name, url, fq, threads):
    if name == "aria2":
        n = str(max(1, min(threads, 16)))
        return ["aria2c", "-c", "-x", n, "-s", n, "--auto-file-renaming=false", "--console-log-level=warn",
                "--summary-interval=0", "--max-tries=5", "--retry-wait=3",
                "--auto-save-interval=5", "-d", str(fq), "-o", url.rsplit("/", 1)[1], url]
    return ["wget", "-c", "-nv", "-P", str(fq), url]


class Outcome:
    def __init__(self, ok, why="", missing=False, verified=False, method=""):
        self.ok, self.why, self.missing, self.verified, self.method = ok, why, missing, verified, method


def run_ena(name, run, a, tools, fq, log, gz_check, fetch=None, runner=None, dry=False):
    """aria2 / wget 下载一个 run 的全部 fastq. -> Outcome; dry 时 why 里放将执行的命令."""
    try:
        files = ena_files(run, fetch or http_text)
    except OSError as e:
        return Outcome(False, f"查询 ENA 失败: {e}")
    if not files:
        return Outcome(False, f"ENA 没有 {run} 的 fastq 文件", missing=True)
    runner = runner or subprocess.run
    exe = tools["aria2c" if name == "aria2" else "wget"]
    env = env_for(exe)
    cmds = []
    for url, md5, size in files:
        path = fq / url.rsplit("/", 1)[1]
        state = prepare_file(path, md5, size, a.no_md5, gz_check) if not dry else "fresh"
        if state == "done":
            continue
        cmd = ena_cmd(name, url, fq, a.download_threads)
        cmd[0] = exe
        cmds.append(" ".join(cmd))
        if dry:
            continue
        log.write(f"# {state}: {' '.join(cmd)}\n")
        log.flush()
        for k in range(FILE_TRIES):          # 代理下 TLS 握手会偶发失败 (2026-12-05 实测约 1/3), 续传无损, 就地快速重试
            rc = runner(cmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
            if rc == 0:
                break
            log.write(f"# 退出码 {rc}, 第 {k + 1}/{FILE_TRIES} 次\n")
            log.flush()
            sleep(RETRY_WAIT)
        if rc != 0:
            return Outcome(False, f"{name} 退出码 {rc}: {path.name}", method=f"ena-{name}")
        got = path.stat().st_size if path.exists() else -1
        if got != size:
            return Outcome(False, f"{path.name} 大小 {got} != fastq_bytes {size}", method=f"ena-{name}")
        if not a.no_md5 and md5_file(path) != md5:
            path.unlink()                  # 坏文件当场删, 下一次重试从头下
            return Outcome(False, f"{path.name} md5 不符, 已删除", method=f"ena-{name}")
    if dry:
        return Outcome(True, "; ".join(cmds), method=f"ena-{name}")
    return Outcome(True, verified=not a.no_md5, method=f"ena-{name}")


# ---- sra-tools ------------------------------------------------------------------------------------------

def run_sratools(run, a, tools, fq, log, runner=None, dry=False):
    """prefetch --max-size u -> fasterq-dump --split-3 -> pigz / gzip -> 删 .sra. prefetch 自带续传, 失败时 .sra 残留保留."""
    runner = runner or subprocess.run
    sra_dir = fq / ".sra"
    th = str(max(1, a.extraction_threads))
    env = env_for(tools["prefetch"])
    cmds = [[tools["prefetch"], "--max-size", "u", "-O", str(sra_dir), run],
            [tools["fasterq-dump"], "--split-3", "-e", th, "-O", str(fq), "-t", str(sra_dir / ".tmp"),
             str(sra_dir / run / f"{run}.sra")]]
    if dry:
        return Outcome(True, "; ".join(" ".join(c) for c in cmds), method="sra-tools")
    (sra_dir / ".tmp").mkdir(parents=True, exist_ok=True)
    for c in cmds:
        log.write("# " + " ".join(c) + "\n")
        log.flush()
        rc = runner(c, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
        if rc != 0:
            return Outcome(False, f"{Path(c[0]).name} 退出码 {rc}", method="sra-tools")
    fastqs = sorted(p for p in fq.glob(f"{run}*.fastq") if re.match(rf"^{run}(_[12])?\.fastq$", p.name))
    if not fastqs:
        return Outcome(False, "fasterq-dump 没有产出 fastq", method="sra-tools")
    zipper = ([tools["pigz"], "-p", th, "-f"] if tools["pigz"] else [tools["gzip"] or "gzip", "-f"])
    rc = runner([*zipper, *map(str, fastqs)], stdout=log, stderr=subprocess.STDOUT, env=env).returncode
    if rc != 0:
        return Outcome(False, f"压缩退出码 {rc}", method="sra-tools")
    shutil.rmtree(sra_dir / run, ignore_errors=True)
    shutil.rmtree(sra_dir / ".tmp", ignore_errors=True)
    try:
        sra_dir.rmdir()
    except OSError:
        pass
    return Outcome(True, method="sra-tools")


def kingfisher_path(a):
    return find_kingfisher(a.kingfisher_bin, a.conda_env)
