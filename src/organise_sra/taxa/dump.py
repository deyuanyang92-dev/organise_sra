"""NCBI taxdump -> SQLite 索引. 只读 nodes.dmp names.dmp merged.dmp delnodes.dmp (目录或 taxdump.tar.gz, 不解压).

位置 (优先级): --taxdump 参数 > $ORGANISE_SRA_TAXDUMP > $TAXONKIT_DB > 工具自己维护的副本
(<缓存目录>/taxdump/taxdump.sqlite, 由 `organise-sra taxa update-taxdump` 下载并建索引). 不会去猜别处的 taxdump.
用户给的 taxdump 索引放在 <缓存目录>/taxdump/user-<路径哈希>.sqlite, 源文件的大小或修改时间变了就重建.
索引一律先写 .tmp 再 os.replace, 中途失败不留半个文件.
"""
import hashlib
import os
import sqlite3
import sys
import tarfile
import urllib.request
from pathlib import Path

from ..core.exceptions import DataError
from . import cache_dir

TAXDUMP_URL = "https://ftp.ncbi.nlm.nih.gov/pub/taxonomy/taxdump.tar.gz"
NEEDED = ("nodes.dmp", "names.dmp", "merged.dmp", "delnodes.dmp")
ENV_VARS = ("ORGANISE_SRA_TAXDUMP", "TAXONKIT_DB")
MAX_MERGE_DEPTH = 50
_BATCH = 50000


def tool_index():
    return cache_dir() / "taxdump" / "taxdump.sqlite"


def _fields(line):
    """dmp 行 'a\t|\tb\t|\t' 末尾是 '\t|' -> 字段列表."""
    s = line.rstrip("\n")
    if s.endswith("\t|"):
        s = s[:-2]
    return s.split("\t|\t")


def _members(src):
    """-> 迭代 (文件名, 文本行迭代器); 调用方须读完一个再取下一个 (tar 为流式读取)."""
    src = Path(src)
    if src.is_dir():
        missing = [n for n in NEEDED if not (src / n).exists()]
        if missing:
            raise DataError(f"taxdump 目录 {src} 缺少 {' '.join(missing)}")
        for n in NEEDED:
            with open(src / n, encoding="utf-8") as f:
                yield n, f
        return
    with tarfile.open(src, "r|gz") as tf:
        for m in tf:
            base = os.path.basename(m.name)
            if m.isfile() and base in NEEDED:
                yield base, (ln.decode("utf-8") for ln in tf.extractfile(m))


def source_signature(src):
    src = Path(src)
    files = [src / n for n in NEEDED] if src.is_dir() else [src]
    return "|".join(f"{p.name}:{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in files if p.exists())


def _chunks(it, n=_BATCH):
    buf = []
    for x in it:
        buf.append(x)
        if len(buf) >= n:
            yield buf
            buf = []
    if buf:
        yield buf


def build_index(src, dest, note=""):
    """src (目录或 tar.gz) -> dest SQLite. 先写 dest.tmp, 成功后原子替换. 缺任一 dmp 文件抛 DataError."""
    src, dest = Path(src), Path(dest)
    if not src.exists():
        raise DataError(f"找不到 taxdump: {src}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(tmp)
    try:
        con.execute("PRAGMA journal_mode=OFF")
        con.execute("PRAGMA synchronous=OFF")
        con.executescript("""
            CREATE TABLE nodes (taxid INTEGER PRIMARY KEY, parent INTEGER, rank TEXT, gc INTEGER, mgc INTEGER);
            CREATE TABLE names (taxid INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE merged (old INTEGER PRIMARY KEY, new INTEGER);
            CREATE TABLE deleted (taxid INTEGER PRIMARY KEY);
            CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);""")
        seen = set()
        for name, lines in _members(src):
            seen.add(name)
            if name == "nodes.dmp":
                gen = ((int(f[0]), int(f[1]), f[2], int(f[6] or 0), int(f[8] or 0)) for f in map(_fields, lines))
                sql = "INSERT OR REPLACE INTO nodes VALUES (?,?,?,?,?)"
            elif name == "names.dmp":
                gen = ((int(f[0]), f[1]) for f in map(_fields, lines) if f[3] == "scientific name")
                sql = "INSERT OR REPLACE INTO names VALUES (?,?)"
            elif name == "merged.dmp":
                gen = ((int(f[0]), int(f[1])) for f in map(_fields, lines))
                sql = "INSERT OR REPLACE INTO merged VALUES (?,?)"
            else:
                gen = ((int(f[0]),) for f in map(_fields, lines) if f[0].strip())
                sql = "INSERT OR REPLACE INTO deleted VALUES (?)"
            for part in _chunks(gen):
                con.executemany(sql, part)
        if seen != set(NEEDED):
            raise DataError(f"{src} 里缺少 {' '.join(sorted(set(NEEDED) - seen))}, 不是完整的 taxdump")
        sig = source_signature(src) if src.exists() else ""
        con.executemany("INSERT INTO meta VALUES (?,?)", [("source", str(src)), ("signature", sig),
                                                         ("note", note), ("nodes", str(con.execute(
                                                             "SELECT COUNT(*) FROM nodes").fetchone()[0]))])
        con.commit()
        con.close()
        os.replace(tmp, dest)
    except BaseException:
        con.close()
        tmp.unlink(missing_ok=True)
        raise
    return dest


def user_index(src):
    """用户给的 taxdump -> 索引路径; 没有或已过期就先建 (首次约几十秒)."""
    src = Path(src).expanduser().resolve()
    if not src.exists():
        raise DataError(f"找不到 taxdump: {src}")
    dest = cache_dir() / "taxdump" / f"user-{hashlib.sha1(str(src).encode()).hexdigest()[:12]}.sqlite"
    if dest.exists():
        try:
            con = sqlite3.connect(dest)
            row = con.execute("SELECT v FROM meta WHERE k='signature'").fetchone()
            con.close()
            if row and row[0] == source_signature(src):
                return dest
        except sqlite3.Error:
            pass
    print(f"[taxa] 为 {src} 建 SQLite 索引 (只在首次或 taxdump 更新后, 约 1 分钟) -> {dest}", file=sys.stderr)
    return build_index(src, dest, note="user")


def locate(explicit=None):
    """-> 索引路径或 None. 显式给的路径 (参数/环境变量) 不存在时报错, 不静默忽略."""
    p = explicit or next((os.environ[v] for v in ENV_VARS if os.environ.get(v)), None)
    if p:
        return user_index(p)
    t = tool_index()
    return t if t.exists() else None


def _download(url, dest):
    with urllib.request.urlopen(url, timeout=120) as r, open(dest, "wb") as f:
        while True:
            b = r.read(1 << 20)
            if not b:
                break
            f.write(b)


def update_taxdump(url=TAXDUMP_URL, download=_download):
    """下载官方最新 taxdump (校验 .md5) 到缓存目录, 重建工具维护的 SQLite 索引, 删掉 tar. -> 索引路径."""
    import re
    d = cache_dir() / "taxdump"
    d.mkdir(parents=True, exist_ok=True)
    tar, md5f = d / "taxdump.tar.gz.tmp", d / "taxdump.tar.gz.md5.tmp"
    try:
        download(url, tar)
        download(url + ".md5", md5f)
        want = re.match(r"\s*([0-9a-fA-F]{32})", md5f.read_text(encoding="ascii", errors="replace"))
        h = hashlib.md5()
        with open(tar, "rb") as f:
            for b in iter(lambda: f.read(1 << 22), b""):
                h.update(b)
        if not want or want.group(1).lower() != h.hexdigest():
            raise DataError("taxdump.tar.gz 的 md5 与官方 .md5 不符, 已放弃 (网络中断或文件损坏)")
        return build_index(tar, tool_index(), note="official")
    finally:
        tar.unlink(missing_ok=True)
        md5f.unlink(missing_ok=True)


class TaxdumpDB:
    """只读查询. resolve() 沿 merged 链走到现存节点 (防环), 区分 deleted 与 not_found."""

    def __init__(self, path):
        self.path = Path(path)
        self.con = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)
        self._nodes, self._names = {}, {}

    def meta(self, k):
        r = self.con.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return r[0] if r else ""

    def node(self, tid):
        if tid not in self._nodes:
            self._nodes[tid] = self.con.execute("SELECT parent, rank, gc, mgc FROM nodes WHERE taxid=?",
                                                (tid,)).fetchone()
        return self._nodes[tid]

    def name(self, tid):
        if tid not in self._names:
            r = self.con.execute("SELECT name FROM names WHERE taxid=?", (tid,)).fetchone()
            self._names[tid] = r[0] if r else ""
        return self._names[tid]

    def _one(self, sql, tid):
        r = self.con.execute(sql, (tid,)).fetchone()
        return r[0] if r else None

    def resolve(self, taxid):
        """-> (现存 taxid 或 None, 'ok'|'deleted'|'not_found', 说明). 说明为空表示没发生合并."""
        try:
            cur = int(str(taxid).strip())
        except ValueError:
            return None, "not_found", ""
        chain = [cur]
        while True:
            if self.node(cur):
                return cur, "ok", ("merged " + "->".join(map(str, chain))) if len(chain) > 1 else ""
            new = self._one("SELECT new FROM merged WHERE old=?", cur)
            if new is not None:
                if new in chain or len(chain) > MAX_MERGE_DEPTH:
                    return None, "not_found", "merged 链成环: " + "->".join(map(str, chain + [new]))
                chain.append(new)
                cur = new
                continue
            note = ("merged " + "->".join(map(str, chain))) if len(chain) > 1 else ""
            if self._one("SELECT 1 FROM deleted WHERE taxid=?", cur):
                return None, "deleted", note
            return None, "not_found", note

    def lineage(self, tid):
        """现存节点 -> {name, rank, genetic_code, mito_genetic_code, lineage {domain…species}} (沿 parent 到根, 防环)."""
        from ..ncbi.parse import LINEAGE_RANKS, canon_rank
        parent, rank, gc, mgc = self.node(tid)
        lin, cur, seen = {}, tid, set()
        while cur is not None and cur not in seen:
            seen.add(cur)
            p, r, _, _ = self.node(cur) or (None, "", 0, 0)
            r = canon_rank(r)
            if r in LINEAGE_RANKS and r not in lin:
                lin[r] = self.name(cur)
            cur = None if p == cur else p
        return {"name": self.name(tid), "rank": rank, "lineage": lin,
                "genetic_code": str(gc), "mito_genetic_code": str(mgc)}
