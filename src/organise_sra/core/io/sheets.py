"""报告输出格式: xlsx (默认) / tsv / csv / all. 数据 TSV (table.tsv 等) 始终写; 这里只管 reports/ 下的交付表."""
import csv
from pathlib import Path

from .xlsx import write_xlsx

FORMATS = ["xlsx", "tsv", "csv", "all"]


def _cell(r, i, c):
    v = r.get(c) if isinstance(r, dict) else (r[i] if i < len(r) else "")
    return "" if v is None else v


def write_delimited(path, cols, rows, delimiter):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=delimiter, lineterminator="\n")
        w.writerow(cols)
        for r in rows:
            w.writerow([_cell(r, i, c) for i, c in enumerate(cols)])
    return path


def write_report(base, sheets, fmt="xlsx"):
    """base: 不带扩展名的路径; sheets: {工作表名: (cols, rows)} -> 写出的文件路径列表 (xlsx 在前).
    tsv / csv: 一张表写 <base>.<ext>, 多张表写 <base>_<工作表名>.<ext> (UTF-8, 无 BOM, \\n 换行)."""
    base = Path(base)
    out = []
    if fmt in ("xlsx", "all"):
        out.append(write_xlsx(base.with_name(base.name + ".xlsx"), sheets))
    for f, sep in (("tsv", "\t"), ("csv", ",")):
        if fmt in (f, "all"):
            for name, (cols, rows) in sheets.items():
                stem = base.name if len(sheets) == 1 else f"{base.name}_{name}"
                out.append(write_delimited(base.with_name(f"{stem}.{f}"), cols, rows, sep))
    return out
