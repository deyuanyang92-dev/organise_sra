"""单细胞判别 (typedict.json single_cell): 级联 source > text > attribute, 词边界, 占位符, 字典覆盖重判."""
import pytest

from organise_sra.catalog import typedict
from organise_sra.catalog.classify import add_rna_type, rna_type
from organise_sra.core.exceptions import UsageError


def r(**kw):
    return {"LibraryStrategy": "RNA-Seq", "LibrarySource": "TRANSCRIPTOMIC", "Platform": "ILLUMINA", **kw}


@pytest.mark.parametrize("row,want,why", [
    (r(LibrarySource="TRANSCRIPTOMIC SINGLE CELL"), "scRNA", "LibrarySource"),
    (r(LibrarySource="TRANSCRIPTOMIC SINGLE CELL", LibraryStrategy="OTHER"), "scRNA", "LibrarySource"),   # 来源不受策略限制
    (r(study_title="Single-cell RNA-sequencing of Platynereis"), "scRNA", "text:study_title"),
    (r(study_abstract="we used single cells and scRNAseq"), "scRNA", "text:study_abstract"),
    (r(experiment_title="Platynereis CEL-Seq reads"), "scRNA", "text:experiment_title"),      # 不给 PRJNA271451 特例
    (r(design_description="library on 10x Genomics Chromium v3"), "scRNA", "text:design_description"),
    (r(design_description="sequenced to 10x coverage"), "bulk_RNA", None),                      # 裸 10x 不算
    (r(design_description="ALFA-SEQ kit (FINDROP, Guangzhou)"), "bulk_RNA", None),            # \b: FINDROP 不含 indrop
    (r(sample_title="SmartSeq3 WT replicate 1", design_description="Smart-seq2"), "bulk_RNA", None),   # SmartSeq 不算
    (r(study_title="single nucleotide polymorphism study"), "bulk_RNA", None),
    (r(study_abstract="hexavalent chromium stress in the polychaete"), "bulk_RNA", None),      # 铬胁迫不是 Chromium 平台
    (r(design_description="small nuclear RNA (snRNA) expression"), "bulk_RNA", None),          # snRNA 不带 seq 不算
    (r(design_description="snRNA-seq of nuclei"), "scRNA", "text:design_description"),
    (r(design_description="Chromium Next GEM Single Cell 3' v3.1"), "scRNA", "text:design_description"),
    (r(design_description="Chromium Controller run"), "scRNA", "text:design_description"),
    (r(**{"single cell well quality": "OK"}), "scRNA", "attribute:single cell well quality=OK"),
    (r(**{"inferred cell type": "neuron"}), "scRNA", "attribute:inferred cell type=neuron"),
    (r(**{"inferred cell type": "Not applicable"}), "bulk_RNA", None),
    (r(**{"single cell well quality": "missing"}), "bulk_RNA", None),
    (r(**{"cell type": "HeLa"}), "bulk_RNA", None),                                           # 通用 cell type 不用
    (r(Platform="PACBIO_SMRT"), "long_RNA", None),
    (r(LibraryStrategy="WGS", study_title="single-cell"), "non_RNA", None),                    # 文本规则只对 RNA 策略
])
def test_rna_type(row, want, why):
    t, rule = rna_type(row)
    assert t == want, rule
    if why:
        assert why in rule


def test_override_rejudges_even_with_cached_column():
    row = r(study_title="Smart-seq2 libraries", rna_type_derived="scRNA")        # 旧缓存列不被复用
    assert add_rna_type([row])[0]["rna_type_derived"] == "bulk_RNA"
    td = typedict.merge(typedict.load(), {"single_cell": {"patterns": ["\\bsmart-?seq\\d?\\b"]}})
    assert add_rna_type([row], td)[0]["rna_type_derived"] == "scRNA"


def test_presets_use_rna_type():
    td = typedict.load()
    rows = add_rna_type([r(study_title="single-cell atlas"), r(), r(Platform="OXFORD_NANOPORE")])
    from organise_sra.catalog.classify import classify_runs, load_rules
    rows = [{**x, "platform_type_derived": y["platform_type_derived"]} for x, y in zip(rows, classify_runs(rows, load_rules()))]
    sc = typedict.matcher(typedict.resolve_presets("sc-rna", td))
    sh = typedict.matcher(typedict.resolve_presets("short-rna", td))
    assert [bool(sc(x)) for x in rows] == [True, False, False]
    assert [bool(sh(x)) for x in rows] == [False, True, False]
    assert typedict.needs_rna_type(typedict.resolve_presets("short-rna", td))
    assert not typedict.needs_rna_type(typedict.resolve_presets("hifi", td))


def test_bad_single_cell_dict(tmp_path):
    p = tmp_path / "d.json"
    p.write_text('{"single_cell": {"patterns": ["("], "order": ["x"], "foo": 1}}')
    with pytest.raises(UsageError) as e:
        typedict.load(str(p))
    assert "正则无效" in str(e.value) and "未知步骤" in str(e.value) and "未知键" in str(e.value)


def test_unknown_platform_warns(capsys):
    typedict.with_platform([], "ILLUMINA,ILUMINA", typedict.load())
    err = capsys.readouterr().err
    assert "--platform 'ILUMINA'" in err and "--platform 'ILLUMINA'" not in err


def test_gather_fetches_annotations_only_for_rna_rows():
    from conftest import FIX, fake_eutils

    from organise_sra.acquire import longread
    xml = (FIX / "golden" / "sra_pkg.xml").read_text(encoding="utf-8")
    eu, t = fake_eutils([("efetch", xml)])
    rows = [{"Run": "SRR1", "LibraryStrategy": "WGS", "Platform": "ILLUMINA", "input_bioproject": "P"},
            {"Run": "SRR3", "LibraryStrategy": "RNA-Seq", "Platform": "ILLUMINA", "input_bioproject": "P"}]
    g = longread.gather(eu, rows, None, ("rna",))["P"]
    sent = " ".join(str(x) for x in t.urls) + " ".join(x.decode() for x in t.posts if x)
    assert "SRR3" in sent and "SRR1" not in sent
    assert g[1]["study_title"] != ""        # 假传输对任何 efetch 都回整份 XML, 所以只核请求里的 run 号
    assert "single cell well quality" not in g[1] or g[1]["single cell well quality"] == ""
    assert longread.gather(eu, rows[:1], None, ("rna",))["P"][0]["study_abstract"] == ""   # 无 RNA 行: 不取


def test_long_rna_excludes_scrna():
    from organise_sra.catalog.classify import classify_runs, load_rules
    td = typedict.load()
    rows = add_rna_type([r(Platform="PACBIO_SMRT", study_title="Kinnex single-cell"), r(Platform="OXFORD_NANOPORE")])
    rows = [{**x, "platform_type_derived": y["platform_type_derived"]} for x, y in zip(rows, classify_runs(rows, load_rules()))]
    lg = typedict.matcher(typedict.resolve_presets("long-rna", td))
    sc = typedict.matcher(typedict.resolve_presets("sc-rna", td))
    assert [bool(lg(x)) for x in rows] == [False, True]
    assert [bool(sc(x)) for x in rows] == [True, False]


def test_table_fingerprint_tracks_single_cell_dict(tmp_path):
    import copy

    from organise_sra.catalog.table import fingerprint
    td = typedict.load()
    td2 = copy.deepcopy(td)
    td2["single_cell"]["patterns"].append("foo")
    assert fingerprint(tmp_path, {}, tmp_path, td=td) != fingerprint(tmp_path, {}, tmp_path, td=td2)
    assert fingerprint(tmp_path, {}, tmp_path, td=td) == fingerprint(tmp_path, {}, tmp_path, td=td)


def test_long_rna_triggers_annotation_fetch():
    td = typedict.load()
    assert typedict.needs_rna_type(typedict.resolve_presets("long-rna", td))
