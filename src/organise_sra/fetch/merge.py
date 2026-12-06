"""download 后自动合并 fastq.gz: 按 BioSample / BioProject 把多个 run 拼成一个文件 (纯 Python, 等效 cat).

gzip 多成员流可直接拼接, 不解压重压. 分组内 run 按 accession 排序, 结果可复现.
命名: 双端 <group>_1.fastq.gz / <group>_2.fastq.gz; 单端 <group>.fastq.gz; 同组单端、双端并存则分别合并.
只有 _1 或只有 _2 的 run 视为不完整, 整组跳过 (skipped_incomplete); 组内有 run 下载失败也整组跳过.
单 run 的分组: 硬链接 > 软链接 > 复制. 原文件不动; 先写 .tmp 再 os.replace; 清单 <merged-dir>/merge_manifest.tsv.
重跑: 目标文件齐全且 run 列表与输入字节数未变 -> 跳过; --force 重做; skipped_incomplete 的组每次重新检查.
"""
import os
import shutil
from pathlib import Path

from ..core.exceptions import DataError, UsageError
from ..core.io.tsv import read_tsv, write_tsv

MODES = ("none", "sample", "project")
MANIFEST = "merge_manifest.tsv"
COLS = ["group_id", "layout", "runs", "files", "size_bytes", "input_bytes", "has_partial", "status", "note"]
CHUNK = 1 << 24
KEY = {"sample": ("BioSample",), "project": ("BioProject", "input_bioproject")}   # 前者优先, 缺失才回退后者


def group_key(row, mode):
    for k in KEY[mode]:
        v = (row.get(k) or "").strip()
        if v:
            return v
    return ""


def collect_meta(runs, mode, sources):
    """sources: RunInfo 行列表的列表 (优先级从高到低). -> {run: 分组号}, {run: 行(合并后)}; 缺分组号的 run 直接报错."""
    want = set(runs)
    rows = {}
    for src in sources:
        for r in src:
            run = r.get("Run")
            if run in want:
                cur = rows.setdefault(run, {})
                for k, v in r.items():
                    if v not in (None, "") and not cur.get(k):
                        cur[k] = v
    key = {r: group_key(rows.get(r, {}), mode) for r in runs}
    miss = [r for r in runs if not key[r]]
    if miss:
        col = " / ".join(KEY[mode])
        raise DataError(f"--merge {mode} 需要 RunInfo 的 {col} 列, 但这些 run 查不到: {' '.join(miss[:10])}"
                        + (f" 等共 {len(miss)} 个" if len(miss) > 10 else "")
                        + ". 只给 -r SRR... 时没有 RunInfo: 改用 -p 项目号 / --runinfo-file, "
                          "或先运行 organise-sra runinfo / inventory 生成项目的 runinfo.tsv")
    return key, rows


def read_runinfo_files(d):
    """项目目录里已有的 RunInfo 表 (有哪个读哪个)."""
    out = []
    for name in ("runinfo_expanded.tsv", "runinfo.tsv"):
        _, rows = read_tsv(Path(d) / name, required=False)
        if rows:
            out.append(rows)
    return out


def groups_of(runs, key):
    g = {}
    for r in sorted(runs):
        g.setdefault(key[r], []).append(r)
    return dict(sorted(g.items()))


def classify_run(fq, run):
    """-> (kind, files, note): kind 为 paired / single / broken / missing."""
    one, two, single = (Path(fq) / f"{run}{s}.fastq.gz" for s in ("_1", "_2", ""))
    if one.is_file() and two.is_file():
        note = f"{single.name} 为孤儿 read, 未并入" if single.is_file() else ""
        return "paired", [one, two], note
    if one.is_file() or two.is_file():
        return "broken", [p for p in (one, two) if p.is_file()], f"{run} 只有 _1 或 _2"
    if single.is_file():
        return "single", [single], ""
    return "missing", [], f"{run} 无 fastq.gz"


def concat(srcs, dst):
    tmp = dst.with_name(dst.name + ".tmp")
    with open(tmp, "wb") as out:
        for s in srcs:
            with open(s, "rb") as f:
                shutil.copyfileobj(f, out, CHUNK)
    os.replace(tmp, dst)


def link_or_copy(src, dst):
    """-> 'linked' | 'copied'. 先建临时名再 os.replace."""
    tmp = dst.with_name(dst.name + ".tmp")
    for how, fn in (("linked", lambda: os.link(src, tmp)),
                    ("linked", lambda: os.symlink(os.path.abspath(src), tmp)),
                    ("copied", lambda: shutil.copyfile(src, tmp))):
        try:
            if tmp.exists() or tmp.is_symlink():
                tmp.unlink()
            fn()
            os.replace(tmp, dst)
            return how
        except OSError:
            continue
    raise DataError(f"无法生成 {dst} (硬链接、软链接、复制都失败)")


def _targets(gid, layout_kind, mdir):
    names = [f"{gid}_1.fastq.gz", f"{gid}_2.fastq.gz"] if layout_kind == "paired" else [f"{gid}.fastq.gz"]
    return [Path(mdir) / n for n in names]


def _sizes(files):
    return sum(p.stat().st_size for p in files)


def plan(runs, key, fq, failed, partial_runs=(), dry=False):
    """-> 每组一个 dict: {gid, runs, skip(原因或''), kinds: {paired: [(run, files)], single: [...]}, notes, has_partial}."""
    plans = []
    for gid, rs in groups_of(runs, key).items():
        kinds = {"paired": [], "single": []}
        why, notes, unknown = [], [], []
        for r in rs:
            if r in failed:
                why.append(f"{r} 下载未完成")
                continue
            kind, files, note = classify_run(fq, r)
            if dry and kind == "missing":
                unknown.append(r)
                continue
            if kind in ("broken", "missing"):
                why.append(note)
                continue
            if note:
                notes.append(note)
            kinds[kind].append((r, files))
        warn = []
        if kinds["paired"] and kinds["single"]:
            warn.append(f"{gid}: 单端与双端并存, 分别合并 (单端 {len(kinds['single'])} 个 run, "
                        f"双端 {len(kinds['paired'])} 个 run)")
        plans.append({"gid": gid, "runs": rs, "skip": "; ".join(why), "kinds": kinds, "notes": notes, "unknown": unknown,
                      "warn": warn, "has_partial": any(r in partial_runs for r in rs)})
    return plans


def project_notes(plans, rows):
    """--merge project: 同一 BioProject 含多个 BioSample 或物种时的提醒."""
    out = []
    for p in plans:
        samples = {rows.get(r, {}).get("BioSample", "") for r in p["runs"]} - {""}
        species = {rows.get(r, {}).get("ScientificName", "") for r in p["runs"]} - {""}
        if len(samples) > 1 or len(species) > 1:
            out.append(f"{p['gid']}: 含 {len(samples)} 个 BioSample、{len(species)} 个物种, 已按项目合并为一个文件; "
                       "下游若按样本组装请改用 --merge sample")
    return out


def describe(p, mdir):
    """dry-run 用: 一组的 run 与目标路径."""
    if p["skip"]:
        return f"{p['gid']}: 将跳过 (skipped_incomplete: {p['skip']})"
    parts = []
    for kind in ("paired", "single"):
        items = p["kinds"][kind]
        if items:
            tg = " ".join(t.name for t in _targets(p["gid"], kind, mdir))
            parts.append(f"{kind} {len(items)} run [{' '.join(r for r, _ in items)}] -> {Path(mdir) / ''}{tg}")
    if p["unknown"]:
        parts.append(f"{len(p['unknown'])} run [{' '.join(p['unknown'])}] 尚未下载, 布局下载后才定 -> "
                     f"{Path(mdir) / p['gid']}.fastq.gz 或 _1/_2.fastq.gz")
    return f"{p['gid']}: " + "; ".join(parts)


def read_manifest(mdir):
    _, rows = read_tsv(Path(mdir) / MANIFEST, required=False)
    return rows


def merge_all(plans, mdir, force=False):
    """执行合并 -> manifest 行列表 (本次涉及的组); 同时写 <mdir>/merge_manifest.tsv (其他组的旧行保留)."""
    mdir = Path(mdir)
    mdir.mkdir(parents=True, exist_ok=True)
    old = read_manifest(mdir)
    new = []
    for p in plans:
        gid = p["gid"]
        flag = "true" if p["has_partial"] else "false"
        if p["skip"]:
            new.append({"group_id": gid, "layout": "", "runs": ";".join(p["runs"]), "files": "", "size_bytes": "",
                        "input_bytes": "", "has_partial": flag, "status": "skipped_incomplete", "note": p["skip"]})
            continue
        for kind in ("paired", "single"):
            items = p["kinds"][kind]
            if not items:
                continue
            runs = [r for r, _ in items]
            cols = [[fs[i] for _, fs in items] for i in range(2 if kind == "paired" else 1)]
            inb = _sizes([f for c in cols for f in c])
            targets = _targets(gid, kind, mdir)
            prev = next((o for o in old if o["group_id"] == gid and o["layout"] == kind), None)
            row = {"group_id": gid, "layout": kind, "runs": ";".join(runs), "files": ";".join(t.name for t in targets),
                   "size_bytes": "", "input_bytes": inb, "has_partial": flag, "status": "", "note": ""}
            if (prev and not force and prev["status"] in ("merged", "linked", "copied") and prev["runs"] == row["runs"]
                    and prev.get("input_bytes") == str(inb) and all(t.exists() for t in targets)):
                row.update(status=prev["status"], size_bytes=_sizes(targets), note="组成未变, 跳过")
            elif len(items) == 1:
                row["status"] = [link_or_copy(c[0], t) for c, t in zip(cols, targets)][0]
                row["size_bytes"] = _sizes(targets)
            else:
                for c, t in zip(cols, targets):
                    concat(c, t)
                row.update(status="merged", size_bytes=_sizes(targets))
            if p["notes"]:
                row["note"] = "; ".join(filter(None, [row["note"], *p["notes"]]))
            new.append(row)
    touched = {r["group_id"] for r in new}
    rows = [o for o in old if o["group_id"] not in touched] + new
    rows.sort(key=lambda r: (r["group_id"], r["layout"]))
    write_tsv(mdir / MANIFEST, COLS, rows)
    return new


def check_args(a):
    if a.merge != "none" and "fastq.gz" not in (a.formats or []):
        raise UsageError("--merge 只合并 fastq.gz: -f 里要包含 fastq.gz")
    if a.merged_dir and a.merge == "none":
        raise UsageError("--merged-dir 要配合 --merge sample|project")


def summary_line(new):
    n = {}
    for r in new:
        n[r["status"]] = n.get(r["status"], 0) + 1
    return ", ".join(f"{k} {v}" for k, v in n.items()) or "无分组"

