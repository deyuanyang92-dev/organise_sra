"""NCBI 查询结果的本地缓存 (SQLite, <缓存目录>/taxa.sqlite). 旧的 taxonomy.tsv 缓存已弃用, 不导入.

lineage(taxid, data JSON, fetched 日期) 与 aka(old, new, fetched, 已合并的旧号 -> 新号). 超过 CACHE_DAYS 的条目视为不存在.
库打不开或写失败时静默降级为无缓存 (缓存只是加速).
"""
import datetime
import json
import sqlite3

from . import cache_dir

CACHE_DAYS = 90


class Cache:
    def __init__(self, path=None):
        self.con = None
        try:
            p = path or cache_dir() / "taxa.sqlite"
            p.parent.mkdir(parents=True, exist_ok=True)
            self.con = sqlite3.connect(p, timeout=30)
            self.con.executescript("""
                CREATE TABLE IF NOT EXISTS lineage (taxid TEXT PRIMARY KEY, data TEXT, fetched TEXT);
                CREATE TABLE IF NOT EXISTS aka (old TEXT PRIMARY KEY, new TEXT, fetched TEXT);""")
        except (sqlite3.Error, OSError):
            self.con = None

    def _old(self):
        return (datetime.date.today() - datetime.timedelta(days=CACHE_DAYS)).isoformat()

    def get(self, taxid):
        """-> (记录 dict, 实际 TaxID) 或 None; taxid 是已合并的旧号时返回新号的记录."""
        if self.con is None:
            return None
        try:
            new = taxid
            r = self.con.execute("SELECT new FROM aka WHERE old=? AND fetched>=?", (taxid, self._old())).fetchone()
            if r:
                new = r[0]
            r = self.con.execute("SELECT data FROM lineage WHERE taxid=? AND fetched>=?", (new, self._old())).fetchone()
            return (json.loads(r[0]), new) if r else None
        except (sqlite3.Error, ValueError):
            return None

    def put(self, taxid, data, akas=()):
        if self.con is None:
            return
        today = datetime.date.today().isoformat()
        try:
            with self.con:
                self.con.execute("INSERT OR REPLACE INTO lineage VALUES (?,?,?)",
                                 (taxid, json.dumps(data, ensure_ascii=False), today))
                self.con.executemany("INSERT OR REPLACE INTO aka VALUES (?,?,?)", [(a, taxid, today) for a in akas])
        except sqlite3.Error:
            pass
