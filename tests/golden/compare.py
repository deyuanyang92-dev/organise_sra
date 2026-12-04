"""Compare an inventory output directory with the 0.6.0 golden baseline (tests/golden/v060/).

Rules (acceptance.md section 9): 16 compared files; run.log not compared; 4 empty baseline lists must
not exist in the new output unless allow_empty=True (0.6.0 self-check).
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from xlsx_read import Book  # noqa: E402

BASE = HERE / "v060"
EMPTY = ["annotate_missing.txt", "runs_changed.txt", "runs_not_found.txt", "taxonomy_missing.txt"]
DROP = ["original_files", "library_protocol"]
SKIP_JSON_KEYS = {"xlsx", "sha1"}


def _drop_cols(text, cols):
    lines = text.split("\n")
    head = lines[0].split("\t")
    keep = [i for i, h in enumerate(head) if h not in cols]
    return "\n".join("\t".join(r.split("\t")[i] for i in keep) if r else r for r in lines)


def _norm_json(p):
    return {k: v for k, v in json.loads(p.read_text(encoding="utf-8")).items() if k not in SKIP_JSON_KEYS}


def compare(new, layout, drop_cols=(), allow_empty=False):
    """layout: baseline name -> relative path inside `new`. Returns list of difference strings."""
    new = Path(new)
    diffs = []
    for p in sorted(BASE.iterdir()):
        name = p.name
        if name == "run.log":
            continue
        rel = layout.get(name, name)
        q = new / rel
        if p.stat().st_size == 0 and name in EMPTY:
            if q.exists() and not allow_empty:
                diffs.append(f"{name}: empty in 0.6.0 but exists in new ({rel})")
            continue
        if not q.exists():
            diffs.append(f"{name}: missing ({rel})")
        elif name.endswith(".xlsx"):
            a, b = Book(p), Book(q)
            if a.sheetnames != b.sheetnames:
                diffs.append(f"{name}: sheet names {a.sheetnames} != {b.sheetnames}")
                continue
            for s in a.sheetnames:
                if a.values(s) != b.values(s):
                    diffs.append(f"{name}: sheet {s} cell values differ")
        elif name.endswith(".json"):
            if _norm_json(p) != _norm_json(q):
                diffs.append(f"{name}: json differs")
        else:
            x, y = p.read_text(encoding="utf-8"), q.read_text(encoding="utf-8")
            if name in ("annotate.tsv", "table.tsv"):
                y = _drop_cols(y, drop_cols)
            if x != y:
                diffs.append(f"{name}: text differs")
    return diffs
