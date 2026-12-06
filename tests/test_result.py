"""result: TaxID 浮点写法 (11.0) 与 worms.tsv 的 11 要对得上."""
from organise_sra.curate.reports import dist, result


def test_result_norm_taxid():
    table = [{"TaxID": "11.0", "family": "F", "genus": "G", "species": "S", "id_level_derived": "genus",
              "category_derived": "RNA-Seq", "Run": "SRR1", "bases": "2000000000"}]
    worms = {"11": {"worms_family": "Real", "worms_genus": "RealG"}}
    out = result.result_rows(table, None, worms)
    assert out[0]["family"] == "Real" and out[0]["genus"] == "RealG"
    d = dist.dist_rows(table)
    assert d and d[0]["TaxID"] == "11"
