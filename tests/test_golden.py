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

from organise_sra.catalog import annotate
from organise_sra.catalog import taxonomy_step as taxonomy  # noqa: E402
from organise_sra.cli import main as cli  # noqa: E402

GOLD = FIX / "golden"
DROP = compare.DROP + ["rna_type_derived", "rna_type_rule_derived", "assay_type_derived", "assay_type_rule_derived", "long_type_derived", "long_type_rule_derived", "qc_flag_derived"]    # 0.7.0 之后新增的派生列
# 基线文件名 -> 新输出里的相对路径 (输出目录分层, design v2 6)
LAYOUT = {
    "_test_sra_SRA_2026-01-01.xlsx": "reports/_test_sra_SRA_2026-01-01.xlsx",
    "_test_sra_brief_2026-01-01.xlsx": "reports/_test_sra_brief_2026-01-01.xlsx",
    "_test_sra_dist_2026-01-01.xlsx": "reports/_test_sra_dist_2026-01-01.xlsx",
    "run_list_default.txt": "lists/run_list_default.txt",
    "selected_default.tsv": "lists/selected_default.tsv",
    "annotate_missing.txt": "lists/annotate_missing.txt",
    "runs_not_found.txt": "lists/runs_not_found.txt",
    "taxonomy_missing.txt": "lists/taxonomy_missing.txt",
    "manifest.json": "state/manifest.json",
    "runs_new.txt": "state/runs_new.txt",
    "runs_changed.txt": "state/runs_changed.txt",
    "table.stamp.json": "state/table.stamp.json",
}


def _drop_new_cols(rows):
    """sheet 的二维值 (首行表头) 删去 0.7.0 新增的两列."""
    keep = [i for i, h in enumerate(rows[0]) if h not in DROP and h != "category_rule_derived"]
    return [[r[i] if i < len(r) else None for i in keep] for r in rows]


def _xlsx_diffs(base, new):
    """总表 xlsx 同样含新增的两列 (v2 5.2); 删去后逐 sheet 逐单元格比较. compare.py 属基线, 不改."""
    a, b = Book(base), Book(new)
    if a.sheetnames != b.sheetnames:
        return [f"sheet names {a.sheetnames} != {b.sheetnames}"]
    return [f"sheet {s} differs" for s in a.sheetnames if s != "Query"      # Query 页存 rules 全文, 0.7.2 删了 low_max_gb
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
    diffs = compare.compare(out, LAYOUT, drop_cols=DROP)
    sra = "_test_sra_SRA_2026-01-01.xlsx"
    dist = "_test_sra_dist_2026-01-01.xlsx"
    assert [d for d in diffs if not d.startswith((sra, dist, "dist.tsv", "table.tsv", "selected_default.tsv"))] == []
    # select (taxa 口径): category_derived 改用 dist 细分类, 夹具里 RNA-Seq 全是 bulk_RNA; 其余与基线逐字节一致
    # 新增的 4 个说明列 (species_key 等, selection.EXTRA_COLS) 在末尾, 比较前删去
    mine_sel = "".join("\t".join(ln.split("\t")[:-4]) + "\n" for ln in (out / "lists" / "selected_default.tsv").read_text().splitlines())
    assert mine_sel.replace("bulk_RNA", "RNA-Seq") == (compare.BASE / "selected_default.tsv").read_text()
    # 0.7.2: low_data_WGS 删除, category_rule_derived 的措辞变 ("in [0.5,10)" -> "< 10"); 其余列与基线一致
    from organise_sra.core.io.tsv import read_tsv
    skip = set(DROP) | {"category_rule_derived"}
    mine, base = read_tsv(out / "table.tsv"), read_tsv(compare.BASE / "table.tsv")
    strip = lambda t: [{k: v for k, v in r.items() if k not in skip} for r in t[1]]  # noqa: E731
    assert strip(mine) == strip(base)
    # dist 0.7.2: RNA-Seq 列拆为 bulk_RNA / scRNA (夹具无单细胞, 全是 bulk_RNA); 其余与基线逐字节一致
    assert (out / "dist.tsv").read_text().replace("bulk_RNA", "RNA-Seq") == (compare.BASE / "dist.tsv").read_text()
    # dist 新增 Summary 页 (0.7.1); Long / Matrix 两页必须与基线一致
    a, b = Book(compare.BASE / dist), Book(out / LAYOUT[dist])
    assert b.sheetnames == ["Summary"] + a.sheetnames
    norm = lambda v: [[("RNA-Seq" if x == "bulk_RNA" else x) for x in row] for row in v]  # noqa: E731
    assert [s for s in a.sheetnames if a.values(s) != norm(b.values(s))] == []
    assert _xlsx_diffs(compare.BASE / sra, out / LAYOUT[sra]) == []
    assert len(list(compare.BASE.iterdir())) == 21
