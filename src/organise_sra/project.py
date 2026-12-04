"""项目目录的缺省推断 (design v2 6): 没给 -o 与项目名时, 当前目录有 runinfo.tsv 就用当前目录;
否则取唯一的 *_sra 子目录; 有多个时报用法错误 (退出码 2) 并列出它们; 都没有返回 None.
"""
import json
from pathlib import Path

from . import layout
from .exceptions import UsageError


def detect(cwd="."):
    cwd = Path(cwd)
    if (cwd / "runinfo.tsv").exists():
        return cwd
    subs = sorted(p for p in cwd.glob("*_sra") if p.is_dir())
    if len(subs) > 1:
        raise UsageError("当前目录有多个项目目录: " + " ".join(p.name for p in subs)
                         + "\n请用 --name 或 -o 指定其中一个")
    return subs[0] if subs else None


def name_of(d):
    """项目目录的项目名: manifest.json 里的 taxon, 缺则取目录名 (去掉 _sra 后缀)."""
    try:
        t = json.loads(layout.at(d, "manifest.json").read_text(encoding="utf-8")).get("taxon")
    except (OSError, ValueError):
        t = None
    if t:
        return t
    n = Path(d).resolve().name
    return n[:-4] if n.endswith("_sra") else n
