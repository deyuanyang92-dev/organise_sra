"""06 download: 用 kingfisher 批量下载 fastq, 可断点续跑 (本步骤只调度 kingfisher, 不自己下载).

用法:
  organise-sra download Polynoidae                         # 下载 ./Polynoidae_sra/run_list_default.txt
  organise-sra download Polynoidae --tag rna               # 下载 run_list_rna.txt
  organise-sra download 我的项目 --runs sra_list.txt        # SRR/ERR/DRR 列表文件 (一行一个)
  organise-sra download 我的项目 -r SRR12118866 ERR1739691
  organise-sra download 我的项目 -p PRJNA621514            # BioProject/SRP -> 先查出全部 run, 再逐个下载
  organise-sra download 我的项目 --runs list.txt --check-only   # 只检查本地已下载情况, 不下载
  organise-sra download 我的项目 --runs list.txt --dry-run      # 只打印 kingfisher 命令

断点续跑: 每个 run 下载成功后写 <fastq-dir>/.done/<run>.json; 重跑时有标记的 run 直接跳过.
已有文件但无标记 (旧脚本下的、中途被杀的): 先做完整性检查 (gzip -t, 双端须 _1 _2 成对),
通过则补标记跳过, 不通过则用 kingfisher --force 重下 (删除前写入日志).
输出 (--outdir, 默认 ./<taxon>_sra): fastq/ (--fastq-dir), fastq/logs/<run>.log,
  download_status.tsv, runs_failed.txt (可直接作 --runs 重跑), download_history.tsv (每次尝试追加一行)
"""
import argparse
import datetime
import gzip
import json
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..fetch.kingfisher import auto_methods, check, find_kingfisher, report
from ..io.tsv import write_tsv
from ..paths import add_common, data_dir, identity, summary
from ..steps.runinfo import ACC, read_runs

# 不给 -m 时自动: 检查各方法所需程序 (tools.py), 按 ena-ascp > aws-http > prefetch > ena-ftp 取可用的;
# ena-ascp 只在 ascp + 可用密钥 + EBI 33001 可达时加入. 2026-10-28 本机实测 (SRR12118866, 经 http 代理):
# aws-http 18 s, prefetch 27 s, ena-ftp 102 s, ena-ascp 直连被阻断. 详见 docs/kingfisher.md
DEFAULT_METHODS = ["aws-http", "prefetch", "ena-ftp"]      # 检查失败时的回退
OLD_METHODS = ["aws-http", "aws-cp", "gcp-cp", "ena-ascp", "ena-ftp", "prefetch"]   # 旧脚本默认
METHODS = ["aws-http", "prefetch", "aws-cp", "gcp-cp", "ena-ascp", "ena-ftp", "ngdc-ascp", "ngdc-http"]
FORMATS = ["sra", "fastq", "fastq.gz", "fasta", "fasta.gz"]
STATUS_COLS = ["Run", "status", "method", "seconds", "size_Gb", "files", "note"]


def run_files(d, run, formats):
    """d 中属于该 run 的输出文件 (SRR1 不会匹配 SRR10...)."""
    sfx = tuple("." + f for f in formats)
    return sorted(p for p in d.glob(f"{run}[._]*") if p.is_file() and p.name.endswith(sfx)
                  and re.match(rf"^{run}(_[12]|_f1|_r2)?\.", p.name))


def gz_ok(p):
    """gzip 完整性: 优先 pigz/gzip -t, 否则 Python 流式解压."""
    for tool in ("pigz", "gzip"):
        if shutil.which(tool):
            return subprocess.run([tool, "-t", str(p)], capture_output=True).returncode == 0
    try:
        with gzip.open(p, "rb") as f:
            while f.read(1 << 24):
                pass
        return True
    except (OSError, EOFError):
        return False


def check_files(files):
    """-> (完整?, 原因). 规则: 非空; .gz 能完整解压; 有 _1 必须有 _2 (反之亦然)."""
    if not files:
        return False, "无文件"
    names = {p.name for p in files}
    for p in files:
        m = re.search(r"_([12])\.(fast[aq](\.gz)?)$", p.name)
        if m and p.name.replace(f"_{m.group(1)}.", f"_{3 - int(m.group(1))}.") not in names:
            return False, f"{p.name} 缺配对文件"
        if p.stat().st_size == 0:
            return False, f"{p.name} 为空"
        if p.name.endswith(".gz") and not gz_ok(p):
            return False, f"{p.name} gzip 不完整"
    return True, ""


def read_exclude(path):
    """旧脚本 --compared-files: 每行第一列为已下载的 run."""
    if not path or not Path(path).exists():
        return set()
    return {ln.split()[0] for ln in Path(path).read_text(encoding="utf-8-sig").splitlines() if ln.strip()}


PROJ = re.compile(r"^(PRJ[NED][A-Z]\d+|[SED]RP\d+)$")   # BioProject / SRA Study


ENA_URL = ("https://www.ebi.ac.uk/ena/portal/api/filereport?result=read_run&fields=run_accession"
           "&format=tsv&limit=0&accession=")


def ena_runs(acc, opener=None):
    """ENA portal: 项目/研究号 -> run 号. NCBI 查不到时的兜底 (如 ENA 上层项目 PRJEB53560, NCBI 里其 run 挂在
    子项目 PRJEB53559 下, esearch 命中 0 条). 网络错误抛 OSError."""
    import urllib.request
    last = None
    for i in range(3):
        try:
            with (opener or urllib.request.urlopen)(ENA_URL + acc, timeout=60) as r:
                lines = r.read().decode("utf-8", "replace").splitlines()
            return [x.strip() for x in lines[1:] if ACC.match(x.strip())]
        except OSError as e:
            last = e
            time.sleep(1 + i)
    raise OSError(f"ENA 查询 {acc} 失败: {last}")


def bioproject_runs(eu, accs):
    """-> {项目号: [run, ...]}. 先查 NCBI SRA (只收 BioProject 或 SRAStudy 列恰为该号的 run); 没有时用 ENA 兜底."""
    from ..steps.runinfo import fetch
    out = {}
    for acc in accs:
        _, rows = fetch(eu, acc)
        out[acc] = list(dict.fromkeys(r["Run"] for r in rows
                                      if r.get("Run") and acc in (r.get("BioProject"), r.get("SRAStudy"))))
        if not out[acc]:
            out[acc] = list(dict.fromkeys(ena_runs(acc)))
            if out[acc]:
                print(f"[06_download] {acc}: NCBI SRA 无结果, 改用 ENA 查到 {len(out[acc])} 个 run")
    return out


def build_cmd(kf, run, a, fq, force):
    cmd = [kf, "get", "-r", run, "-m", *a.methods, "-f", *a.formats, "--output-directory", str(fq),
           "--download-threads", str(min(a.download_threads, 16)), "-t", str(a.extraction_threads),
           "--hide-download-progress"]
    if not a.no_md5:
        cmd.append("--check-md5sums")
    if force:
        cmd.append("--force")
    if "ena-ascp" in a.methods and a.ascp_key and "--ascp-ssh-key" not in a.kingfisher_args:
        cmd += ["--ascp-ssh-key", a.ascp_key]
    return cmd + a.kingfisher_args.split()


def gb(files):
    return round(sum(p.stat().st_size for p in files) / 1e9, 3)


def download_one(run, a, kf, env, fq, history):
    done = fq / ".done" / f"{run}.json"
    log = fq / "logs" / f"{run}.log"
    row = {"Run": run, "status": "", "method": "", "seconds": "", "size_Gb": "", "files": "", "note": ""}
    if done.exists() and not a.force:
        files = run_files(fq, run, a.formats)
        if files:
            row.update(status="done", files=";".join(p.name for p in files), size_Gb=gb(files), note="已有完成标记")
            return row
    files = run_files(fq, run, a.formats)
    force = a.force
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
    cmd = build_cmd(kf, run, a, fq, force)
    if a.dry_run:
        row.update(status="dry_run", note=" ".join(cmd))
        return row
    text, sec, why = "", 0, ""
    for attempt in range(1, a.retries + 2):
        t0 = time.time()
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"\n# {datetime.datetime.now():%F %T} attempt {attempt}: {' '.join(cmd)}\n")
            fh.flush()
            rc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, env=env).returncode
        sec = round(time.time() - t0)
        text = log.read_text(encoding="utf-8", errors="replace")
        used = re.findall(r"Method (\S+) worked", text)
        method = used[-1] if used else ""
        files = run_files(fq, run, a.formats)
        ok, why = check_files(files) if rc == 0 else (False, f"kingfisher 退出码 {rc}")
        if ok:
            write_done(done, run, method, files, sec)
            row.update(status="done", method=method, seconds=sec, size_Gb=gb(files),
                       files=";".join(p.name for p in files), note=f"第 {attempt} 次成功" if attempt > 1 else "")
            history(run, "done", method, sec, row["files"])
            return row
        history(run, "failed", method, sec, why)
        cmd = build_cmd(kf, run, a, fq, True)          # 重试时清掉残留文件
    errs = [x for x in text.splitlines() if re.search(r"ERROR|Exception|failed", x)]
    row.update(status="failed", seconds=sec, note=(errs[-1] if errs else why)[:300] + f" (见 logs/{run}.log)")
    return row


def write_done(path, run, method, files, sec):
    path.write_text(json.dumps({"run": run, "method": method, "seconds": sec, "date": datetime.date.today().isoformat(),
                                "files": {p.name: p.stat().st_size for p in files}}, ensure_ascii=False))


def main(argv):
    p = argparse.ArgumentParser(prog="organise-sra download", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common(p)
    src = p.add_argument_group("输入 (任选其一; 都不给则用 <outdir>/run_list_<tag>.txt)")
    src.add_argument("--tag", default="default", help="select 步骤的 --tag [default]")
    src.add_argument("--runs", help="run 列表文件, 一行一个 (同旧脚本 --SRA_lists / --run-identifiers-list)")
    src.add_argument("--column", help="--runs 为表格 (TSV/CSV/xlsx) 时 run 号所在列 (列名或 1 起列号)")
    src.add_argument("--sheet", help="--runs 为 xlsx 时的工作表名 [第一个]")
    src.add_argument("-r", "--run-identifiers", nargs="+", help="直接给 run 号")
    src.add_argument("-p", "--bioprojects", nargs="+", help="BioProject / SRP 号, 先查出全部 run")
    src.add_argument("--exclude", help="已下载 run 列表 (每行第一列), 跳过 (同旧脚本 --compared-files)")
    kfo = p.add_argument_group("kingfisher 选项")
    kfo.add_argument("-m", "--methods", nargs="+", choices=METHODS,
                     help="依次尝试的下载方法 [自动: 检查软件后按 ena-ascp aws-http prefetch ena-ftp 取可用的]; "
                          f"旧脚本默认: {' '.join(OLD_METHODS)}")
    kfo.add_argument("-f", "--formats", nargs="+", default=["fastq.gz"], choices=FORMATS,
                     help="可接受的输出格式, 给多个时尽量少转换 [fastq.gz]")
    kfo.add_argument("-j", "--jobs", type=int, default=4, help="同时下载的 run 数 [4]")
    kfo.add_argument("--download-threads", type=int, default=8, help="每个 run 的下载连接数, 上限 16 [8]")
    kfo.add_argument("-t", "--extraction-threads", type=int, default=8, help="fasterq-dump/pigz 线程 [8]")
    kfo.add_argument("--no-md5", action="store_true", help="不校验 md5 (默认校验; 同旧脚本 --disable-md5)")
    kfo.add_argument("--conda-env", "--conda_env", help="kingfisher 所在 conda 环境名或目录 (自动激活) [自动找 kingfisher]")
    kfo.add_argument("--kingfisher", help="kingfisher 可执行文件或其环境目录 [自动: $KINGFISHER, PATH, <conda>/envs/kingfisher]")
    kfo.add_argument("--ascp-key", help="ascp 私钥 [自动: ~/.aspera/sdk/aspera_bypass_rsa.pem]")
    kfo.add_argument("--no-check", action="store_true", help="不检查软件/网络, 直接用 -m 或默认方法")
    kfo.add_argument("--kingfisher-args", default="", help="原样追加给 kingfisher get 的参数, 如 '--allow-paid'")
    run = p.add_argument_group("运行")
    run.add_argument("--fastq-dir", help="下载目录 [<outdir>/fastq]")
    run.add_argument("--retries", type=int, default=1, help="失败后重试次数 [1]")
    run.add_argument("--min-free-gb", type=float, default=50, help="磁盘剩余低于此值不再开始新下载 [50]")
    run.add_argument("--force", action="store_true", help="忽略完成标记与已有文件, 全部重下")
    run.add_argument("--no-verify", action="store_true", help="已有文件不做 gzip 完整性检查, 直接视为完成 (旧脚本行为)")
    run.add_argument("--check-only", action="store_true", help="只检查已下载情况, 不下载 (同旧脚本 --only-check)")
    run.add_argument("--dry-run", action="store_true", help="只打印 kingfisher 命令")
    a, _ = p.parse_known_args(argv)
    d = data_dir(a)

    # 输入: --runs 文件 / -r / -p 可组合; 清单和 -r 里混有的项目号 (PRJ*/SRP/ERP/DRP) 自动展开为 run
    runs, projects, bad, srcs = [], [], [], []
    if a.runs or a.run_identifiers or a.bioprojects:
        if a.runs:
            path = Path(a.runs)
            if not path.exists():
                print(f"[06_download] 找不到 run 清单 {path} (相对当前目录 {Path.cwd()})")
                return 1
            r_, b_ = read_runs(path, a.column, a.sheet)
            runs += r_
            bad += b_
            srcs.append(str(path))
        if a.run_identifiers:
            toks = [x.upper() for x in a.run_identifiers]
            runs += [x for x in toks if ACC.match(x)]
            bad += [x for x in toks if not ACC.match(x)]
            srcs.append("-r")
        if a.bioprojects:
            bad += [x.upper() for x in a.bioprojects]
            srcs.append("-p")
    else:
        path = d / f"run_list_{a.tag}.txt"
        if not path.exists():
            print(f"[06_download] 找不到 run 清单 {path}: 先运行 organise-sra select, 或用 --runs / -r / -p")
            return 1
        runs, bad = read_runs(path, a.column, a.sheet)
        srcs.append(str(path))
    projects = list(dict.fromkeys(x for x in bad if PROJ.match(x)))
    bad = [x for x in dict.fromkeys(bad) if not PROJ.match(x)]
    if projects:
        from ..ncbi.eutils import Eutils, EutilsError
        try:
            by_proj = bioproject_runs(Eutils(*identity(a)), projects)
        except (EutilsError, OSError) as e:
            print(f"[06_download] 查询项目 {' '.join(projects)} 失败: {e}")
            return 1
        empty = [x for x in projects if not by_proj[x]]
        if empty:
            print(f"[06_download] 项目没有查到可下载的 run: {' '.join(empty)}; 未开始下载 (去掉这些项目号后重跑)")
            return 1
        for x in projects:
            runs += by_proj[x]
        print("[06_download] 项目展开: " + "; ".join(f"{x} -> {len(by_proj[x])} run" for x in projects))
    src_desc = " + ".join(srcs) + (f" (含项目 {' '.join(projects)})" if projects else "")
    runs = list(dict.fromkeys(runs))
    if projects:
        (d / "run_list_expanded.txt").write_text("".join(x + "\n" for x in runs))
    excl = read_exclude(a.exclude)
    todo = [r for r in runs if r not in excl]
    if bad:
        print(f"[06_download] 忽略 {len(bad)} 个非 SRR/ERR/DRR 条目: {' '.join(bad[:5])}")

    kf, env = None, None

    if not a.check_only:
        kf = find_kingfisher(a.kingfisher, a.conda_env)
        if not kf:
            print("[06_download] 找不到 kingfisher. 安装: bash scripts/install_kingfisher.sh, 或 mamba create -n "
                  "kingfisher -c conda-forge -c bioconda kingfisher; 已装在别处用 --conda-env / --kingfisher")
            return 1
        info = check(kf, probe=not a.no_check and not a.methods and not a.dry_run)
        env = info["_env"]
        a.ascp_key = a.ascp_key or info["ascp_key"]
        if not a.methods:
            a.methods = (auto_methods(info) if not a.no_check else []) or DEFAULT_METHODS
        print("[06_download] " + "\n   ".join(report(info)[:3]) + f"\n   使用方法: {' '.join(a.methods)}")
        if not info["methods_ok"]:
            print("[06_download] 警告: 没有检查到可用下载方法所需的程序 (fasterq-dump/curl/aria2c)")
    a.methods = a.methods or DEFAULT_METHODS
    fq = Path(a.fastq_dir) if a.fastq_dir else d / "fastq"
    for sub in ("", ".done", "logs"):
        (fq / sub).mkdir(parents=True, exist_ok=True)
    hist = d / "download_history.tsv"
    if not hist.exists():
        hist.write_text("time\tRun\tevent\tmethod\tseconds\tnote\n")

    def history(run, event, method, sec, note):
        with open(hist, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now():%F %T}\t{run}\t{event}\t{method}\t{sec}\t{note}\n")

    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        rows = list(ex.map(lambda r: download_one(r, a, kf, env, fq, history), todo))
    rows += [{"Run": r, "status": "excluded", "note": f"在 {a.exclude} 中"} for r in runs if r in excl]

    write_tsv(d / "download_status.tsv", STATUS_COLS, rows)
    bad_runs = [r["Run"] for r in rows if r["status"] in ("failed", "missing", "incomplete", "skipped")]
    (d / "runs_failed.txt").write_text("".join(x + "\n" for x in bad_runs))
    n = {s: sum(r["status"] == s for r in rows) for s in ("done", "failed", "missing", "incomplete", "skipped",
                                                          "dry_run", "excluded")}
    lines = [f"{src_desc}: {len(runs)} run -> {fq}",
             ", ".join(f"{k} {v}" for k, v in n.items() if v),
             f"状态 -> {d / 'download_status.tsv'}"]
    if a.dry_run:
        lines += [r["note"] for r in rows if r["status"] == "dry_run"][:2]
    if bad_runs:
        lines.append(f"未完成 {len(bad_runs)} 个 -> {d / 'runs_failed.txt'}; 重跑同一命令即可续传")
    summary("06_download", lines)
    return 1 if n["failed"] or n["skipped"] else 0
