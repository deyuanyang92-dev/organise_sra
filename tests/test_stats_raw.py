"""P5: stats --mode raw 与 definitions 定义表."""
import csv

from xlsx_read import Book

from organise_sra.curate import stats


def _ri(tmp_path):
    cols = ["Run", "bases", "size_MB", "LibraryStrategy", "LibrarySource", "Platform", "LibraryLayout", "BioSample", "TaxID"]
    rows = [["R1", "2000000000", "100", "WGS", "GENOMIC", "ILLUMINA", "PAIRED", "S1", "1"],
            ["R2", "3000000000", "200", "RNA-Seq", "TRANSCRIPTOMIC", "ILLUMINA", "PAIRED", "S2", "1"],
            ["R3", "1000000000", "50", "EST", "TRANSCRIPTOMIC", "ILLUMINA", "SINGLE", "S3", "1"],
            ["R4", "0", "0", "WGS", "GENOMIC", "ILLUMINA", "PAIRED", "S4", "1"]]
    p = tmp_path / "ri.tsv"
    p.write_text("\n".join("\t".join(r) for r in [cols] + rows) + "\n", encoding="utf-8")
    return p


def test_raw_groups_by_library_strategy(tmp_path, capsys):
    out = tmp_path / "s.tsv"
    rc = stats.main([str(_ri(tmp_path)), "--mode", "raw", "--out", str(out)])
    assert rc == 0
    rows = list(csv.DictReader(open(out, encoding="utf-8"), delimiter="\t"))
    assert {r["data_type"] for r in rows} == {"EST", "RNA-Seq", "WGS"}
    assert next(r for r in rows if r["data_type"] == "WGS")["n_runs"] == "1"        # bases=0 不统计


def test_definitions_sidecar_tsv_and_xlsx_sheet(tmp_path):
    ri = _ri(tmp_path)
    stats.main([str(ri), "--mode", "raw", "--out", str(tmp_path / "s.csv")])
    defs = list(csv.DictReader(open(tmp_path / "s.definitions.tsv", encoding="utf-8"), delimiter="\t"))
    assert [d["data_type"] for d in defs] == ["EST", "RNA-Seq", "WGS"] and defs[0]["raw_strategies"] == "EST"
    stats.main([str(ri), "--mode", "coarse", "--out", str(tmp_path / "c.xlsx")])
    b = Book(tmp_path / "c.xlsx")
    assert "Definitions" in b.sheetnames
    v = b.values("Definitions")
    assert v[0] == ["data_type", "definition", "threshold", "raw_strategies"]
    assert any(r[0] == "shallow_WGS" and "< 10" in r[2] for r in v[1:])


def test_raw_type_filter_and_field(tmp_path, capsys):
    out = tmp_path / "s.tsv"
    stats.main([str(_ri(tmp_path)), "--mode", "raw", "--type", "wgs,est", "--field", "Platform:illumina", "--out", str(out)])
    rows = list(csv.DictReader(open(out, encoding="utf-8"), delimiter="\t"))
    assert {r["data_type"] for r in rows} == {"EST", "WGS"}
