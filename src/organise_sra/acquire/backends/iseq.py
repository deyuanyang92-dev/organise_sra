"""iseq 后端: iseq -i <run> -o <fq> -t <线程> [-g]; 日志、完成标记与 gzip 校验与其它后端共用 (调用方负责)."""
import subprocess

from ...core import debug, procs
from ...core import progress as progress_mod
from ...core.tool_env import subprocess_env
from ..formats import plain_fastq, sra_only
from ..reporter import record_tool
from .base import Capabilities, Outcome, Probe, log_pos, log_since, register, run_tmp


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
        return Outcome(True, " ".join(debug.redact_command(cmd)), method="iseq")
    pos = log_pos(log)
    with run_tmp(fq, run) as tmp:
        env = subprocess_env(tools["iseq"])
        env["TMPDIR"] = str(tmp)
        record_tool(a, run, "iseq (自动选源)", cmd, log, tool="iseq")
        rc = runner(cmd, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
    if rc != 0:
        tail = progress_mod.summarize_error(log_since(log, pos))
        return Outcome(False, f"iseq 退出码 {rc}" + (f": {tail}" if tail else ""), method="iseq")
    return Outcome(True, method="iseq")


class IseqBackend:
    name = "iseq"

    def capabilities(self):
        return Capabilities(formats=frozenset({"fastq.gz", "fastq"}), resume=False, rate_limit=False, connections=False,
                            partial=False, sources=(), native_md5=False)

    def probe(self, a, deep=False):
        exe = (getattr(a, "tools", None) or {}).get("iseq")
        return Probe("iseq", bool(exe), exe or "", "", [], [] if exe else ["mamba install -c bioconda iseq"])

    def check(self, a):
        return []

    def fetch(self, run, ctx):
        return run_iseq(run, ctx.a, ctx.tools, ctx.fq, ctx.log, ctx.runner, ctx.dry, ctx.extra)

    def dry_run_cmd(self, run, ctx):
        return self.fetch(run, ctx).why


register(IseqBackend())
