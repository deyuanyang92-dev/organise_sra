"""词表登记一致性: select/brief (classify.dist_type 视图) 的每个类型名, download (typedict 谓词视图) 都能解析;
同一批合成 run 上两边选出的集合对照, 已知差异逐条登记 (P4 换引擎时以此为验收基准, 差异必须解释)."""
import pytest

from organise_sra.catalog import classify, typedict
from organise_sra.core.exceptions import UsageError
from organise_sra.curate import selection

D = typedict.load()


def run(name, **kw):
    base = {"Run": name, "category_derived": "", "long_type_derived": "", "rna_type_derived": "", "assay_type_derived": "",
            "platform_type_derived": "short", "LibraryStrategy": "WGS", "LibrarySource": "GENOMIC"}
    return dict(base, **kw)


ROWS = [
    run("shallow_WGS", category_derived="shallow_WGS"),
    run("deep_WGS", category_derived="deep_WGS"),
    run("HiFi", category_derived="long_read_WGS", long_type_derived="HiFi", platform_type_derived="long"),
    run("CLR", category_derived="long_read_WGS", long_type_derived="CLR", platform_type_derived="long"),
    run("PacBio_unknown", category_derived="long_read_WGS", long_type_derived="PacBio_unknown", platform_type_derived="long"),
    run("ONT", category_derived="long_read_WGS", long_type_derived="ONT", platform_type_derived="long"),
    run("bulk_RNA", category_derived="RNA-Seq", LibraryStrategy="RNA-Seq", rna_type_derived="bulk_RNA", LibrarySource="TRANSCRIPTOMIC"),
    run("scRNA", category_derived="RNA-Seq", LibraryStrategy="RNA-Seq", rna_type_derived="scRNA", LibrarySource="TRANSCRIPTOMIC"),
    run("spatial_RNA", category_derived="RNA-Seq", LibraryStrategy="RNA-Seq", rna_type_derived="spatial_RNA", LibrarySource="TRANSCRIPTOMIC"),
    run("long_RNA", category_derived="long_read_RNA", LibraryStrategy="RNA-Seq", rna_type_derived="bulk_RNA",
        platform_type_derived="long", LibrarySource="TRANSCRIPTOMIC"),
    run("Hi-C", category_derived="Hi-C", LibraryStrategy="Hi-C"),
    run("methylation", assay_type_derived="methylation", LibraryStrategy="Bisulfite-Seq"),
    run("RAD-seq", category_derived="RAD-Seq", assay_type_derived="RAD-seq", LibraryStrategy="RAD-Seq"),
    run("AMPLICON", category_derived="AMPLICON", LibraryStrategy="AMPLICON"),
    run("WGS_metagenomic", category_derived="WGS_metagenomic", LibrarySource="METAGENOMIC"),
    run("WGS_other_platform", category_derived="WGS_other_platform", platform_type_derived="other"),
    run("other_RNA", category_derived="EST", LibraryStrategy="EST", LibrarySource="TRANSCRIPTOMIC"),
]
NAMES = classify.DIST_ORDER + list(selection.TYPE_ALIASES)

# 两套词表同名不同义的已知差异 (name -> (select/brief 多出的, download 多出的)); 修复前不得悄悄变化
KNOWN_DIFF = {
    "short-RNA": ({"scRNA", "spatial_RNA"}, set()),    # classify: 常规+单细胞+空间; typedict short-rna: 不含单细胞/空间
}


def table_view(name):
    keep = selection.type_predicate([name])
    return {r["Run"] for r in ROWS if keep(r)}


def typedict_view(name):
    ok = typedict.matcher(typedict.resolve_presets(name, D))
    return {r["Run"] for r in ROWS if ok(r)}


@pytest.mark.parametrize("name", NAMES)
def test_every_table_type_resolves_in_typedict(name):
    typedict.resolve_presets(name, D)


@pytest.mark.parametrize("name", NAMES)
def test_same_selection_on_both_views(name):
    a, b = table_view(name), typedict_view(name)
    extra_a, extra_b = KNOWN_DIFF.get(name, (set(), set()))
    assert (a - b, b - a) == (extra_a, extra_b), f"{name}: select/brief={sorted(a)} download={sorted(b)}"


def test_long_read_means_all_long_genomic_in_both():
    assert set(D["presets"]["long-read"]["long_type_derived"]) == set(classify.LONG_GENOMIC)
    assert table_view("long-read") == {"HiFi", "CLR", "PacBio_unknown", "ONT"}
    assert typedict_view("hifi") == {"HiFi"}


def test_rna_seq_rejected_in_typedict_with_hint():
    with pytest.raises(UsageError, match="bulk_RNA"):
        typedict.resolve_presets("RNA-Seq", D)
    assert typedict.resolve_presets("rna", D)           # 全部转录组仍可


def test_alias_must_point_to_preset():
    bad = typedict.merge(D, {"aliases": {"zzz": "no-such"}})
    with pytest.raises(UsageError, match="no-such"):
        typedict.validate(bad)
