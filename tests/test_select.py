import pytest
from conftest import TAXON, load_step

from organise_sra.core.exceptions import UsageError
from organise_sra.core.io.tsv import write_tsv
from organise_sra.curate import selection
from organise_sra.curate.selection import expand_types

COLS = ["Run", "BioSample", "sample_key_derived", "category_derived", "rna_type_derived", "long_type_derived", "TaxID",
        "BioProject", "bases", "LibraryLayout", "Platform", "ReleaseDate"]


def r(run, gb, taxid="1", bp="P1", cat="shallow_WGS", sample=None, layout="PAIRED", plat="ILLUMINA", rel="2020-01-01",
      rna="", lt=""):
    return {"Run": run, "BioSample": sample or run, "sample_key_derived": sample or run, "category_derived": cat,
            "rna_type_derived": rna, "long_type_derived": lt, "TaxID": taxid, "BioProject": bp,
            "bases": str(int(gb * 1e9)), "LibraryLayout": layout, "Platform": plat, "ReleaseDate": rel}


def units(rows, types=("shallow_WGS",), top=3, layout="PAIRED", plats=None, **kw):
    """旧 select_samples 的等价调用: 项目策略 each (旧行为), 经 selection.select_units."""
    p = {"types": list(types), "platforms": plats, "layout": layout, "top": top, "per": "sample", "order": "largest",
         "seed": None, "group_by": "species-project", "max_per_project": None, "policy": "each", "sample_runs": "all",
         "require_biosample": False, "min_gb": None, "max_gb": None, **kw}
    return selection.select_units(rows, COLS, p)


def sel(rows, *a, **kw):
    return units(rows, *a, **kw)[1]


def keys(rows):
    return [x["sample_key_derived"] for x in rows]


def test_top_per_group_largest_default():
    out = sel([r("A", 1), r("B", 5), r("C", 3), r("D", 2)])
    assert keys(out) == ["B", "C", "D"]


def test_smallest():
    assert keys(sel([r("A", 1), r("B", 5), r("C", 3), r("D", 2)], order="smallest")) == ["A", "D", "C"]


def test_first_keeps_table_order():
    assert keys(sel([r("C", 3), r("A", 1), r("B", 5)], order="first", top=2)) == ["C", "A"]


def test_newest_by_release_date_sample_uses_latest_run():
    rows = [r("R1", 1, sample="A", rel="2019-01-01"), r("R2", 1, sample="A", rel="2024-01-01"),
            r("R3", 1, sample="B", rel="2022-01-01"), r("R4", 1, sample="C", rel="2018-01-01")]
    assert keys(sel(rows, order="newest", top=2)) == ["A", "B"]


def test_random_seed_reproducible():
    rows = [r(f"S{i:02d}", 1 + i) for i in range(20)]
    a1, a2 = keys(sel(rows, order="random", seed=5, top=5)), keys(sel(rows, order="random", seed=5, top=5))
    a3 = keys(sel(rows, order="random", seed=6, top=5))
    assert a1 == a2 and a1 != a3 and a1 != keys(sel(rows, top=5))
    assert keys(sel(list(reversed(rows)), order="random", seed=5, top=5)) == a1     # 与表中顺序无关


def test_gb_range_closed_sample_level():
    rows = [r("A", 1), r("B", 2, sample="B"), r("C", 5), r("D", 8)]
    rows.append(r("B2", 1, sample="B"))                      # 样本 B = 2 + 1 = 3 Gb
    assert sorted(keys(sel(rows, min_gb=3, max_gb=5))) == ["B", "C"]      # 闭区间两端都含
    assert keys(sel(rows, max_gb=0.5)) == []


def test_gb_range_run_level():
    rows = [r("A", 1, sample="S"), r("B", 2, sample="S"), r("C", 4, sample="S")]
    out = sel(rows, per="run", min_gb=2, max_gb=4)
    assert [x["runs"] for x in out] == ["C", "B"]


def test_group_by_species_vs_species_project():
    rows = [r("A", 5, bp="P1"), r("B", 4, bp="P1"), r("C", 3, bp="P2"), r("D", 2, bp="P2")]
    assert len(sel(rows, top=1)) == 2                                    # 每 项目 1 个
    assert keys(sel(rows, top=1, group_by="species")) == ["A"]           # 每 物种 1 个
    assert keys(sel(rows, top=2, group_by="project")) == ["A", "B", "C", "D"]


def test_max_per_project():
    rows = [r("A", 5, bp="P1"), r("B", 4, bp="P1"), r("C", 3, bp="P2"), r("D", 2, bp="P2")]
    out = sel(rows, top=3, group_by="species", max_per_project=1)
    assert keys(out) == ["A", "C"]


def test_fine_types_rna_split():
    rows = [r("B", 1, cat="RNA-Seq", rna="bulk_RNA"), r("S", 2, cat="RNA-Seq", rna="scRNA"),
            r("L", 3, cat="long_read_RNA"), r("H", 4, cat="long_read_WGS", lt="HiFi"),
            r("O", 5, cat="long_read_WGS", lt="ONT")]
    assert keys(sel(rows, types=["bulk_RNA"])) == ["B"]
    assert keys(sel(rows, types=["scRNA"])) == ["S"]
    assert sorted(keys(sel(rows, types=expand_types("RNA")))) == ["B", "L", "S"]
    assert keys(sel(rows, types=["HiFi"])) == ["H"] and keys(sel(rows, types=["ONT"])) == ["O"]


def test_selected_type_column_is_fine():
    cols, out = units([r("S", 2, cat="RNA-Seq", rna="scRNA")], types=["scRNA"])
    assert out[0]["category_derived"] == "scRNA" and "category_derived" in cols


def test_expand_types():
    assert expand_types("RNA") == ["bulk_RNA", "scRNA", "spatial_RNA", "long_RNA"]
    assert expand_types("WGS,deep_WGS") == ["shallow_WGS", "deep_WGS"]
    with pytest.raises(ValueError, match="RNA-Seq"):
        expand_types("RNA-Seq")


def test_layout_and_platform_filter():
    rows = [r("A", 1, layout="SINGLE"), r("B", 1, plat="DNBSEQ"), r("C", 1)]
    assert sorted(keys(sel(rows))) == ["B", "C"]
    assert len(sel(rows, layout="ALL")) == 3
    assert keys(sel(rows, layout="ALL", plats=["DNBSEQ"])) == ["B"]


def test_sp_taxids_not_collapsed():
    assert len(sel([r("A", 1, taxid="900"), r("B", 1, taxid="901")], top=1, group_by="species")) == 2


def test_empty_bases_run_dropped():
    assert sel([r("A", 0), r("B", 1)]) and keys(sel([r("A", 0), r("B", 1)])) == ["B"]


def put(project, rows):
    project.mkdir(parents=True)
    write_tsv(project / "table.tsv", COLS, rows)


def test_step_outputs_and_summary(project, capsys):
    put(project, [r("SRR1", 2, sample="A"), r("SRR2", 1, sample="A"), r("SRR3", 1, cat="Hi-C")])
    assert load_step("05_select").main(["--name", TAXON, "--type", "WGS", "--min-gb", "1", "--order", "random",
                                        "--seed", "9", "--tag", "default"]) == 0
    assert (project / "lists" / "run_list_default.txt").read_text().split() == ["SRR1", "SRR2"]
    assert (project / "lists" / "selected_default.tsv").exists()
    out = capsys.readouterr().out
    assert "seed 9" in out and "shallow_WGS,deep_WGS" in out and "项目策略 strict" in out


def test_step_random_prints_seed(project, capsys):
    put(project, [r("SRR1", 2)])
    load_step("05_select").main(["--name", TAXON, "--order", "random"])
    assert "seed " in capsys.readouterr().out


def test_step_unknown_type_and_bad_combo(project):
    put(project, [r("SRR1", 2)])
    with pytest.raises(UsageError, match="可用类型"):
        load_step("05_select").main(["--name", TAXON, "--type", "RNA-Seq"])
    with pytest.raises(UsageError, match="max-per-project"):
        load_step("05_select").main(["--name", TAXON, "--max-per-project", "1"])
    with pytest.raises(UsageError, match="min-gb"):
        load_step("05_select").main(["--name", TAXON, "--min-gb", "5", "--max-gb", "1"])


def test_select_empty(project):
    put(project, [])
    assert load_step("05_select").main(["--name", TAXON]) == 0
    assert not (project / "lists" / "run_list_default.txt").exists()


def test_per_run_with_no_runs(project):
    put(project, [])
    assert load_step("05_select").main(["--name", TAXON, "--per", "run"]) == 0
    assert not (project / "lists" / "run_list_default.txt").exists()


@pytest.mark.parametrize("command", ["select", "download"])
def test_all_fields_cli(project, command, capsys):
    from organise_sra.cli.main import main

    project.mkdir(parents=True)
    write_tsv(project / "table.tsv", COLS + ["study_abstract"],
              [dict(r("SRR1", 1), study_abstract="Coastal"), r("SRR2", 2)])
    extra = ["--dry-run"] if command == "download" else []
    argv = [command, str(project), "--no-proxy", *extra]
    assert main(argv + ["--all-fields", "[", "--all-fields-regex"]) == 2
    assert "All Fields 正则表达式无效" in capsys.readouterr().err
    assert main(argv + ["--all-fields", "coastal"]) == 0
    assert "All Fields" in capsys.readouterr().out
    lists = list((project / "lists").glob("run_list_*_fields-*.txt"))
    assert len(lists) == 1 and lists[0].read_text().split() == ["SRR1"]
