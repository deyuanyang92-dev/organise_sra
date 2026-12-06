"""--worms 下游 (brief / dist / result) 套用 worms.tsv: 异名合并、回退、不改默认输出 (离线)."""
from organise_sra.curate import pipeline
from organise_sra.curate.reports import brief, dist, result
from organise_sra.taxonomy import worms, wormsmap


def row(tid, genus, species, level="species", run="SRR1", fam="NcbiFam"):
    return {"TaxID": tid, "family": fam, "genus": genus, "species": species, "id_level_derived": level,
            "category_derived": "RNA-Seq", "Run": run, "BioSample": "SAMN" + run, "bases": "2000000000",
            "class": "NcbiClass", "order": "NcbiOrder", "rank_derived": level}


def w(tid, res="accepted", fam="WFam", genus="WGen", valid="WGen valid", vid="100", rank="Species", cls="Polychaeta",
      env="marine"):
    return {"TaxID": tid, "worms_resolution": res, "worms_family": fam, "worms_genus": genus, "worms_valid_name": valid,
            "worms_valid_AphiaID": vid, "AphiaID": vid, "worms_rank": rank, "worms_class": cls, "worms_order": "WOrd",
            "worms_environment": env}


TABLE = [row("1", "OldG", "OldG old", run="SRR1"), row("2", "OldG", "OldG syn", run="SRR2"),
         row("3", "Gen", "Gen sp. 1", level="genus", run="SRR3"), row("4", "Gen", "Gen sp. 2", level="genus", run="SRR4")]
WORMS = {"1": w("1"), "2": w("2"), "3": w("3", valid="Gen", vid="9", rank="Genus"), "4": w("4", valid="Gen", vid="9", rank="Genus")}


def test_synonyms_merge_but_genus_level_stay_apart():
    rows = dist.dist_rows(TABLE, WORMS)
    sp = [r for r in rows if r["id_level_derived"] == "species"]
    assert len(sp) == 1 and sp[0]["TaxID"] == "1;2" and sp[0]["species"] == "WGen valid"
    ge = [r for r in rows if r["id_level_derived"] == "genus"]
    assert sorted(r["TaxID"] for r in ge) == ["3", "4"]                      # Genus sp. 1 / 2 不合并
    assert all(r["family"] == "WFam" and r["genus"] == "WGen" for r in ge)   # 但属/科名更新


def test_dist_default_unchanged_without_worms():
    rows = dist.dist_rows(TABLE)
    assert len(rows) == 4 and "class" not in rows[0] and "name_source" not in rows[0]


def test_phylum_mismatch_never_overwrites():
    t = [row("1", "Foo", "Foo bar")]
    for res, src in (("phylum_mismatch", "ncbi_phylum_mismatch"), ("no_match", "ncbi_unmatched"),
                     ("ambiguous", "ncbi_ambiguous"), ("valid_not_found", "ncbi_valid_not_found")):
        out = wormsmap.apply_table(t, {"1": w("1", res=res, fam="Chordfam", genus="X", valid="X y")})[0]
        assert (out["family"], out["genus"], out["species"]) == ("NcbiFam", "Foo", "Foo bar")
        assert out["name_source"] == src and out["_group"] == "" and out["worms_environment"] == ""
    assert wormsmap.apply_table(t, {})[0]["name_source"] == "ncbi_unmatched"


def test_sources_and_original_names_kept():
    out = wormsmap.apply_table([row("1", "OldG", "OldG old")], {"1": w("1", res="synonym_resolved")})[0]
    assert out["name_source"] == "worms_synonym" and out["class"] == "Polychaeta" and out["order"] == "WOrd"
    assert (out["ncbi_family"], out["ncbi_genus"], out["ncbi_species"]) == ("NcbiFam", "OldG", "OldG old")
    assert wormsmap.apply_table([row("1", "OldG", "OldG old")], {"1": w("1")})[0]["name_source"] == "worms"


def test_non_marine_labelled_not_filtered():
    t = [row("1", "A", "A a", run="SRR1"), row("2", "B", "B b", run="SRR2")]
    ws = {"1": w("1", env="freshwater", valid="A a", vid="1"), "2": w("2", env="marine", valid="B b", vid="2")}
    out = result.result_rows(t, None, ws)
    assert len(out) == 2 and {r["worms_environment"] for r in out} == {"freshwater", "marine"}


def test_legacy_worms_tsv_without_new_columns():
    legacy = {"1": {"TaxID": "1", "worms_family": "LF", "worms_genus": "LG", "worms_valid_name": "LG x",
                    "worms_valid_AphiaID": "5", "worms_status": "accepted"}}
    out = wormsmap.apply_table([row("1", "G", "G x")], legacy)[0]
    assert out["family"] == "LF" and out["class"] == "NcbiClass" and out["name_source"] == "worms"
    assert wormsmap.resolution({"worms_note": "phylum_mismatch"}) == "phylum_mismatch"


def test_result_and_brief_default_columns_unchanged():
    assert list(result.result_rows(TABLE)[0]) == result.COLS
    assert list(result.result_rows(TABLE, None, WORMS)[0]) == result.WORMS_COLS
    assert "class" not in brief.brief_rows(TABLE)[0]


def test_worms_build_records_resolution_and_environment():
    rec = {"AphiaID": 1, "status": "unaccepted", "valid_AphiaID": 2, "phylum": "Annelida", "isFreshwater": 1,
           "isMarine": 0, "family": "F", "class": "Polychaeta"}
    assert "freshwater" in worms.environment(rec)


def test_build_synonym_and_valid_not_found():
    tax = [{"TaxID": "1", "species": "Old name", "id_level_derived": "species", "phylum": "Annelida", "family": "F"},
           {"TaxID": "2", "species": "Lost name", "id_level_derived": "species", "phylum": "Annelida", "family": "F"}]
    syn = {"AphiaID": 1, "status": "unaccepted", "valid_name": "New name", "valid_AphiaID": 9, "phylum": "Annelida",
           "family": "OldF"}
    val = {"AphiaID": 9, "status": "accepted", "valid_name": "New name", "valid_AphiaID": 9, "phylum": "Annelida",
           "family": "NewF", "genus": "New", "class": "Polychaeta", "order": "Phyllodocida", "rank": "Species"}
    lost = dict(syn, AphiaID=2, valid_name="Gone")
    rows, _ = worms.build(tax, {"Old name": [syn], "Lost name": [lost]}, {"New name": [val]})
    assert rows[0]["worms_resolution"] == "synonym_resolved" and rows[0]["worms_family"] == "NewF"
    assert rows[0]["worms_class"] == "Polychaeta"
    assert rows[1]["worms_resolution"] == "valid_not_found"


def test_inventory_runs_worms_before_table(project, monkeypatch):
    from conftest import TAXON

    from organise_sra.cli import main as cli
    seen = []
    monkeypatch.setattr(pipeline, "run_step", lambda name, ns, out, argv=(): seen.append(name) or 0)
    assert cli.main(["inventory", "--name", TAXON, "--runinfo-file", "x.csv", "--worms"]) == 0
    assert seen == ["runinfo", "annotate", "taxonomy", "worms", "table", "select", "brief", "dist"]
