"""下载流程与每个 run 的后端调度。"""
import copy
import datetime
import shutil
import sys
import time
from pathlib import Path

from ..catalog import source, typedict
from ..catalog.classify import empty_notice, split_empty
from ..core import config, debug, layout, procs, progress, speed, tool_env
from ..core.exceptions import UsageError
from ..core.io.intable import read_ids
from ..core.io.tsv import columns, num, read_tsv, write_tsv
from ..core.paths import data_dir, outdir_of
from ..ncbi.eutils import Eutils, EutilsError
from ..ncbi.options import identity
from . import choose as choose_mod
from . import doctor, merge, partial, status, tablemode
from . import plan as plan_mod
from . import summary as summary_mod
from .backends.base import FetchContext, split_args
from .backends.kingfisher import auto_methods, check, child_env, kingfisher_path, report
from .longread import confirm_long_read, confirm_reused, export_plan, plan_stem, run_long_read, save_plan
from .plan import print_types
from .pool import LOCK, read_done, run_pool, target_text, write_done
from .registry import REGISTRY
from .reporter import Reporter, record_fallback
from .reporter import start_run as reporter_start
from .request import DEFAULT_METHODS, bioproject_runs, planned, read_exclude
from .sources.ena import ENA_CHUNK, ena_batch
from .sourcestate import SourceState
from .transports.base import SIDECARS, parse_rate
from .transports.external import ENGINES
from .verify import check_files, gb, gz_ok, run_files


def run(a, eutils=None):
    if a.list_types:
        rows = typedict.list_types(typedict.load(a.type_dict))
        print_types(rows, bool(getattr(a, "verbose", False)))
        return 0
    if a.check_env:
        print("\n".join(doctor.report(a.conda_env or a.kingfisher_bin)))
        return 0
    tablemode.prepare(a)
    if a.methods and "auto" in a.methods:                            # -m auto = 内置回退链 (不指定 kingfisher 方法)
        if len(a.methods) > 1:
            raise UsageError("-m auto 不能与具体方法同用")
        a.methods = None
    tablemode.validate(a)
    merge.check_args(a)
    a.partial = partial.spec_from_args(a)
    cfg = config.load_download()                                     # 配置文件错误在这里报 UsageError (退出码 2)
    for k in config.LIST_KEYS:                                       # 命令行给了就整体替换配置里的值
        if getattr(a, k) is None:
            setattr(a, k, cfg.get(k, []))
    a.backend_args_list = split_args(a.backend_args)       # 引号不匹配在这里就报 UsageError (退出码 2)
    a.fasterq_args_list = split_args(a.fasterq_args)
    a.max_rate_bytes = parse_rate(a.max_rate)
    a.min_speed_bytes = speed.parse(getattr(a, "min_speed", tool_env.DOWNLOAD_DEFAULTS["min_speed"]), "--min-speed")   # 整数字节/秒; 空 = 不熔断
    a.source_state = SourceState()                                    # 批内数据源降级 (只在内存)
    a.ena_sra_cache = {}
    a.ena_cache = {}
    a.confirmed_now = False
    if a.table_mode:                                                 # 已盘点目录: 先筛选 (--dry-run 到此为止)
        rc = tablemode.run_selection(a)
        if rc is not None:
            return rc
    ids = None
    dec = plan_mod.Decision("none")
    inputs = {}
    use_plan = not a.check_only and (planned(a) or a.runs or a.run_identifiers or a.bioprojects) \
        and not (planned(a) and (a.dry_run or a.merge != "none"))      # 计划模式的 dry-run / 合并依赖 plan_meta, 不复用
    if planned(a):
        source.check(a)
        if not a.runinfo_file:
            source.read_inputs(a)
    elif a.runs or a.run_identifiers or a.bioprojects:
        source.check(a)
        ids = source.read_inputs(a)
    if use_plan:
        inputs = plan_mod.fingerprint_inputs(a)
        dec = plan_mod.decide(outdir_of(a), inputs, refresh=a.refresh_plan)
        for m in dec.msgs:
            print(f"[06_download] {m}")
    if dec.reused:
        d = data_dir(a)
        runs, projects = [x["run"] for x in dec.plan["runs"]], []
        srcs = [dec.plan.get("src_desc", "")]
    elif planned(a):
        try:
            runs, d, src = run_long_read(a, eutils)
        except (EutilsError, OSError) as e:
            print(f"[06_download] 下载计划失败: {e}")
            return 1
        if runs is None:
            return d
        projects, srcs = [], [f"{layout.at(d, f'run_list_{plan_stem(a)}.txt')} ({src})"]
    elif ids is not None:
        runs, projects = list(ids.runs), list(ids.projects)
        srcs = ([str(a.runs)] if a.runs else []) + (["-r"] if a.run_identifiers else []) + \
            (["-p"] if a.bioprojects else [])
    if not planned(a) and not dec.reused:
        d = data_dir(a)
    if ids is None and not planned(a):
        path = layout.at(d, f"run_list_{a.tag or 'default'}.txt")
        if not path.exists():
            print(f"[06_download] 找不到 run 清单 {path}: 先运行 organise-sra select, 或用 --runs / -r / -p")
            return 1
        if not a.tag:
            print(f"[06_download] 没有给 --runs / -r / -p 和筛选条件: 使用盘点时的默认清单 {path}")
        got = read_ids(path, a.column, a.sheet)
        if got.invalid:
            raise UsageError(f"{path} 有非法 Run / 项目号: " + " ".join(got.invalid[:10]))
        runs, projects, srcs = got.runs, got.projects, [str(path)]
    proj_rows = []
    if dec.reused and dec.plan.get("runinfo_expanded"):
        proj_rows = read_tsv(layout.at(d, dec.plan["runinfo_expanded"]), required=False)[1]
    if projects:
        try:
            cb, close = progress.query_progress("查询 RunInfo", len(projects))
            try:
                proj_rows, by_proj = bioproject_runs(eutils or Eutils(*identity(a)), projects, a.max_runs, cb)
            finally:
                close()
        except (EutilsError, OSError) as e:
            print(f"[06_download] 查询项目 {' '.join(projects)} 失败: {e}")
            return 1
        empty = [x for x in projects if not by_proj[x]]
        if empty:
            print(f"[06_download] 项目没有查到可下载的 run: {' '.join(empty)}; 未开始下载 (去掉这些项目号后重跑)")
            return 1
        zero_runs = {r["Run"] for r in split_empty(proj_rows)[1]}
        for line in empty_notice([r for r in proj_rows if r["Run"] in zero_runs], "下载候选"):
            print("[06_download] " + line)
        proj_rows = [r for r in proj_rows if r["Run"] not in zero_runs]
        for x in projects:
            runs += [y for y in by_proj[x] if y not in zero_runs]
        print("[06_download] 项目展开: " + "; ".join(f"{x} -> {len(by_proj[x])} run" for x in projects))
    src_desc = " + ".join(srcs) + (f" (含项目 {' '.join(projects)})" if projects else "")
    runs = list(dict.fromkeys(runs))
    if not planned(a):
        export_plan(a, d, runs)
    excl = read_exclude(a.exclude)
    todo = [r for r in runs if r not in excl]
    fq = Path(a.fastq_dir) if a.fastq_dir else d / "fastq"
    if dec.reused:
        kept = plan_mod.done_runs(fq, todo)
        rem = len(todo) - len(kept)
        if dec.kind == "reuse":
            print(f"[06_download] 复用已有下载计划 ({len(runs)} runs, 已完成 {len(kept)}, 剩余 {rem})，"
                  f"如需重查请加 --refresh-plan")
            a.ena_cache, a.ena_sra_cache = plan_mod.ena_of(dec.plan)
            confirm_reused(a, dec.plan, fq, excl)
        else:
            print(f"[06_download] 下载计划 URL 已过 {plan_mod.PLAN_URL_TTL_H}h, 仅重新查询 URL ({len(runs)} runs)")
    if projects:
        layout.out(d, "run_list_expanded.txt").write_text("".join(x + "\n" for x in runs))
        if proj_rows:   # 项目展开拿到的完整 RunInfo (含 BioSample/SampleName/ScientificName/Library*/Platform/bases/size_MB) 一并落盘
            cols = columns(proj_rows, first=("input_bioproject", "Run"))
            legacy_expanded = d / "runinfo_expanded.tsv"
            if not use_plan or not legacy_expanded.exists():
                write_tsv(legacy_expanded, cols, proj_rows)
            if use_plan:
                write_tsv(layout.out(d, plan_mod.expanded_name(inputs)), cols, proj_rows)
        if not (a.check_only or a.dry_run):
            wanted = set(todo)
            mib = sum(int(num(r.get("size_MB"))) for r in proj_rows if r["Run"] in wanted)
            print(f"[06_download] 项目展开的待下载 run 共 {mib / 1024:.1f} GiB (RunInfo size_MB)")
            if mib / 1024 > a.confirm_gb:
                confirm_long_read(a, mib)

    if not a.check_only:
        summary_mod.preflight(a, runs, todo, len(runs) - len(todo), fq)
    merge_key = merge_meta = None
    if a.merge != "none":      # 缺 BioSample / BioProject 时在下载前就报错
        merge_key, merge_meta = merge.collect_meta(
            runs, a.merge, [proj_rows, getattr(a, "plan_meta", []), *merge.read_runinfo_files(d)])
    kf, env = None, None

    a.backend_name, a.tools = "kingfisher", {}
    if a.partial:
        a.backend_name, a.tools = "partial", tool_env.discover(a.conda_env or a.kingfisher_bin)
        print(f"[06_download] 部分下载: {a.partial.label}, 模式 {a.partial.mode} (不校验官方 MD5)")
    elif not a.check_only:
        kf = kingfisher_path(a)
        a.tools = tool_env.discover(a.conda_env or a.kingfisher_bin)
        try:
            a.backend_name, how = choose_mod.choose(a, a.tools, kf)
        except UsageError as e:
            print(f"[06_download] {e}")
            return 1
        print(f"[06_download] 下载后端: {a.backend_name} ({how}); 数据源: {a.source}")
        a.fallbacks = choose_mod.fallbacks(a, a.tools, kf, a.backend_name)
        if a.fallbacks:
            print(f"[06_download] 失败回退顺序: {a.backend_name} -> {' -> '.join(a.fallbacks)}")
        if a.max_rate_bytes and a.backend_name in ("kingfisher", "sra-tools", "iseq"):
            print(f"[06_download] 后端 {a.backend_name} 忽略 --max-rate (只对 aria2 / axel / curl / wget 生效)", file=sys.stderr)
        if a.min_speed_bytes and a.backend_name in ("kingfisher", "sra-tools", "iseq"):
            print(f"[06_download] 后端 {a.backend_name} 忽略 --min-speed (只对 native 的 aria2 / curl / urllib 生效)", file=sys.stderr)
        if a.methods and a.backend_name != "kingfisher":
            print(f"[06_download] 后端 {a.backend_name} 忽略 -m {' '.join(a.methods)} (-m 只对 kingfisher 生效)", file=sys.stderr)
    if not a.check_only and a.backend_name == "kingfisher":
        if not kf:
            print("[06_download] 找不到 kingfisher. 安装: bash scripts/install_kingfisher.sh, 或 mamba create -n "
                  "kingfisher -c conda-forge -c bioconda kingfisher; 已装在别处用 --conda-env / --kingfisher-bin, 或 organise-sra config set conda_env <环境名或路径> / "
                  "organise-sra config set tools.kingfisher /path/to/kingfisher")
            return 1
        info = check(kf, probe=not a.no_check and not a.methods and not a.dry_run)
        env = info["_env"]
        a.ascp_key = a.ascp_key or config.tool_path("ascp_key") or info["ascp_key"]
        if not a.methods:
            a.methods = (auto_methods(info) if not a.no_check else []) or DEFAULT_METHODS
        print("[06_download] " + "\n   ".join(report(info)[:3]) + f"\n   使用方法: {' '.join(a.methods)}")
        if not info["methods_ok"]:
            print("[06_download] 警告: 没有检查到可用下载方法所需的程序 (fasterq-dump/curl/aria2c)")
    a.methods = a.methods or DEFAULT_METHODS
    for sub in ("", ".done", "logs"):
        (fq / sub).mkdir(parents=True, exist_ok=True)
    hist = layout.out(d, "download_history.tsv")
    if not hist.exists():
        hist.write_text("time\tRun\tevent\tmethod\tseconds\tnote\n")

    def history(run, event, method, sec, note):
        note = " ".join(debug.sanitize(note).split())
        with LOCK, open(hist, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now():%F %T}\t{run}\t{event}\t{method}\t{sec}\t{note}\n")

    a.download_history = history
    ran_batch = False
    if a.backend_name in ENGINES and a.source in ("auto", "ena-fastq", "ena-sra") and not a.check_only:
        need = [r for r in todo if (a.force or not (fq / ".done" / f"{r}.json").exists()) and r not in a.ena_cache]
        ran_batch = bool(need)
        try:
            nchunk = -(-len(need) // ENA_CHUNK)
            cb, close = progress.query_progress("ENA 批量查询", nchunk)
            try:
                a.ena_cache.update(ena_batch(need, sra=a.ena_sra_cache, progress=cb) if need else {})
            finally:
                close()
            print(f"[06_download] ENA 批量查询 {len(need)} 个 run (每批 {ENA_CHUNK})")
        except OSError as e:
            print(f"[06_download] ENA 批量查询失败 ({e}); 改为每个 run 单独查询", file=sys.stderr)
    sizes = plan_mod.sizes_of(dec.plan) if dec.reused else {}
    sizes.update({r["Run"]: num(r.get("size_MB")) * 1024 ** 2 for r in proj_rows if r.get("size_MB")})
    if a.table_mode and any(not sizes.get(r) for r in todo):
        pending = {run for run in todo if not sizes.get(run)}
        for row in read_tsv(d / "table.tsv", required=False)[1]:
            if row.get("Run") in pending and row.get("size_MB"):
                sizes[row["Run"]] = num(row["size_MB"]) * 1024 ** 2
    for r in todo:
        if not sizes.get(r) and a.ena_cache.get(r):
            sizes[r] = sum(int(x[2] or 0) for x in a.ena_cache[r])
    saved = save_plan(a, d, fq, inputs, dec, runs, projects, src_desc, sizes, proj_rows, excl, ran_batch) if use_plan else None
    if not (a.dry_run or a.check_only):
        summary_mod.run_preview(todo, sizes, saved or src_desc)
    a.reporter = Reporter(todo, a.jobs, fq, sizes, backend=a.backend_name, source=a.source,
                          live=not getattr(a, "no_live", False))
    if a.max_consecutive_failures < 0:
        raise UsageError("--max-consecutive-failures 不能为负数 (0 = 不熔断)")
    pool_state = {}

    def flush_status(snap):
        """第二次 Ctrl-C 强退前: 落盘 download_status.tsv 并还原终端."""
        status.write_status(d, snap, runs, excl)
        a.reporter.__exit__(None, None, None)

    with a.reporter:
        rows, interrupted = run_pool(todo, lambda r: download_one(r, a, kf, env, fq, history), a.jobs, a.reporter,
                                     max_fail=a.max_consecutive_failures, state=pool_state, flush=flush_status)
    return status.finalize(a, d, fq, rows, runs, excl, src_desc, merge_key, merge_meta, interrupted,
                           pool_state.get("breaker"))


def download_one(run, a, kf, env, fq, history):
    """下载一个 run; auto 模式下原生下载失败后, 依次回退到 a.fallbacks 里的 kingfisher / iseq / sra-tools."""
    row = _download_one(run, a, kf, env, fq, history)
    if row["status"] != "failed" or a.dry_run or a.check_only or a.partial or procs.STOP.is_set():
        return row
    notes = [f"{a.backend_name}: {row['note']}"]
    sf = [row["source_failures"]] if row.get("source_failures") else []     # 各后端的逐源失败原因
    previous = a.backend_name
    for fb in getattr(a, "fallbacks", []):
        b = copy.copy(a)                               # a 在线程池里共享, 每次回退用副本
        logs = fq / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        with (logs / f"{run}.log").open("a", encoding="utf-8") as log:
            record_fallback(a, run, previous, row["note"], fb, log, backend=True, history=history)
        b.backend_name = fb
        row = _download_one(run, b, kf, child_env(kf) if fb == "kingfisher" and kf else env, fq, history)
        if row["status"] == "done":
            row["note"] = "; ".join([*notes, f"回退 {fb} 成功", row["note"]]).strip("; ")
            return row
        if row["status"] != "failed" or procs.STOP.is_set():
            return row
        previous = fb
        notes.append(f"{fb}: {row['note']}")
        if row.get("source_failures"):
            sf.append(row["source_failures"])
    if len(notes) > 1:
        row["note"] = " | ".join(notes)[:600]
        if sf:
            row["source_failures"] = " | ".join(sf)[:1500]
    return row


def _download_one(run, a, kf, env, fq, history):
    done = fq / ".done" / f"{run}.json"
    log = fq / "logs" / f"{run}.log"
    row = {"Run": run, "status": "", "method": "", "seconds": "", "size_Gb": "", "files": "", "note": "",
           "partial_mode": "", "partial_target": "", "source_failures": ""}
    spec = a.partial
    if done.exists() and not a.force:
        files = run_files(fq, run, a.formats)
        info = read_done(done)
        act, why = partial.decide(info, spec)
        if act == "redo" and not a.check_only:                  # partial <-> 完整 切换: 不得沿用旧文件
            for p in files:
                p.unlink()
            done.unlink()
            history(run, "partial_redo", "", 0, why)
            files = []
        elif files:
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note=why or "已有完成标记" + (f" (部分下载 {info.get('partial_mode')})" if info.get("partial") else ""))
            if info.get("partial"):
                row.update(partial_mode=info.get("partial_mode", ""), partial_target=target_text(info))
            return row
    files = run_files(fq, run, a.formats)
    if spec and not a.check_only:
        if files and not a.force and not done.exists():
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note="已有文件 (无完成标记), 不覆盖; 要部分下载覆盖请加 --force")
            return row
        return partial.download_partial(run, a, fq, history, row, done, write_done, run_files, gb)
    force = a.force
    if a.backend_name != "kingfisher":
        return download_backend(run, a, fq, history, row, files, done)
    if files and not a.force:
        ok, why = check_files(files) if not a.no_verify else (True, "")
        if ok:
            write_done(done, run, "existing", files, 0)
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note="已有文件, 完整性检查通过")
            return row
        if a.check_only:
            row.update(status="incomplete", files=";".join(p.name for p in files), note=why)
            return row
        force = True
        history(run, "remove_incomplete", "", 0, f"{why}; kingfisher --force 删除重下: "
                + ";".join(p.name for p in files))
    if a.check_only:
        row.update(status="missing")
        return row
    free = shutil.disk_usage(fq).free / 1e9
    if free < a.min_free_gb:
        row.update(status="skipped", note=f"磁盘剩余 {free:.0f} GB < --min-free-gb {a.min_free_gb}")
        return row
    kfb = REGISTRY["kingfisher"]
    extra = tuple(a.backend_args_list)
    if a.dry_run:
        row.update(status="dry_run", note=kfb.dry_run_cmd(run, FetchContext(a=a, fq=fq, log=None, tools=a.tools, kf=kf,
                                                                           force=force, extra=extra)))
        return row
    sec, why = 0, ""
    reporter_start(a, run, ",".join(a.methods[:3]) if a.methods else "auto", "kingfisher")
    for attempt in range(1, a.retries + 2):
        t0 = time.time()
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"\n# {datetime.datetime.now():%F %T} attempt {attempt}: backend kingfisher\n")
            fh.flush()
            out = kfb.fetch(run, FetchContext(a=a, fq=fq, log=fh, tools=a.tools, kf=kf, env=env, extra=extra,
                                              force=force if attempt == 1 else True))   # 重试时清掉残留文件
        elapsed = time.time() - t0
        sec = round(elapsed)
        debug.trace(f"download run={run} backend=kingfisher attempt={attempt}/{a.retries + 1} "
                    f"elapsed={elapsed:.3f}s ok={out.ok} reason={out.why}")
        method = out.method
        files = run_files(fq, run, a.formats)
        ok, why = check_files(files) if out.ok else (False, out.why)
        if ok:
            write_done(done, run, method, files, sec)
            row.update(status="done", method=method, seconds=sec, size_Gb=gb(files), verify="gzip ok",
                       files=";".join(p.name for p in files), note=f"第 {attempt} 次成功" if attempt > 1 else "")
            history(run, "done", method, sec, row["files"])
            return row
        history(run, "failed", method, sec, why)
        if procs.STOP.is_set():
            break
    row.update(status="failed", seconds=sec, note=why[:300] + f" (见 logs/{run}.log)")
    return row


def download_backend(run, a, fq, history, row, files, done):
    """aria2 / axel / curl / wget (+ 数据源回退链) / sra-tools: 残留续传 (HTTPS 源在 backends.prepare_file 里按 md5 决定保留还是删除)."""
    tools = a.tools
    if files and not a.force and not a.no_verify and not a.check_only:
        ok, why = check_files(files)
        if ok:
            write_done(done, run, "existing", files, 0)
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files),
                       note="已有文件, 完整性检查通过")
            return row
    elif files and not a.force and a.no_verify:
        write_done(done, run, "existing", files, 0)
        row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files), note="已有文件 (--no-verify)")
        return row
    if a.check_only:
        if files:
            row.update(status="incomplete", files=";".join(p.name for p in files), note=check_files(files)[1])
        else:
            row.update(status="missing")
        return row
    if a.force:                                     # --force: 清掉本 run 的文件与残留再下
        for p in [*files, *(q for s in SIDECARS for q in fq.glob(f"{run}*{s}"))]:
            p.unlink()
    free = shutil.disk_usage(fq).free / 1e9
    if free < a.min_free_gb:
        row.update(status="skipped", note=f"磁盘剩余 {free:.0f} GB < --min-free-gb {a.min_free_gb}")
        return row
    log = fq / "logs" / f"{run}.log"
    name, out, sec = a.backend_name, None, 0
    extra = a.backend_args_list
    whys = []                                       # 各次尝试的失败原因 (去重), 终端失败行与 note 都用
    src_fail = []                                   # 各源的失败原因 [(源, 原因)] (跨重试去重)
    reporter_start(a, run, a.source, name)
    for attempt in range(1, a.retries + 2):
        t0 = time.time()
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"\n# {datetime.datetime.now():%F %T} attempt {attempt}: backend {name}\n")
            fh.flush()
            out = REGISTRY["iseq" if name == "iseq" else "native"].fetch(
                run, FetchContext(a=a, fq=fq, log=fh, tools=tools, gz_check=gz_ok, dry=a.dry_run, extra=extra))
        elapsed = time.time() - t0
        sec = round(elapsed)
        debug.trace(f"download run={run} backend={name} attempt={attempt}/{a.retries + 1} "
                    f"elapsed={elapsed:.3f}s ok={out.ok} reason={out.why}")
        if a.dry_run:
            row.update(status="dry_run", note=out.why)
            return row
        if out.missing:
            row.update(status="failed", note=f"{name}: {out.why}"[:300])
            return row
        files = run_files(fq, run, a.formats)
        ok, why = (True, "") if out.ok else (False, out.why)
        if ok and not out.verified:
            ok, why = check_files(files)
        elif ok and not files:
            ok, why = False, "无输出文件"
        if ok:
            write_done(done, run, out.method, files, sec)
            note = (f"第 {attempt} 次成功" if attempt > 1 else "") + (f"; 回退: {'; '.join(w for _, w in out.hops)}" if out.hops else "")
            row.update(status="done", method=out.method, seconds=sec, size_Gb=gb(files),
                       files=";".join(p.name for p in files), note=note.strip("; "),
                       verify=("md5 ok" if out.verified else "未校验" if a.no_md5 or a.no_verify else "gzip ok"))
            history(run, "done", out.method, sec, row["files"])
            return row
        history(run, "failed", out.method, sec, why)
        if why not in whys:
            whys.append(why)
        for item in getattr(out, "attempts", []):
            if item not in src_fail:
                src_fail.append(item)
        if procs.STOP.is_set():
            break
    row.update(status="failed", seconds=sec, note=f"{'; '.join(whys) or why} (见 logs/{run}.log)"[:300],
               source_failures=" | ".join(f"{s}: {w}" for s, w in src_fail)[:1500])
    return row
