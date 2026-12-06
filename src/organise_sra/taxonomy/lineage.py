"""Resolver: TaxID 列表 -> 完整阶元记录. 三级回退 (--taxonomy-source auto): 本地 taxdump -> 缓存 -> NCBI efetch.

  auto    taxdump (有就用) -> 缓存 -> NCBI;  local 只用 taxdump, 缺的不联网;  remote 缓存 -> NCBI, 不读 taxdump.
记录字段 (全是字符串): TaxID_input TaxID merged_note status ScientificName rank domain kingdom phylum class order family
genus species genetic_code mito_genetic_code lineage_source.
status: ok | deleted (taxdump 的 delnodes.dmp 里) | not_found. NCBI 查不到的号无法区分已删除与不存在, 一律 not_found.
"""
from ..core.exceptions import DataError
from ..ncbi.parse import LINEAGE_RANKS, parse_taxonomy_records
from . import dump
from .cache import Cache

BATCH = 100        # 100 个 TaxID ≈ 0.8 KB, 直连不超 eutils.DIRECT_MAX
MODES = ("auto", "local", "remote")
FIELDS = ["TaxID_input", "TaxID", "merged_note", "status", "ScientificName", "rank", *LINEAGE_RANKS,
          "genetic_code", "mito_genetic_code", "lineage_source"]


def _blank(tid, status, note="", source=""):
    r = dict.fromkeys(FIELDS, "")
    r.update(TaxID_input=tid, status=status, merged_note=note, lineage_source=source)
    return r


def _record(tid, new, data, note, source):
    r = _blank(tid, "ok", note, source)
    r.update(TaxID=str(new), ScientificName=data["name"], rank=data["rank"],
             genetic_code=data["genetic_code"], mito_genetic_code=data["mito_genetic_code"])
    r.update({k: data["lineage"].get(k, "") for k in LINEAGE_RANKS})
    return r


class Resolver:
    def __init__(self, mode="auto", taxdump=None, eutils=None, use_cache=True, cache=None):
        if mode not in MODES:
            raise DataError(f"--taxonomy-source 只能是 {'/'.join(MODES)}")
        self.mode, self.taxdump_arg, self.eu, self.use_cache = mode, taxdump, eutils, use_cache
        self.cache = cache
        self.stats = {"taxdump": 0, "cache": 0, "ncbi": 0, "deleted": 0, "not_found": 0}

    def _db(self):
        if self.mode == "remote":
            return None
        path = dump.locate(self.taxdump_arg)
        if path is None and self.mode == "local":
            raise DataError("--taxonomy-source local 需要 taxdump: 用 --taxdump DIR、环境变量 ORGANISE_SRA_TAXDUMP / "
                            "TAXONKIT_DB, 或先运行 organise-sra taxa update-taxdump")
        return dump.TaxdumpDB(path) if path else None

    def lookup(self, ids):
        """-> {输入 TaxID: 记录}; ids 去重保序, 空串忽略."""
        ids = list(dict.fromkeys(str(x).strip() for x in ids if str(x).strip()))
        out, left = {}, ids
        db = self._db()
        if db is not None:
            left = []
            for tid in ids:
                final, status, note = db.resolve(tid)
                if status == "ok":
                    out[tid] = _record(tid, final, db.lineage(final), note, "taxdump")
                    self.stats["taxdump"] += 1
                elif status == "deleted":
                    out[tid] = _blank(tid, "deleted", note, "taxdump")
                    self.stats["deleted"] += 1
                else:
                    left.append(tid)
        if self.mode == "local":
            for tid in left:
                out[tid] = _blank(tid, "not_found")
                self.stats["not_found"] += 1
            return {t: out[t] for t in ids}
        if self.use_cache and left:
            self.cache = self.cache or Cache()
            rest = []
            for tid in left:
                hit = self.cache.get(tid)
                if hit:
                    data, new = hit
                    out[tid] = _record(tid, new, data, f"merged {tid}->{new}" if new != tid else "", "cache")
                    self.stats["cache"] += 1
                else:
                    rest.append(tid)
            left = rest
        if left:
            self._remote(left, out)
        return {t: out[t] for t in ids}

    def _remote(self, left, out):
        if self.eu is None:
            raise DataError("需要联网查询 NCBI Taxonomy, 但没有可用的 NCBI 连接")
        batches = [left[i:i + BATCH] for i in range(0, len(left), BATCH)]
        for batch, page in zip(batches, self.eu.map_parallel(lambda b: self.eu.efetch_ids("taxonomy", b), batches)):
            by, aka = {}, {}
            for t in parse_taxonomy_records(page):
                by[t["taxid"]] = t
                for a in t["aka"]:
                    aka[a] = t
            for tid in batch:
                t = by.get(tid) or aka.get(tid)
                if t is None:
                    out[tid] = _blank(tid, "not_found")
                    self.stats["not_found"] += 1
                    continue
                out[tid] = _record(tid, t["taxid"], t, f"merged {tid}->{t['taxid']}" if t["taxid"] != tid else "",
                                   "ncbi")
                self.stats["ncbi"] += 1
            if self.use_cache:
                self.cache = self.cache or Cache()
                for t in by.values():
                    self.cache.put(t["taxid"], t, t["aka"])
