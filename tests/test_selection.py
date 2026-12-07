"""selection.py 筛选引擎: 项目策略、项目得分、物种键 (--worms)、run_fallback、--sample-runs、类型归一、自动标签 (离线)."""
import pytest
from conftest import TAXON
from test_select import COLS, r
from test_wormsmap import w

from organise_sra.cli import main as cli
from organise_sra.core.args import namespace_for
from organise_sra.core.exceptions import UsageError
from organise_sra.core.io.tsv import read_tsv, write_tsv
from organise_sra.curate import selection
from organise_sra.curate.selection import expand_types


def P(**kw):
    kw.setdefault("seed", None)
    return selection.params(namespace_for(selection.add_selection_options, "select", **kw))


def run(rows, worms=None, **kw):
    p = P(**kw)
    return selection.select_units(rows, COLS, p, worms)[1]


def keys(sel):
    return sorted(x["sample_key_derived"] for x in sel)


def test_strict_locks_best_project_no_cross_fill():
    # P2 有 2 个候选, P1 只有 1 个大样本: min(候选数, N) 先比, P2 胜; strict 不补 P1
    rows = [r("A", 10, bp="P1"), r("B", 1, bp="P2"), r("C", 1, bp="P2")]
    assert keys(run(rows)) == ["B", "C"]


def test_fill_tops_up_from_next_project_and_marks_it():
    rows = [r("A", 10, bp="P1"), r("B", 1, bp="P2"), r("C", 1, bp="P2")]
    sel = run(rows, project_policy="fill")
    assert keys(sel) == ["A", "B", "C"]
    assert {x["sample_key_derived"]: x["fill_from_other_project"] for x in sel} == {"A": 1, "B": 0, "C": 0}


def test_fill_never_exceeds_top():
    rows = [r("A", 10, bp="P1"), r("B", 1, bp="P2"), r("C", 1, bp="P2"), r("D", 1, bp="P3")]
    assert len(run(rows, project_policy="fill", top=2)) == 2


def test_each_is_legacy_per_project():
    rows = [r("A", 10, bp="P1"), r("B", 1, bp="P2"), r("C", 1, bp="P2")]
    assert keys(run(rows, project_policy="each", top=1)) == ["A", "B"] or keys(run(rows, project_policy="each", top=1)) == ["A", "C"]
    assert len(run(rows, project_policy="each", top=1)) == 2


def test_group_by_implies_each_and_conflicts_with_other_policy():
    assert P(group_by="species")["policy"] == "each"
    with pytest.raises(UsageError):
        P(group_by="species", project_policy="strict")


def test_score_ties_break_by_gb_then_release_then_bioproject():
    same = [r("A", 2, bp="P2"), r("B", 2, bp="P1")]
    assert keys(run(same, top=1)) == ["B"]                                   # 全并列: BioProject 号小者
    gb = [r("A", 2, bp="P2"), r("B", 3, bp="P1")]
    assert keys(run(gb, top=1)) == ["B"]
    assert keys(run([r("A", 3, bp="P2"), r("B", 2, bp="P1")], top=1)) == ["A"]   # 候选数相同比 Gb
    rel = [r("A", 2, bp="P2", rel="2024-01-01"), r("B", 2, bp="P1", rel="2020-01-01")]
    assert keys(run(rel, top=1)) == ["A"]                                    # Gb 相同比发布日期


def test_smallest_order_prefers_smaller_total_gb():
    rows = [r("A", 9, bp="P1"), r("B", 1, bp="P2")]
    assert keys(run(rows, top=1, order="smallest")) == ["B"]


def test_species_are_independent_groups():
    rows = [r("A", 5, taxid="1", bp="P1"), r("B", 5, taxid="2", bp="P2")]
    assert keys(run(rows)) == ["A", "B"]


def test_worms_merges_synonyms_into_one_species_group():
    rows = [r("A", 5, taxid="1", bp="P1"), r("B", 1, taxid="2", bp="P2"), r("C", 1, taxid="2", bp="P2")]
    for x in rows:
        x["id_level_derived"] = "species"
    worms = {"1": w("1"), "2": w("2")}                                       # 同一 valid_AphiaID=100
    sel = run(rows, worms, top=2)
    assert keys(sel) == ["B", "C"] and {x["species_key"] for x in sel} == {"A100"}
    assert len(run(rows, None, top=2)) == 3                                  # 不开 --worms: 两个 TaxID 各自成组


def test_no_biosample_kept_as_run_fallback_or_excluded():
    nobs = r("SRR9", 5)
    nobs["BioSample"] = ""
    rows = [nobs, r("B", 1, sample="S2")]
    sel = {x["sample_key_derived"]: x for x in run(rows)}
    assert sel["SRR9"]["sample_key_kind"] == "run_fallback" and sel["S2"]["sample_key_kind"] == "biosample"
    assert keys(run(rows, require_biosample=True)) == ["S2"]


def test_sample_runs_all_vs_best_and_runs_in_sample():
    rows = [r("R1", 1, sample="S"), r("R2", 4, sample="S"), r("R3", 2, sample="T")]
    allr = {x["sample_key_derived"]: x for x in run(rows)}
    assert allr["S"]["runs"] == "R1;R2" and allr["S"]["runs_in_sample"] == 2 and allr["T"]["runs_in_sample"] == 1
    best = {x["sample_key_derived"]: x for x in run(rows, sample_runs="best")}
    assert best["S"]["runs"] == "R2" and best["S"]["runs_in_sample"] == 2 and best["S"]["total_Gb"] == 4


def test_per_run_units():
    rows = [r("R1", 1, sample="S"), r("R2", 4, sample="S")]
    assert [x["runs"] for x in run(rows, per="run", top=1)] == ["R2"]


def test_types_tolerate_case_and_dash():
    assert expand_types("HiFi") == expand_types("hifi") == ["HiFi"]
    assert expand_types("shallow-wgs") == ["shallow_WGS"] and expand_types("Bulk-RNA") == ["bulk_RNA"]
    assert "ONT" in expand_types("long-read")
    with pytest.raises(UsageError):
        P(type="nonsense")


def test_auto_tag():
    assert selection.auto_tag(P(type="HiFi", top=3)) == "hifi_top3"
    assert selection.auto_tag(P(type="shallow_WGS,bulk-RNA", top=2, per="run")) == "shallow-wgs-bulk-rna_top2_run"


def test_cli_dir_positional_writes_auto_tag_and_keeps_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    d = tmp_path / "X_sra"
    d.mkdir()
    write_tsv(d / "table.tsv", COLS, [r("R1", 2, cat="shallow_WGS"), r("R2", 3, cat="shallow_WGS", sample="S2")])
    assert cli.main(["select", str(d), "--type", "shallow-wgs", "--top", "1", "-q"]) == 0
    assert (d / "lists" / "run_list_shallow-wgs_top1.txt").read_text().split() == ["R2"]
    assert not (d / "lists" / "run_list_default.txt").exists()
    assert cli.main(["select", "--name", "X", "-o", str(d), "--tag", "default", "-q"]) == 0      # 旧写法仍可用
    cols, rows = read_tsv(d / "lists" / "selected_default.tsv")
    assert "runs_in_sample" in cols and len(rows) == 2


def test_inventory_taxon_positional_equals_option(monkeypatch):
    from organise_sra.cli.parser import build_parser
    ns = build_parser().parse_args(["inventory", TAXON])
    assert ns.taxon_pos == TAXON and ns.cmd == "inventory"


def test_all_fields_filters_complete_run_rows_before_sample_aggregation():
    rows = [
        dict(r("R1", 1, sample="S"), study_abstract="Coastal survey", custom_attribute="TIDAL"),
        dict(r("R2", 4, sample="S"), study_abstract="Coastal", custom_attribute="Excluded TIDAL"),
        dict(r("R3", 2), study_abstract="Coastal survey", custom_attribute="inland"),
    ]
    settings = dict(all_fields=["coastal", "survey"], all_fields_any=["tidal", "estuary"],
                    exclude_all_fields=["excluded"], platform="ILLUMINA", type="shallow_WGS")
    assert selection.run_ids(run(rows, **settings)) == ["R1"]
    assert not run(rows, **dict(settings, platform="PACBIO_SMRT"))
    assert not run(rows, **dict(settings, type="bulk_RNA"))
    assert not run(rows, all_fields=["surveyTIDAL"])
    assert not run(rows, all_fields=["tidal"], all_fields_case_sensitive=True)
    assert selection.run_ids(run(rows, all_fields=[r"^tidal$"], all_fields_regex=True)) == ["R1"]
    p = P(**settings)
    assert "All Fields AND" in selection.condition_text(p)
    assert selection.auto_tag(p) != selection.auto_tag(P(type="shallow_WGS"))
