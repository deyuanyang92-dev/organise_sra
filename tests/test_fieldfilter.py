"""P2: --field COL:PATTERN 与内部列判定."""
import csv
import re
from pathlib import Path

import pytest

from organise_sra.cli import main as cli
from organise_sra.core.exceptions import UsageError
from organise_sra.curate import fieldfilter
from organise_sra.curate.selection import _match_fields

FIX = Path(__file__).parent / "fixtures" / "runinfo.csv"        # SRR1, SRR2 (shallow WGS); SRR3 (RNA-Seq)


def test_is_internal():
    assert all(map(fieldfilter.is_internal, ["download_path", "MD5Hash", "category_rule_derived"]))
    assert not any(map(fieldfilter.is_internal, ["Run", "category_derived", "Hashtag"]))


def test_parse_errors_are_clear():
    with pytest.raises(UsageError, match="列名:正则"):
        fieldfilter.parse_fields(["nocolon"])
    with pytest.raises(UsageError, match="正则无效"):
        fieldfilter.parse_fields(["Run:(unclosed"])


def test_apply_and_semantics_and_alias():
    rows = [{"Run": "SRR1", "Model": "Illumina HiSeq"}, {"Run": "SRR2", "Model": "Illumina NovaSeq"},
            {"Run": "ERR9", "Model": "Illumina NovaSeq"}]
    cols = ["Run", "Model"]
    f = fieldfilter.parse_fields(["instrument:novaseq", "accession:^SRR"])      # 忽略大小写, AND
    assert [r["Run"] for r in fieldfilter.apply_fields(rows, cols, f)] == ["SRR2"]


def test_instrument_alias_matches_platform_or_model():
    rows = [{"Run": "1", "Platform": "PACBIO_SMRT", "Model": "Sequel II"},
            {"Run": "2", "Platform": "OXFORD_NANOPORE", "Model": "PromethION"},
            {"Run": "3", "Platform": "ILLUMINA", "Model": "NovaSeq 6000"}]
    cols = ["Run", "Platform", "Model"]
    for pat, want in (("PacBio", ["1"]), ("Oxford", ["2"]), ("promethion", ["2"]), ("NovaSeq", ["3"])):
        f = fieldfilter.parse_fields([f"instrument:{pat}"])
        assert [r["Run"] for r in fieldfilter.apply_fields(rows, cols, f)] == want
    only_model = fieldfilter.apply_fields([{"Run": "x", "Model": "Sequel II"}], ["Run", "Model"],
                                          fieldfilter.parse_fields(["instrument:sequel"]))
    assert len(only_model) == 1                       # 缺 Platform 列也能过滤


def test_missing_column_errors_with_alias_hint():
    f = fieldfilter.parse_fields(["title:coral"])
    with pytest.raises(UsageError, match="experiment_title.*别名 title"):
        fieldfilter.apply_fields([{"Run": "x"}], ["Run"], f)


def test_stats_field_filters_before_aggregation(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["stats", str(FIX), "--field", "accession:SRR3", "--out", "s.tsv"]) == 0
    out = capsys.readouterr().out
    assert "RNA-Seq_unsplit" in out and "shallow_WGS" not in out and "过滤掉 2 个 run" in out
    rows = list(csv.DictReader(open("s.tsv", encoding="utf-8"), delimiter="\t"))
    assert [r["data_type"] for r in rows] == ["RNA-Seq_unsplit"]


def test_stats_field_two_conditions_and(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["stats", str(FIX), "--field", "accession:SRR", "--field", "LibraryStrategy:rna"]) == 0
    out = capsys.readouterr().out
    assert "RNA-Seq_unsplit" in out and "shallow_WGS" not in out


@pytest.mark.parametrize("bad", ["nosuchcol:x", "Run:(", "Run"])
def test_stats_field_errors_exit_2(tmp_path, monkeypatch, capsys, bad):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["stats", str(FIX), "--field", bad]) == 2


def test_all_fields_skips_internal_columns_when_asked():
    row = {"Run": "R1", "download_path": "/data/secret", "x_rule_derived": "secret rule", "title": "coral"}
    hit = [re.compile("secret")]
    assert _match_fields(row, hit, [], [])                                  # organism: 照旧全列检索
    assert not _match_fields(row, hit, [], [], skip_internal=True)          # all: 跳过内部列
    assert _match_fields(row, [re.compile("coral")], [], [], skip_internal=True)
