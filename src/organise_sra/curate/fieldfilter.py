"""按列过滤: --field COL:PATTERN (可重复, 之间取 AND, 不区分大小写的正则, 搜索而非全匹配) 与内部列判定.

别名: title -> experiment_title, accession -> Run, instrument -> Platform 或 Model (任一列命中即保留).
内部列 (--scope all 的 All Fields 全列检索默认跳过): download_path, *Hash, *_rule_derived.
列不存在 / 格式不对 / 正则非法 -> UsageError (退出码 2), 不静默返回空结果.
"""
import re

from ..core.exceptions import UsageError

ALIASES = {"title": ("experiment_title",), "accession": ("Run",), "instrument": ("Platform", "Model")}


def is_internal(col):
    return col == "download_path" or col.endswith("Hash") or col.endswith("_rule_derived")


def parse_fields(specs):
    """['title:coral', ...] -> [(原列名, 规范列名元组, 已编译正则)]; 同一别名也可直接写真实列名."""
    out = []
    for s in specs or []:
        col, sep, pat = s.partition(":")
        col = col.strip()
        if not sep or not col:
            raise UsageError(f"--field 须写成 列名:正则, 收到 {s!r}")
        try:
            rx = re.compile(pat, re.IGNORECASE)
        except re.error as e:
            raise UsageError(f"--field {s!r} 的正则无效: {e}") from e
        out.append((col, ALIASES.get(col.lower(), (col,)), rx))
    return out


def apply_fields(rows, columns, parsed):
    """过滤 rows (列表 of dict); columns = 可用列名. 指定列不存在 -> UsageError. 返回新列表."""
    have = set(columns)
    for given, cols, _ in parsed:
        # 别名映射多列时, 只要有一列存在即可 (RunInfo 缺 Platform 或 Model 之一也能过滤)
        if not any(c in have for c in cols):
            hint = f" (别名 {given} -> {'/'.join(cols)})" if (given,) != cols else ""
            raise UsageError(f"--field 指定的列 {'/'.join(cols)!r}{hint} 不存在; 可用列: {', '.join(sorted(have)[:40])}")
    return [r for r in rows if all(any(rx.search(str(r.get(c) or "")) for c in cols) for _, cols, rx in parsed)]


def field_note(parsed):
    return "--field " + " AND ".join(f"{'|'.join(cols)}~/{rx.pattern}/i" for _, cols, rx in parsed)
