"""P4: select / 表模式 download 的一行排除统计 (stderr, 不落盘)."""
from organise_sra.curate import excluded as selection


def _row(run, strat, layout="PAIRED", bases="2000000000"):
    return {"Run": run, "bases": bases, "LibraryLayout": layout, "LibraryStrategy": strat, "LibrarySource": "GENOMIC",
            "Platform": "ILLUMINA", "category_derived": "shallow_WGS", "sample_key_derived": run}


def test_exclusion_line_counts():
    rows = [_row("A", "WGS"), _row("B", "WGS", layout="SINGLE"), _row("C", "WGS", bases="0"), _row("D", "WGS")]
    p = {"types": ["shallow_WGS"], "layout": "PAIRED"}
    line = selection.exclusion_line(rows, p)
    assert "bases=0 1 run" in line and "layout≠PAIRED 1 run" in line


def test_select_prints_exclusion_to_stderr_only(tmp_path, capsys):
    import shutil
    from pathlib import Path

    from organise_sra.curate import select
    shutil.copyfile(Path(__file__).parent / "golden" / "v060" / "table.tsv", tmp_path / "table.tsv")
    select.main([str(tmp_path), "--export-runs", "-"])
    cap = capsys.readouterr()
    assert "[select] 排除:" in cap.err and "[select] 排除:" not in cap.out


def test_exclusion_line_all_layout_and_none():
    rows = [_row("A", "WGS", layout="SINGLE")]
    line = selection.exclusion_line(rows, {"types": ["shallow_WGS"], "layout": "ALL"})
    assert "layout≠ALL 0 run" in line and "未选类型前3: 无" in line
