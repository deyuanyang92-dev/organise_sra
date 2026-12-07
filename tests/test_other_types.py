"""P3: 非高通量 WGS / GBS / other_RNA / qc_flag_derived."""
import json

import pytest

from organise_sra.catalog import classify, typedict
from organise_sra.curate import selection

R = classify.load_rules()
D = typedict.load()


def run(strategy="WGS", platform="ILLUMINA", src="GENOMIC", gb=1, sel="RANDOM", **kw):
    return dict({"Run": "R", "BioSample": "S", "LibraryStrategy": strategy, "LibrarySource": src, "Platform": platform,
                 "LibrarySelection": sel, "bases": str(int(gb * 1e9))}, **kw)


@pytest.mark.parametrize("strategy", ["WGS", "WGA"])
def test_capillary_wgs_is_other_platform(strategy):
    r = classify.classify_runs([run(strategy, platform="CAPILLARY")], R)[0]
    assert r["category_derived"] == "WGS_other_platform"
    assert r["mt_assembly_derived"] == "na"
    assert "CAPILLARY" in r["category_rule_derived"]


def test_capillary_not_in_wgs_preset_but_in_own_preset():
    rows = [dict(r, **{"platform_type_derived": "other"}) for r in classify.classify_runs([run(platform="CAPILLARY")], R)]
    assert not typedict.matcher(typedict.resolve_presets("wgs", D))(rows[0])
    assert typedict.matcher(typedict.resolve_presets("wgs-other-platform", D))(rows[0])
    assert typedict.matcher(typedict.resolve_presets("WGS_other_platform", D))(rows[0])
    assert selection.type_predicate(["WGS_other_platform"])(rows[0])
    assert not selection.type_predicate(["WGS"])(rows[0])        # 别名 WGS = shallow+deep, 不含


def test_illumina_wgs_unchanged():
    assert classify.classify_runs([run(gb=1)], R)[0]["category_derived"] == "shallow_WGS"


def test_gbs_is_rad_seq():
    assert "GBS" in D["rad_seq"]["strategies"]
    assert classify.assay_type(run("GBS"), D)[0] == "RAD-seq"


def test_other_rna_preset_matches_code_and_select_view():
    assert tuple(D["presets"]["other-rna"]["LibraryStrategy"]) == classify.OTHER_RNA_STRATEGIES
    for s in classify.OTHER_RNA_STRATEGIES:
        r = classify.classify_runs([run(s, src="TRANSCRIPTOMIC")], R)[0]
        assert classify.dist_type(r) == "other_RNA"
        assert selection.type_predicate(["other_RNA"])(r)
        assert not selection.type_predicate(["bulk_RNA"])(r)
        assert not selection.type_predicate(["RNA"])(r)
        assert typedict.matcher(typedict.resolve_presets("other-rna", D))(r)


def test_qc_flag_wgs_transcriptomic_only_flags():
    r = classify.classify_runs([run(src="TRANSCRIPTOMIC", gb=1)], R)[0]
    assert r["qc_flag_derived"] == "WGS_with_TRANSCRIPTOMIC_source"
    assert r["category_derived"] == "shallow_WGS"                 # 不重分类
    assert classify.classify_runs([run()], R)[0]["qc_flag_derived"] == ""
    assert classify.classify_runs([run("RNA-Seq", src="TRANSCRIPTOMIC")], R)[0]["qc_flag_derived"] == ""
    json.dumps(r)
