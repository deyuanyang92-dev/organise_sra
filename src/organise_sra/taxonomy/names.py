"""名称级别判定 (L2, 纯函数): 从 classify 剪出, 使 taxonomy.worms 不必反向依赖 catalog."""
import re


def val(r, name):
    v = r.get(name)
    return "" if v is None else str(v)


_v = val
_QUAL = [("sp.", re.compile(r"(?:^|\s)sp(?:\.|\s|$)")), ("cf.", re.compile(r"(?:^|\s)cf(?:\.|\s|$)")),
         ("aff.", re.compile(r"(?:^|\s)aff(?:\.|\s|$)"))]
SPECIES_RANKS = {"species", "subspecies", "varietas", "forma", "strain", "isolate"}


def id_level(row):
    """-> (id_level_derived, id_qualifier_derived). 级别: species / genus / family / higher;
    名称带 sp. 的只算到属 (NCBI 常把 'Genus sp. XYZ' 标成 species 级), cf./aff. 仍算种并标出限定词.
    NCBI 原名与原阶元列不改."""
    name = _v(row, "ScientificName") or _v(row, "species")     # taxonomy.tsv 没有 ScientificName 列, 种列即名称
    qual = next((q for q, rx in _QUAL if rx.search(name)), "")
    species, genus, family = _v(row, "species"), _v(row, "genus"), _v(row, "family")
    rank = _v(row, "rank_derived")
    if species and (rank in SPECIES_RANKS or not rank) and qual != "sp.":
        return "species", qual
    if genus:
        return "genus", qual
    if family:
        return "family", qual
    return "higher", qual
