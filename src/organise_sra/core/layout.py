"""项目目录的分层 (design v2 6): 数据 TSV 留在根目录, 其余文件按类放进 reports/ lists/ state/.

at(d, name) 只算路径 (读取用, 不建目录); out(d, name) 建好所在子目录再给路径 (写入用).
"""
from pathlib import Path

REPORTS = "reports"
LISTS = "lists"
STATE = "state"

_STATE_NAMES = {"manifest.json", "sra_uids.txt", "update_history.tsv", "runs_new.txt", "runs_changed.txt",
                "table.stamp.json", "download_history.tsv", "download_plan.json"}
_LIST_NAMES = {"runs_not_found.txt", "records_skipped.txt", "annotate_missing.txt", "taxonomy_missing.txt", "projects_empty.txt", "empty_runs.tsv", "runs_scope_extra.tsv"}
_LIST_PREFIXES = ("run_list_", "selected_", "longread_")


def subdir(name):
    """文件名 -> 所在子目录名 ('' 为项目根)."""
    if name in _STATE_NAMES or name.startswith(("download_plan.", "runinfo_expanded.")):
        return STATE
    if name in _LIST_NAMES or name.startswith(_LIST_PREFIXES):
        return LISTS
    return ""


def at(d, name):
    return Path(d) / subdir(name) / name


def out(d, name):
    p = at(d, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p
