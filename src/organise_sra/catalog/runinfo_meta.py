"""Sidecar manifest helpers and annotation-cache invalidation for saved RunInfo files."""
import json
from pathlib import Path

from ..core import layout
from ..core.io.tsv import read_tsv, write_list


def mark_saved_runs_changed(project_dir, runinfo_path):
    """Queue every run in a saved RunInfo for annotation after replacing project state."""
    try:
        rows = read_tsv(runinfo_path)[1]
    except (OSError, ValueError):
        return
    runs = [r.get("Run") for r in rows if r.get("Run")]
    if not runs:
        return
    path = layout.out(project_dir, "runs_changed.txt")
    try:
        pending = path.read_text(encoding="utf-8").split()
    except OSError:
        pending = []
    write_list(path, list(dict.fromkeys(pending + runs)))


def saved_run_meta(path):
    """读取保存的 RunInfo 或项目 table.tsv 旁边的 manifest / 跳过清单, 让 stats 的文件路径也保留 partial 信息."""
    meta = {"partial": False, "skipped": 0, "problems": [], "skipped_report": None, "manifest": None}
    manifest_path = path.with_name(path.name + ".manifest.json")
    skipped_path = path.with_name(path.name + ".records_skipped.txt")
    if path.name in ("table.tsv", "runinfo.tsv"):
        project_manifest = path.parent / "state" / "manifest.json"
        project_skipped = path.parent / "lists" / "records_skipped.txt"
        if project_manifest.is_file():
            # A project directory's state is authoritative; ignore stale filename
            # sidecars left by a partial fetch saved over runinfo.tsv/table.tsv.
            manifest_path = project_manifest
            skipped_path = project_skipped
    if manifest_path.is_file():
        meta["_manifest_source"] = str(manifest_path)
        meta["manifest"] = str(manifest_path)
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
        meta["partial"] = bool(manifest.get("partial"))
        meta["problems"] = list(manifest.get("problems") or [])
    if skipped_path.is_file():
        meta["_skipped_source"] = str(skipped_path)
        meta["skipped_report"] = str(skipped_path)
        try:
            meta["skipped"] = sum(1 for x in skipped_path.read_text(encoding="utf-8").splitlines() if x.strip())
        except OSError:
            meta["skipped"] = 0
        meta["partial"] = True
    return meta


def sidecar_bytes(meta, key):
    if key in meta:
        return meta[key]
    source = meta.get("_manifest_source" if key == "_manifest_bytes" else "_skipped_source")
    if source:
        try:
            return Path(source).read_bytes()
        except OSError:
            return None
    return None


def sync_sidecars(base_path, meta):
    """在输出文件旁同步或清理 manifest / 跳过清单, 让数据文件导出也保留 provenance."""
    base_path = Path(base_path)
    side_skip = base_path.with_name(base_path.name + ".records_skipped.txt")
    side_manifest = base_path.with_name(base_path.name + ".manifest.json")
    if meta.get("partial"):
        base_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_bytes = sidecar_bytes(meta, "_manifest_bytes")
        skipped_bytes = sidecar_bytes(meta, "_skipped_bytes")
        if manifest_bytes is not None:
            source = meta.get("_manifest_source")
            if not source or Path(source).resolve() != side_manifest.resolve():
                side_manifest.write_bytes(manifest_bytes)
            meta["manifest"] = meta.get("manifest") or str(side_manifest)
        else:
            side_manifest.unlink(missing_ok=True)
            meta["manifest"] = None
        if skipped_bytes is not None:
            source = meta.get("_skipped_source")
            if not source or Path(source).resolve() != side_skip.resolve():
                side_skip.write_bytes(skipped_bytes)
            meta["skipped_report"] = meta.get("skipped_report") or str(side_skip)
        else:
            side_skip.unlink(missing_ok=True)
            meta["skipped_report"] = None
    else:
        side_skip.unlink(missing_ok=True)
        side_manifest.unlink(missing_ok=True)
        meta["skipped_report"] = None
        meta["manifest"] = None


