"""sra-tools 数据源: prefetch -> fasterq-dump --split-3 -> pigz / gzip -> 删 .sra; 也是 .sra 下载后的转换步骤."""
import contextlib
import os
import re
import shutil
import subprocess
from pathlib import Path

from ...core import debug, procs
from ...core.tool_env import subprocess_env
from ..backends.base import FIXED, Outcome
from ..formats import plain_fastq, sra_only
from ..reporter import record_tool


def finish_sra(run, sra, a, tools, fq, log, runner, sra_dir, method, source="sra-tools"):
    """.sra -> fasterq-dump --split-3 -> pigz / gzip -> 删 sra_dir. 每个 run 用自己的 sra_dir/.tmp, 并发互不干扰."""
    if sra_only(a):                                        # -f sra: 只留 .sra, 不转换
        os.replace(sra, fq / f"{run}.sra")
        shutil.rmtree(sra_dir, ignore_errors=True)
        with contextlib.suppress(OSError):
            sra_dir.parent.rmdir()
        return Outcome(True, method=method)
    th = str(max(1, a.threads))
    env = subprocess_env(tools["fasterq-dump"])
    fq_extra = list(getattr(a, "fasterq_args_list", []) or [])
    (sra_dir / ".tmp").mkdir(parents=True, exist_ok=True)
    c = [tools["fasterq-dump"], *FIXED["fasterq-dump"], "-e", th, *fq_extra, "-O", str(fq), "-t", str(sra_dir / ".tmp"), str(sra)]
    record_tool(a, run, source, c, log, tool="fasterq-dump")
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
    record_tool(a, run, source, zcmd, log, tool="pigz" if tools["pigz"] else "gzip")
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
        return Outcome(True, "; ".join(" ".join(debug.redact_command(c)) for c in (pre, conv)), method="sra-tools")
    sra_dir.mkdir(parents=True, exist_ok=True)
    env = subprocess_env(tools["prefetch"])
    record_tool(a, run, "sra-tools", pre, log, tool="prefetch")
    rc = runner(pre, stdout=log, stderr=subprocess.STDOUT, env=env).returncode
    if rc != 0:
        return Outcome(False, f"{Path(pre[0]).name} 退出码 {rc}", method="sra-tools")
    return finish_sra(run, sra, a, tools, fq, log, runner, sra_dir, "sra-tools")
