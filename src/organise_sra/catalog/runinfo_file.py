"""fetch: 只取 RunInfo 写到指定文件, 不建项目目录, 不写 run.log.

  organise-sra fetch --taxon Polynoidae --out polynoidae.runinfo.tsv
  organise-sra fetch --runs list.txt --out x.csv --format csv
"""
import argparse
import contextlib
import csv
import json
import shutil
import sys
import tempfile
from pathlib import Path

from ..core.args import parse_strict
from ..core.io.tsv import read_tsv
from ..core.paths import add_name, add_ncbi, name_of
from . import runinfo, runinfo_meta
from .source import add_file_argument, add_list_arguments, add_taxon_arguments

USAGE = "organise-sra fetch (--taxon 类群 | --runinfo-file 文件 | --runs 清单 | -r 号 | -p 项目) [--out 结果文件] [选项]"


def add_arguments(p):
    add_name(p)
    add_ncbi(p)
    add_taxon_arguments(p)
    add_file_argument(p)
    add_list_arguments(p)
    p.add_argument("--max-experiments", type=int, default=200000, help="experiment 数超过此值时停止 [200000]")
    p.add_argument("--out", metavar="FILE", help="结果文件; - 为标准输出 [./<name>_runinfo.tsv]")
    p.add_argument("--format", choices=["tsv", "csv"], default="tsv", help="结果格式 [tsv]")
    p.add_argument("--state-dir", metavar="DIR", help="增量缓存目录; 不给则用临时目录 (用完即删)")


def _write_csv(src, h):
    cols, rows = read_tsv(src)
    w = csv.writer(h)
    w.writerow(cols)
    w.writerows([[r.get(c, "") for c in cols] for r in rows])


def main(argv, eutils=None):
    return run(parse_strict(argv, add_arguments, "fetch"), eutils=eutils)


def run(a, eutils=None):
    tmp = None if a.state_dir else tempfile.mkdtemp(prefix="osra_fetch_")
    st = Path(a.state_dir or tmp)
    to_stdout = a.out == "-"
    out = None if to_stdout else Path(a.out or f"{name_of(a)}_runinfo.tsv")
    skipped_side = manifest_side = None
    side_base = out if out is not None else (Path(f"{name_of(a)}_runinfo") if tmp else None)
    if side_base is not None:
        skipped_side = side_base.with_name(side_base.name + ".records_skipped.txt")
        manifest_side = side_base.with_name(side_base.name + ".manifest.json")
    ns = argparse.Namespace(**{**vars(a), "outdir": str(st), "report_dir": None, "full": False, "full_days": 30})   # fetch 自己没有这些选项, 给步骤的默认值
    try:
        # stdout 模式: 步骤的进度摘要改走 stderr, 标准输出只留数据
        with contextlib.redirect_stdout(sys.stderr) if to_stdout else contextlib.nullcontext():
            rc = runinfo.run(ns, eutils=eutils, skipped_path=skipped_side if tmp else None)
        src = st / "runinfo.tsv"
        if not src.exists():
            return rc or 1
        # Both temporary and persistent state directories write provenance under st; mirror it beside the delivered output file.
        manifest_src = st / "state" / "manifest.json"
        skipped_src = skipped_side if tmp else st / "lists" / "records_skipped.txt"
        partial = False
        if manifest_src.exists():
            try:
                partial = bool(json.loads(manifest_src.read_text(encoding="utf-8")).get("partial"))
            except (OSError, ValueError):
                partial = False
        if skipped_src is not None and skipped_src.exists():
            partial = True
        if manifest_side is not None:
            if partial and manifest_src.exists():
                manifest_side.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(manifest_src, manifest_side)
            else:
                manifest_side.unlink(missing_ok=True)
        if skipped_side is not None and not tmp:
            if partial and skipped_src is not None and skipped_src.exists():
                skipped_side.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(skipped_src, skipped_side)
            else:
                skipped_side.unlink(missing_ok=True)
        if to_stdout:
            if a.format == "tsv":
                sys.stdout.write(src.read_text(encoding="utf-8"))
            else:
                _write_csv(src, sys.stdout)
            if skipped_side is not None and skipped_side.exists():
                note = f"[fetch] skipped records: {skipped_side}"
                if manifest_side is not None and manifest_side.exists():
                    note += f"; manifest: {manifest_side}"
                print(note, file=sys.stderr)
            return rc
        out.parent.mkdir(parents=True, exist_ok=True)
        if a.format == "tsv":
            shutil.copyfile(src, out)
        else:
            with open(out, "w", encoding="utf-8", newline="") as h:
                _write_csv(src, h)
        # Writing fetch output over a project's runinfo.tsv must synchronize the
        # project state too, otherwise stats/readers would keep using the older
        # inventory manifest instead of the fresh fetch provenance.
        if out.name == "runinfo.tsv" and ((out.parent / "state").is_dir() or (out.parent / "lists").is_dir()):
            project_manifest = out.parent / "state" / "manifest.json"
            had_inventory = project_manifest.exists() or (out.parent / "annotate.tsv").exists()
            if had_inventory:
                runinfo_meta.mark_saved_runs_changed(out.parent, out)
            if manifest_src.exists():
                project_manifest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(manifest_src, project_manifest)
            else:
                project_manifest.unlink(missing_ok=True)
            # Keep the incremental UID checkpoint in step with the replaced manifest:
            # copy the fetch's matching snapshot, or drop the old one when the fetch
            # produced none (so previous() cannot pair it with the new inventory).
            src_uids = st / "state" / "sra_uids.txt"
            project_uids = out.parent / "state" / "sra_uids.txt"
            if src_uids.exists() and src_uids.resolve() != project_uids.resolve():
                project_uids.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_uids, project_uids)
            else:
                project_uids.unlink(missing_ok=True)
            project_skipped = out.parent / "lists" / "records_skipped.txt"
            if partial and skipped_src is not None and skipped_src.exists():
                project_skipped.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(skipped_src, project_skipped)
            else:
                project_skipped.unlink(missing_ok=True)
        if skipped_side is not None and skipped_side.exists():
            note = f"[fetch] skipped records: {skipped_side}"
            if manifest_side is not None and manifest_side.exists():
                note += f"; manifest: {manifest_side}"
            print(note)
        print(f"[fetch] -> {out}")
        return rc
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
