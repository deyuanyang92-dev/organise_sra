"""kingfisher 后端: 找 kingfisher 所在 conda 环境, 检查各下载方法要用的程序, 自动选可用方法, 并以 kingfisher get 下载一个 run.

kingfisher 自己按 -m 的方法链依次尝试 (ena-ascp / ena-ftp / aws-http / prefetch ...), 并用 --check-md5sums 校验.
不能与 --source / --downloader 组合 (那两个只属于 native 后端). 软件检查命令是 organise-sra doctor.
"""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ...core import debug, network, procs, progress
from ...core.exceptions import UsageError
from ...core.tool_env import ascp_key, conda_bases, env_prefix, find_tool, subprocess_env
from .. import envprobe
from ..reporter import record_tool
from ..transports.base import MAX_CONNECTIONS
from .base import FIXED, Capabilities, Outcome, Probe, log_pos, log_since, register, run_tmp

ASCP_HOST = ("fasp.sra.ebi.ac.uk", 33001)          # ENA 官方 Aspera 端点
# 方法 -> 需要的程序 (任一组满足即可)
NEEDS = {"ena-ascp": [["ascp"]], "ena-ftp": [["curl"], ["aria2c"]],
         "aws-http": [["aria2c", "fasterq-dump"], ["curl", "fasterq-dump"]],
         "prefetch": [["prefetch", "fasterq-dump"]], "aws-cp": [["aws", "fasterq-dump"]]}
# 默认尝试顺序 (2026-12-05 用户定: ena-ascp 移到最后, 避免国内 UDP 33001 超时拖慢整个 run)
AUTO_ORDER = ["aws-http", "prefetch", "ena-ftp", "ena-ascp"]


def find_kingfisher(path=None, conda_env=None):
    """-> kingfisher 可执行文件. 顺序: --kingfisher (文件或环境目录), --conda-env, $KINGFISHER, 当前 PATH,
    各 conda 安装下名为 kingfisher 的环境."""
    cands = []
    if path:
        p = Path(path).expanduser()
        cands.append(p / "bin" / "kingfisher" if p.is_dir() else p)
    if conda_env:
        pre = env_prefix(conda_env)
        if pre is None:
            raise UsageError(f"找不到 conda 环境 {conda_env!r} (查找于 {', '.join(str(b) for b in conda_bases())})")
        cands.append(pre / "bin" / "kingfisher")
    if path or conda_env:                       # 明确指定时不再回退到别处
        c = cands[-1]
        if c.is_file() and os.access(c, os.X_OK):
            return str(c.absolute())
        raise UsageError(f"{c} 不存在或不可执行")
    # 与 doctor / envprobe 共用同一套查找顺序 (tool_env.find_tool)
    p = find_tool("kingfisher")
    return str(Path(p).absolute()) if p else None


def child_env(kf, *, allow_unconfigured=False):
    """kingfisher 的子进程环境 (见 tool_env.subprocess_env)."""
    return subprocess_env(kf, conda_prefix=True, allow_unconfigured=allow_unconfigured)


PROBE_FILE = ("/vol1/fastq/SRR121/066/SRR12118866/SRR12118866_1.fastq.gz", 4117481)   # ENA 上 4 MB 的小文件
PROBE_HOURS = 6


def probe_ascp(ascp, key, tries=2, timeout=90, refresh=False):
    """真实下载一个 4 MB 文件, tries 次都成功才算可用; 结果缓存 PROBE_HOURS 小时.
    为什么不只测端口: 2026-10-28 本机 TCP 33001 每次都通、SSH 横幅也正常, 但 ascp 的 SSH 密钥交换
    约 3/4 次被中途丢包 (45 s 后 'Unable to connect via SSH'); 经代理时 SSH 稳定, 但 EBI 把 UDP 数据发往
    代理出口 IP 而失败. 只有直连稳定 (或代理软件开 TUN 模式) 时 ascp 才值得用, 否则每个 run 白等 ~50 s."""
    if network.current_policy() != "direct":
        debug.trace("ascp probe skipped: a direct route has not been enabled")
        return False
    if not refresh:
        cached = envprobe.read_ascp_probe(key, PROBE_HOURS)
        if cached is not None:
            return cached
    ok = True
    for _ in range(tries):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                procs.capture([ascp, "-QT", "-l", "300m", "-P", str(ASCP_HOST[1]), "-i", key,
                               f"era-fasp@{ASCP_HOST[0]}:{PROBE_FILE[0]}", tmp], timeout=timeout)
            except (OSError, subprocess.TimeoutExpired):
                pass
            f = Path(tmp) / Path(PROBE_FILE[0]).name
            if not (f.exists() and f.stat().st_size == PROBE_FILE[1]):
                ok = False
                break
    envprobe.write_ascp_probe(ok, key)
    return ok


def version(exe, env, args=("--version",)):
    try:
        r = procs.capture([exe, *args], env=env, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    lines = [x for x in (r.stdout + r.stderr).splitlines() if x.strip()]
    return lines[-1].strip()[:60] if lines else ""


def check(kf, probe=True, refresh=False):
    """-> dict: kingfisher, env, programs{名: 路径}, ascp_key, ascp_reachable, methods_ok[]."""
    env = child_env(kf, allow_unconfigured=True) if kf else dict(os.environ)
    progs = {p: find_tool(p, kf) or shutil.which(p, path=env["PATH"]) for p in
             ("fasterq-dump", "prefetch", "aria2c", "curl", "pigz", "aws", "ascp")}
    key = ascp_key()
    reach = probe_ascp(progs["ascp"], key, refresh=refresh) if probe and progs["ascp"] and key else None
    ok = []
    for m in AUTO_ORDER + ["aws-cp"]:
        if any(all(progs.get(x) for x in grp) for grp in NEEDS[m]):
            if m == "ena-ascp" and not (key and reach):
                continue
            ok.append(m)
    return {"kingfisher": kf, "kingfisher_version": version(kf, env) if kf else "",
            "env": str(Path(kf).parent.parent) if kf else "", "programs": progs, "ascp_key": key,
            "ascp_reachable": reach, "methods_ok": ok, "_env": env}


def auto_methods(info):
    return [m for m in AUTO_ORDER if m in info["methods_ok"]]


def report(info):
    p = info["programs"]
    lines = [f"kingfisher: {info['kingfisher'] or '未找到'} {info['kingfisher_version']}",
             "程序: " + ", ".join(f"{k} {'✓' if v else '✗'}" for k, v in p.items())]
    if p.get("ascp"):
        r = info["ascp_reachable"]
        lines.append(f"ascp: key {'✓ ' + info['ascp_key'] if info['ascp_key'] else '✗ (运行 ascli config ascp install)'}; "
                     f"试下载 {'成功, 启用 ena-ascp' if r else '失败, 不用 ena-ascp (见 docs/kingfisher.md §6)' if r is False else '未测'}")
    lines.append("可用方法 (默认顺序): " + (" ".join(auto_methods(info)) or "无"))
    return lines



def kingfisher_path(a):
    return find_kingfisher(a.kingfisher_bin, a.conda_env)


def kingfisher_cmd(kf, run, a, fq, force, extra=()):
    methods = a.methods
    if "ena-ascp" in methods and network.current_policy() != "direct":
        methods = [method for method in methods if method != "ena-ascp"]
        debug.trace("kingfisher: ena-ascp skipped because a direct route has not been enabled")
        if not methods:
            raise UsageError("kingfisher: ena-ascp requires a direct route")
    cmd = [kf, "get", "-r", run, "-m", *methods, "-f", *a.formats, "--output-directory", str(fq),
           "--download-threads", str(max(1, min(a.threads, MAX_CONNECTIONS))), "-t", str(a.threads),
           *FIXED["kingfisher"]]
    if not a.no_md5:
        cmd.append("--check-md5sums")
    if force:
        cmd.append("--force")
    if "ena-ascp" in methods and a.ascp_key and "--ascp-ssh-key" not in extra:
        cmd += ["--ascp-ssh-key", a.ascp_key]
    return cmd + list(extra)


class KingfisherBackend:
    name = "kingfisher"

    def capabilities(self):
        return Capabilities(formats=frozenset({"sra", "fastq", "fastq.gz", "fasta", "fasta.gz"}), resume=False,
                            rate_limit=False, connections=True, partial=False,
                            sources=("ena-ascp", "ena-ftp", "aws-http", "prefetch", "aws-cp"), native_md5=True)

    def probe(self, a, deep=False):
        try:
            kf = find_kingfisher(getattr(a, "kingfisher_bin", None), getattr(a, "conda_env", None))
        except UsageError as e:
            return Probe("kingfisher", False, "", "", [str(e)], [])
        if not kf:
            return Probe("kingfisher", False, "", "", [], ["bash scripts/install_kingfisher.sh",
                                                           "mamba create -n kingfisher -c conda-forge -c bioconda kingfisher"])
        info = check(kf, probe=deep)
        return Probe("kingfisher", bool(info["methods_ok"]), kf, info["kingfisher_version"], report(info), [])

    def check(self, a):
        kf = find_kingfisher(getattr(a, "kingfisher_bin", None), getattr(a, "conda_env", None))
        return report(check(kf, probe=False))

    def fetch(self, run, ctx):
        """单次尝试: kingfisher get -r <run> ...; 读本次尝试写入日志的部分, 解析 'Method X worked'. 重试由 engine 负责."""
        cmd = kingfisher_cmd(ctx.kf, run, ctx.a, ctx.fq, ctx.force, ctx.extra)
        if ctx.dry:
            return Outcome(True, " ".join(debug.redact_command(cmd)), method="kingfisher")
        network.require_route()
        start = cmd.index("-m") + 1
        stop = cmd.index("-f", start)
        methods = cmd[start:stop]
        record_tool(ctx.a, run, ",".join(methods), cmd, ctx.log, tool="kingfisher",
                    details=["-m " + " ".join(methods), f"-t {ctx.a.threads}",
                             f"--download-threads {cmd[cmd.index('--download-threads') + 1]}",
                             *(["--check-md5sums"] if "--check-md5sums" in cmd else [])])
        pos = log_pos(ctx.log)
        with run_tmp(ctx.fq, run) as tmp:
            rc = (ctx.runner or procs.run)(cmd, stdout=ctx.log, stderr=subprocess.STDOUT,
                                           env={**(ctx.env or os.environ), "TMPDIR": str(tmp)}).returncode
        text = log_since(ctx.log, pos)
        used = re.findall(r"Method (\S+) worked", text)
        method = used[-1] if used else ""
        if rc != 0:
            tail = progress.summarize_error(text)
            return Outcome(False, f"kingfisher 退出码 {rc}" + (f": {tail}" if tail else ""), method=method)
        return Outcome(True, method=method)

    def dry_run_cmd(self, run, ctx):
        return " ".join(debug.redact_command(kingfisher_cmd(ctx.kf, run, ctx.a, ctx.fq, ctx.force, ctx.extra)))


register(KingfisherBackend())
