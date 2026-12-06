"""把 worms.tsv 的校正结果套到 table.tsv 的行上 (brief / dist / result 共用; 都只在 --worms 时调用).

规则 (用户 2026-12-05 定):
- 只有 worms_resolution 为 accepted / synonym_resolved 的 TaxID 才采用 WoRMS 的分类; 其余 (no_match / no_name / ambiguous /
  valid_not_found / phylum_mismatch / worms.tsv 里没有该 TaxID) 一律回退 NCBI 原名, name_source 写明原因.
  phylum_mismatch 是跨门回退得到的记录, 严禁拿来覆盖 NCBI 分类.
- 非海洋条目不过滤: 只在 worms_environment 里标出 (marine / brackish / freshwater / terrestrial, 可多值用 ; 连接).
- 名称被改动时原 NCBI 名保存在 ncbi_family / ncbi_genus / ncbi_species (没改动为空).
- dist 合并键: 只有种及种下 (id_level_derived=species 且 WoRMS 记录阶元为种或以下) 且已采用 WoRMS 的记录, 才按 valid_AphiaID
  合并异名; 只到属/科的记录 (Genus sp. 1 / sp. 2) 永远按各自 TaxID 分行.
"""
from pathlib import Path

from ..core.exceptions import DataError
from ..core.io.tsv import read_tsv
from ..core.paths import name_of
from ..ncbi.parse import norm_taxid

EXTRA_COLS = ["class", "order", "worms_environment", "name_source", "ncbi_family", "ncbi_genus", "ncbi_species"]
UNUSABLE = ("no_match", "no_name", "ambiguous", "valid_not_found", "phylum_mismatch")
SPECIES_OR_BELOW = {"", "species", "subspecies", "variety", "subvariety", "form", "subform", "forma", "infrasubspecies"}


def add_worms_argument(p):
    p.add_argument("--worms", action="store_true",
                   help="用 worms.tsv 的 WoRMS 有效名/分类 (先跑 organise-sra worms); 加 class order worms_environment "
                        "name_source 列, 未匹配/歧义/跨门的记录回退 NCBI 原名")
    p.add_argument("--worms-file", metavar="FILE", help="worms.tsv 的路径 [项目目录/worms.tsv]; 给了即隐含 --worms")


def wants_worms(a):
    return bool(getattr(a, "worms", False) or getattr(a, "worms_file", None))


def load_worms(d, a):
    wf = getattr(a, "worms_file", None)
    f = Path(wf) if wf else d / "worms.tsv"
    if not f.exists():
        if wf:
            raise DataError(f"--worms-file 不存在: {wf}")
        raise DataError("worms.tsv not found; run: organise-sra worms --name " + name_of(a) + " (或 inventory --worms)")
    return {norm_taxid(w["TaxID"]): w for w in read_tsv(f)[1]}


def resolution(w):
    """worms.tsv 一行 -> 解析结果. 兼容没有 worms_resolution 列的旧文件."""
    res = (w.get("worms_resolution") or "").strip()
    if res:
        return res
    if w.get("worms_note") == "phylum_mismatch":
        return "phylum_mismatch"
    st = w.get("worms_status", "")
    return st if st in ("no_match", "no_name", "ambiguous") else "accepted"


def source_of(w):
    if not w:
        return "ncbi_unmatched"
    res = resolution(w)
    if res == "accepted":
        return "worms"
    if res == "synonym_resolved":
        return "worms_synonym"
    return "ncbi_" + {"no_match": "unmatched", "no_name": "unmatched"}.get(res, res)


def apply_row(r, w):
    """table.tsv 一行 + worms.tsv 对应行 (可为 None) -> 覆盖字段 dict (含 EXTRA_COLS 与内部键 _group)."""
    ncbi = {k: r.get(k, "") or "" for k in ("family", "genus", "species")}
    out = dict(ncbi, worms_environment="", ncbi_family="", ncbi_genus="", ncbi_species="", _group="")
    out["class"], out["order"] = r.get("class", "") or "", r.get("order", "") or ""
    src = out["name_source"] = source_of(w)
    if not src.startswith("worms"):
        return out
    level = r.get("id_level_derived", "")
    fam = w.get("worms_family") or ""
    if not fam:                                   # WoRMS 记录没有科: 不拿它改任何名称
        out["name_source"] = "ncbi_unmatched"
        return out
    out["family"] = fam
    out["genus"] = w.get("worms_genus") or ncbi["genus"]
    if level == "species" and w.get("worms_valid_name"):
        out["species"] = w["worms_valid_name"]
    if "worms_class" in w:                        # 旧 worms.tsv 没有 class/order 列: 保留 NCBI 的
        out["class"], out["order"] = w.get("worms_class") or "", w.get("worms_order") or ""
    out["worms_environment"] = w.get("worms_environment", "")
    for k in ("family", "genus", "species"):
        if ncbi[k] and ncbi[k] != out[k]:
            out["ncbi_" + k] = ncbi[k]
    vid = w.get("worms_valid_AphiaID") or w.get("AphiaID")
    if level == "species" and vid and (w.get("worms_rank") or "").lower() in SPECIES_OR_BELOW:
        out["_group"] = "A" + str(vid)
    return out


def apply_table(table, worms):
    """-> 新行列表: 原行 + apply_row 的覆盖字段. worms: {规范 TaxID: worms.tsv 行}."""
    return [{**r, **apply_row(r, worms.get(norm_taxid(r.get("TaxID", ""))))} for r in table]
