"""读用户自己的表 (TSV / CSV / .xlsx 第一个工作表), 取其中一列 run 号 / 项目号. 纯标准库."""
import csv
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from ..exceptions import UsageError

ACC = re.compile(r"^[SED]RR\d+$")                                  # run 号
PROJ = re.compile(r"^(PRJ[EDN][A-Z]\d+|[SED]RP\d+|SAM[END]A?\d+|[SED]RS\d+)$")   # BioProject / SRA Study / BioSample / SRA Sample 号 (展开成 run)
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}


def _col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _read_xlsx(path, sheet=None):
    """-> 行列表 (每行为字符串列表). 只读值 (含共享字符串), 不读公式/样式."""
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        sheets = wb.find("m:sheets", _NS)
        names = [s.get("name") for s in sheets]
        i = names.index(sheet) if sheet else 0
        rid = sheets[i].get(f"{{{_NS['r']}}}id")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels if r.get("Id") == rid)
        target = target.lstrip("/") if target.startswith("/") else "xl/" + target
        root = ET.fromstring(z.read(target))
    rows = []
    for r in root.find("m:sheetData", _NS):
        vals = {}
        for c in r:
            t, v = c.get("t"), c.find("m:v", _NS)
            if t == "inlineStr":
                x = "".join(e.text or "" for e in c.iter(f"{{{_NS['m']}}}t"))
            elif v is None:
                x = ""
            elif t == "s":
                x = shared[int(v.text)]
            else:
                x = v.text or ""
            vals[_col_index(c.get("r"))] = x
        rows.append([vals.get(j, "") for j in range(max(vals) + 1)] if vals else [])
    return rows


def read_table(path, sheet=None):
    """-> (表头, 数据行). xlsx 按文件头识别; 文本按首行 tab/逗号多少判断分隔符."""
    path = Path(path)
    with open(path, "rb") as f:
        is_zip = f.read(2) == b"PK"
    if is_zip:
        rows = _read_xlsx(path, sheet)
    else:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        first = text.split("\n", 1)[0]
        delim = "\t" if first.count("\t") >= first.count(",") else ","
        rows = list(csv.reader(text.splitlines(), delimiter=delim))
    rows = [r for r in rows if any(x.strip() for x in r)]
    if not rows:
        return [], []
    w = max(len(r) for r in rows)
    rows = [r + [""] * (w - len(r)) for r in rows]
    return [x.strip() for x in rows[0]], rows[1:]


def tokens(cell):
    """一个单元格可含多个号: 'SRR1;SRR2' / 'SRR1, SRR2'; 转大写."""
    return [x.upper() for x in re.split(r"[\s,;]+", cell.strip()) if x]


def split_cell(cell):
    """同 tokens, 但保留原始大小写 (错误信息要回显用户原话)."""
    return [x for x in re.split(r"[\s,;]+", cell.strip()) if x]


def is_id(tok):
    return bool(ACC.match(tok) or PROJ.match(tok))


@dataclass
class Ids:
    """读表的结果: Run 号、项目号、非法输入 (均去重保序)."""

    runs: List[str] = field(default_factory=list)
    projects: List[str] = field(default_factory=list)
    invalid: List[str] = field(default_factory=list)


def classify(toks, ids=None):
    """把号按类别并入 ids (去重保序); 返回 ids. 合法号转大写; 非法输入保留原样 (错误输出回显原话)."""
    ids = ids or Ids()
    headers = {"run", "runs", "run_accession", "accession", "sra_accession", "bioproject", "project", "study",
               "sample", "biosample", "sra", "id", "ids"}
    for raw in toks:
        if raw.strip().lower() in headers:
            continue
        u = raw.upper()
        if ACC.match(u):
            bucket, t = ids.runs, u
        elif PROJ.match(u):
            bucket, t = ids.projects, u
        else:
            bucket, t = ids.invalid, raw
        if t not in bucket:
            bucket.append(t)
    return ids


def pick_column(header, rows, column=None, accept=is_id):
    """column: 列名 (不分大小写) 或 1 起的列号; 不给则取第一个"多数值是合法号"的列, 没有则取合法号最多的列. -> 列下标."""
    if column:
        if str(column).isdigit() and not any(h == str(column) for h in header):
            j = int(column) - 1
            if not 0 <= j < len(header):
                raise UsageError(f"--column {column} 超出范围 (共 {len(header)} 列)")
            return j
        low = [h.lower() for h in header]
        if str(column).lower() not in low:
            raise UsageError(f"找不到列 {column!r}; 现有列: {', '.join(header)}")
        return low.index(str(column).lower())
    best, j_best = 0, None
    for j in range(len(header)):
        vals = [r[j] for r in rows if r[j].strip()] + ([header[j]] if accept(header[j].upper()) else [])
        hit = sum(all(accept(t) for t in tokens(v)) for v in vals)
        if vals and hit * 2 > len(vals):
            return j
        if hit > best:
            best, j_best = hit, j
    if j_best is None:
        raise UsageError("表中没有 SRR/ERR/DRR 或 PRJ*/SRP 号; 用 --column 指定列")
    return j_best


def has_header(header):
    """首行本身就是 run 号或项目号 (无表头的清单) 时为 False."""
    return not any(is_id(t) for h in header for t in tokens(h))


def _scan(path, column, sheet, accept=is_id):
    """-> (表头, 数据行, 列下标或 None, 是否整表当清单). 无表头且没指定列时, 非 xlsx 文件按清单读全部单元格."""
    header, rows = read_table(path, sheet)
    with open(path, "rb") as f:
        is_zip = f.read(2) == b"PK"
    if header and not has_header(header):
        rows = [header] + rows
        header = ["Run"] if len(header) == 1 else [f"col{j + 1}" for j in range(len(header))]
        if not column and not is_zip:
            return header, rows, None
    return header, rows, pick_column(header, rows, column, accept)


def read_ids(path, column=None, sheet=None):
    """读清单或表格 -> Ids(runs, projects, invalid). 无表头的单列清单, 首行是号就当数据; 有表头时自动选列."""
    header, rows, j = _scan(path, column, sheet)
    ids = Ids()
    for r in rows:
        for cell in (r if j is None else [r[j]]):
            classify(split_cell(cell), ids)
    return ids


def runs_from_table(path, column=None, sheet=None):
    """-> (合法 run 号去重保序, 非 Run 号输入, 表头, 数据行, 列下标); 给 lineage 用 (项目号对它也算非法)."""
    header, rows, j = _scan(path, column, sheet, accept=lambda t: bool(ACC.match(t)))
    if j is None:
        j = pick_column(header, rows, None, accept=lambda t: bool(ACC.match(t)))
    ids = Ids()
    for r in rows:
        classify(split_cell(r[j]), ids)
    return ids.runs, ids.projects + ids.invalid, header, rows, j
