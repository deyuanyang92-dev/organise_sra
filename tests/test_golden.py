"""黄金回归 (design v2 9): 同一夹具上 inventory 的产物与 0.6.0 基线 (tests/golden/v060/) 逐文件比对.

基线只生成一次 (见 tests/golden/README.md), 不得重新生成. 0.7.0 新增的 original_files / library_protocol
两列在比较 annotate.tsv / table.tsv 前删去; 0.6.0 中为空的 4 个清单在新输出里不应存在; run.log 不比较.
"""
import sys
from pathlib import Path

from conftest import FIX, TAXON, fake_eutils
from xlsx_read import Book

sys.path.insert(0, str(Path(__file__).resolve().parent / "golden"))
import compare  # noqa: E402

from organise_sra.cli import main as cli  # noqa: E402
from organise_sra.steps import annotate, taxonomy  # noqa: E402

GOLD = FIX / "golden"
# 基线文件名 -> 新输出里的相对路径 (目前仍是平铺布局; 输出目录分层 (v2 6) 落地后在此改映射)
LAYOUT = {}


def _drop_new_cols(rows):
    """sheet 的二维值 (首行表头) 删去 0.7.0 新增的两列."""
    keep = [i for i, h in enumerate(rows[0]) if h not in compare.DROP]
    return [[r[i] if i < len(r) else None for i in keep] for r in rows]


def _xlsx_diffs(base, new):
    """总表 xlsx 同样含新增的两列 (v2 5.2); 删去后逐 sheet 逐单元格比较. compare.py 属基线, 不改."""
    a, b = Book(base), Book(new)
    if a.sheetnames != b.sheetnames:
        return [f"sheet names {a.sheetnames} != {b.sheetnames}"]
    return [f"sheet {s} differs" for s in a.sheetnames
            if _drop_new_cols(a.values(s)) != _drop_new_cols(b.values(s))]


def test_inventory_matches_v060(tmp_path, monkeypatch):
    xml = (GOLD / "sra_pkg.xml").read_text(encoding="utf-8")
    tax = (GOLD / "taxonomy.xml").read_text(encoding="utf-8")
    eu, _ = fake_eutils([("db=sra", xml), ("db=taxonomy", tax), ("efetch", xml)])
    monkeypatch.setattr(annotate, "Eutils", lambda *a, **k: eu)
    monkeypatch.setattr(taxonomy, "Eutils", lambda *a, **k: eu)
    monkeypatch.setenv("ORGANISE_SRA_TODAY", "2026-01-01")
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "out"
    rc = cli.main(["inventory", "--name", TAXON, "--runinfo-file", str(GOLD / "runinfo.csv"), "--outdir", str(out)])
    assert rc == 0
    diffs = compare.compare(out, LAYOUT, drop_cols=compare.DROP)
    sra = "_test_sra_SRA_2026-01-01.xlsx"
    assert [d for d in diffs if not d.startswith(sra)] == []
    assert _xlsx_diffs(compare.BASE / sra, out / LAYOUT.get(sra, sra)) == []
    assert len(list(compare.BASE.iterdir())) == 21
