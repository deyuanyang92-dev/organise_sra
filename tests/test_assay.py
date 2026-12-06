"""spatial_RNA / methylation / RAD-seq 判别 (typedict.json spatial_rna / methylation / rad_seq), 字典驱动."""
import pytest

from organise_sra.catalog import typedict
from organise_sra.catalog.classify import add_assay_type, assay_type, rna_type


def r(**kw):
    return {"LibraryStrategy": "WGS", "LibrarySource": "GENOMIC", "LibrarySelection": "RANDOM", "Platform": "ILLUMINA", **kw}


def rn(**kw):
    return {"LibraryStrategy": "RNA-Seq", "LibrarySource": "TRANSCRIPTOMIC", "Platform": "ILLUMINA", **kw}


@pytest.mark.parametrize("row,want", [
    (rn(study_title="10x Genomics Visium spatial gene expression"), "spatial_RNA"),   # 先于 single_cell 的 10x 规则
    (rn(design_description="Stereo-seq of embryo"), "spatial_RNA"),
    (rn(experiment_title="Spatially resolved transcriptomics"), "spatial_RNA"),
    (rn(study_abstract="Slide-seqV2 and Xenium"), "spatial_RNA"),
    (rn(study_title="single-cell atlas"), "scRNA"),
    (rn(study_title="spatial patterns of gene use"), "bulk_RNA"),                    # 无 transcriptome / RNA-seq
    (rn(study_title="Visium and 10x Genomics single cell", LibrarySource="TRANSCRIPTOMIC SINGLE CELL"), "spatial_RNA"),
    (rn(Platform="PACBIO_SMRT"), "long_RNA"),
    (r(study_title="Visium"), "non_RNA"),                                            # 只对 RNA 策略
])
def test_spatial(row, want):
    assert rna_type(row)[0] == want


@pytest.mark.parametrize("row,want,why", [
    (r(LibraryStrategy="Bisulfite-Seq"), "methylation", "LibraryStrategy"),
    (r(LibraryStrategy="MeDIP-Seq", LibrarySource="OTHER"), "methylation", "LibraryStrategy"),
    (r(experiment_title="WGBS of liver"), "methylation", "text:experiment_title"),
    (r(LibraryStrategy="OTHER", design_description="RRBS library"), "methylation", "text:design_description"),
    (r(LibraryStrategy="RNA-Seq", LibrarySource="TRANSCRIPTOMIC", study_title="m6A methylome MeRIP"), "", None),
    (r(LibrarySource="TRANSCRIPTOMIC", study_title="methylome"), "", None),
    (r(LibraryStrategy="AMPLICON", study_title="methylome"), "", None),            # 文本规则不含 AMPLICON
    (r(LibraryStrategy="RAD-Seq"), "RAD-seq", "LibraryStrategy"),
    (r(study_title="ddRADseq of populations"), "RAD-seq", "text:study_title"),
    (r(design_description="Genotyping-by-sequencing, ApeKI"), "RAD-seq", "text:design_description"),
    (r(experiment_title="2b-RAD"), "RAD-seq", "text:experiment_title"),
    (r(LibrarySelection="Restriction Digest"), "RAD-seq", "LibrarySelection"),
    (r(LibraryStrategy="OTHER", LibrarySelection="Reduced Representation"), "RAD-seq", "LibrarySelection"),
    (r(LibraryStrategy="AMPLICON", LibrarySelection="Restriction Digest"), "", None),   # 不覆盖 AMPLICON
    (r(LibraryStrategy="Hi-C", LibrarySelection="Restriction Digest"), "", None),       # Hi-C 不被误判
    (r(LibraryStrategy="Bisulfite-Seq", LibrarySelection="Reduced Representation"), "methylation", "LibraryStrategy"),   # RRBS
    (r(LibraryStrategy="WGS", LibrarySelection="Reduced Representation", study_title="RRBS"), "methylation", "text"),
    (r(LibraryStrategy="ATAC-seq", study_title="gbs"), "", None),
    (r(LibrarySource="TRANSCRIPTOMIC", LibraryStrategy="OTHER", study_title="RAD-seq"), "", None),   # 须 GENOMIC
    (r(study_title="a gbsx protein"), "", None),                                       # \b 词边界
    (r(), "", None),
])
def test_assay(row, want, why):
    t, rule = assay_type(row)
    assert t == want, rule
    if why:
        assert why in rule


def test_override_and_validate(tmp_path):
    row = r(study_title="Nextera tagmentation")
    assert add_assay_type([row])[0]["assay_type_derived"] == ""
    td = typedict.merge(typedict.load(), {"rad_seq": {"patterns": ["nextera"]}})
    assert add_assay_type([row], td)[0]["assay_type_derived"] == "RAD-seq"
    p = tmp_path / "d.json"
    p.write_text('{"methylation": {"patterns": ["("], "foo": 1}, "presets": {"x": {"assay_type_derived": ["bad"]}}}')
    with pytest.raises(typedict.UsageError) as e:
        typedict.load(str(p))
    assert "正则无效" in str(e.value) and "未知键" in str(e.value) and "assay_type_derived" in str(e.value)


def test_presets():
    td = typedict.load()
    rows = add_assay_type([r(LibraryStrategy="RAD-Seq"), r(LibraryStrategy="Bisulfite-Seq"), r()])
    assert [bool(typedict.matcher(typedict.resolve_presets("rad-seq", td))(x)) for x in rows] == [True, False, False]
    assert [bool(typedict.matcher(typedict.resolve_presets("methylation", td))(x)) for x in rows] == [False, True, False]
    sp = add_assay_type([r()])  # noqa: F841
    from organise_sra.catalog.classify import add_rna_type
    rr = add_rna_type([rn(study_title="Visium"), rn(study_title="single cell"), rn()])
    rr = [{**x, "platform_type_derived": "short"} for x in rr]
    got = lambda n: [bool(typedict.matcher(typedict.resolve_presets(n, td))(x)) for x in rr]  # noqa: E731
    assert got("spatial-rna") == [True, False, False]
    assert got("sc-rna") == [False, True, False]
    assert got("short-rna") == [False, False, True]          # short-rna 排除 spatial_RNA
    assert typedict.needs_assay_type(typedict.resolve_presets("rad-seq,methylation", td))
    assert not typedict.needs_assay_type(typedict.resolve_presets("hifi", td))
    assert typedict.needs_rna_type(typedict.resolve_presets("spatial-rna", td))


def test_dist_type():
    from organise_sra.curate.reports.dist import dist_order, dist_type
    assert dist_type({"category_derived": "shallow_WGS", "assay_type_derived": "RAD-seq"}) == "RAD-seq"
    assert dist_type({"category_derived": "Bisulfite-Seq", "assay_type_derived": "methylation"}) == "methylation"
    assert dist_type({"category_derived": "RNA-Seq", "rna_type_derived": "spatial_RNA"}) == "spatial_RNA"
    assert dist_type({"category_derived": "RNA-Seq", "rna_type_derived": "bulk_RNA"}) == "bulk_RNA"
    assert dist_order(["methylation", "RAD-seq", "spatial_RNA", "scRNA"])[:2] == ["scRNA", "spatial_RNA"]
