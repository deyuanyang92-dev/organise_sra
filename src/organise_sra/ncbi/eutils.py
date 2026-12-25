"""NCBI E-utilities 的极简 HTTP 客户端 (不依赖 edirect).

- 身份: --email/--api-key 参数 > 环境变量 NCBI_EMAIL / NCBI_API_KEY > ~/.config/organise_sra/ncbi.json; key 不打印.
- 限速: 请求的发起间隔 有 key 0.11 s, 无 key 0.35 s (NCBI 上限 10/3 次每秒); 线程安全, 可并行取页
  (efetch_history / map_parallel: 无 key 3 路, 有 key 8 路; 大页面服务器生成要数秒, 并行收益大).
- 连接: 所有请求共用 core.network 进程代理策略; auto 使用可达的环境代理, 代理不可达时才在本进程降级直连.
  2026-10-28 本机实测: 经 http 代理每次请求
  固定多 ~3.5 s (esearch 直连 0.5 s / 代理 4 s; 4.4 MB efetch 直连 7.5 s / 代理 11 s). 也可 ORGANISE_SRA_PROXY=direct|env.
- 失败: HTTP 错误、HTML 错误页、JSON "error"、XML <ERROR> 都算失败, 指数退避重试, 仍失败抛 EutilsError.
- transport 可注入 (测试用): callable(url) -> str.
"""
import contextvars
import csv
import http.client
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..core import config as cfgmod
from ..core import debug, network, runlog
from ..ncbi.parse import xml_root

BASE = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
ENA_FILEREPORT = ("https://www.ebi.ac.uk/ena/portal/api/filereport?result=read_run"
                  "&fields=run_accession,study_accession&format=tsv&limit=0&accession=")     # limit=0: 不截断 (默认 10 万行)


class EutilsError(RuntimeError):
    pass


class EutilsTransportError(EutilsError):
    """Network, proxy or HTTP failure after all retries; not a per-record error."""


def _fatal_transport_exception(exc):
    """True when a transport failure is global, not possibly record-local.

    HTTP 500 and truncated reads (IncompleteRead) can be caused by one bad
    record in an EFetch batch; let the caller bisect those and isolate the
    record. Service-wide statuses such as 502/503/504 and no-response connection
    failures such as RemoteDisconnected stay fatal so an outage cannot be
    recorded as skipped records or a truncated catalog.
    """
    if isinstance(exc, urllib.error.HTTPError):
        return getattr(exc, "code", 0) != 500
    if isinstance(exc, http.client.HTTPException):
        return not isinstance(exc, http.client.IncompleteRead)
    return True


def _history_session_error(exc):
    """True for a rejected/expired NCBI history session, which no bisection can fix."""
    text = str(exc).lower()
    return ("unable to obtain query" in text or "invalid webenv" in text
            or "webenv parameter" in text)


def _rate_limit_error(exc):
    """True for an NCBI quota/rate-limit rejection; bisection would turn it into skipped records."""
    text = str(exc).lower()
    return ("http error 429" in text or "429 client error" in text
            or "too many requests" in text or "rate limit" in text or "rate-limit" in text)


def _fatal_efetch_error(exc):
    return (isinstance(exc, EutilsTransportError) or _history_session_error(exc)
            or _rate_limit_error(exc))


def _json_file(f):
    try:
        data = json.loads(Path(f).read_text(encoding="utf-8")) if Path(f).is_file() else {}
    except (ValueError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def identity_sources(email=None, api_key=None, config=None):
    """-> {"email": (值或 None, 来源), "api_key": (值或 None, 来源)}. 优先级 (两项各自独立判定):
    命令行参数 > 环境变量 NCBI_EMAIL / NCBI_API_KEY > config.json 的 ncbi 段 (路径 $ORGANISE_SRA_CONFIG 或
    ~/.config/organise_sra/config.json; 该文件顶层的 email / api_key 是旧写法, 同样认) > 旧 ncbi.json
    (config 参数, 默认固定 ~/.config/organise_sra/ncbi.json, 仅作兼容兜底). $ORGANISE_SRA_CONFIG 只指 config.json."""
    cj = cfgmod.path()
    new = _json_file(cj)
    sect = new.get("ncbi") if isinstance(new.get("ncbi"), dict) else {}
    legacy_file = Path(config) if config else Path.home() / ".config" / "organise_sra" / "ncbi.json"
    old = _json_file(legacy_file)
    out = {}
    for k, arg, env in (("email", email, "NCBI_EMAIL"), ("api_key", api_key, "NCBI_API_KEY")):
        cands = [(arg, "命令行参数"), (os.environ.get(env), f"环境变量 {env}"), (sect.get(k), f"{cj} [ncbi]"),
                 (new.get(k), f"{cj} (旧写法, 顶层键)"), (old.get(k), f"{legacy_file} (旧 ncbi.json)")]
        out[k] = next(((v, s) for v, s in cands if v and isinstance(v, str)), (None, "未设"))
    return out


def load_identity(email=None, api_key=None, config=None):
    """-> (email, api_key); 优先级见 identity_sources."""
    s = identity_sources(email, api_key, config)
    return s["email"][0], s["api_key"][0]


def mask_key(key):
    """API key 脱敏: 长 key 留前后各 4 位, 短的全遮."""
    if not key:
        return ""
    return f"{key[:4]}****{key[-4:]}" if len(key) >= 20 else "****"


DIRECT_MAX = 1200      # 批量查询保持短请求; 该常量不再影响代理路径选择.


def connection_mode(want=None):
    """Compatibility helper returning the configured process policy."""
    return want or network.current_policy()


def _urlopen(url, data=None, mode=None):
    with network.open_url(url, data=data, timeout=180) as r:
        return r.read().decode("utf-8", errors="replace")


def _json_error(s, j=None):
    """-> the error reason of an NCBI JSON error body, or None."""
    if j is None:
        try:
            j = json.loads(s)
        except ValueError:
            return None
    if not isinstance(j, dict):
        return None
    if "error" in j:
        return str(j["error"])[:200]
    if isinstance(j.get("esearchresult"), dict) and j["esearchresult"].get("ERROR"):
        return str(j["esearchresult"]["ERROR"])[:200]
    return None


def _error_in(body, expect=None):
    s = body.lstrip()
    if expect == "json":
        try:
            json.loads(s)
        except ValueError:
            return "empty or invalid JSON"
    if expect == "runinfo":
        if "<ERROR>" in s[:3000]:
            return s[s.find("<ERROR>"):][:200]
        if s.startswith("{"):                   # HTTP-200 JSON error body: keep its reason
            reason = _json_error(s)
            if reason:
                return reason
        rows = [r for r in csv.reader(io.StringIO(s.lstrip("\ufeff"))) if r]
        if not rows or rows[0][0] != "Run":
            return "empty or invalid RunInfo page"
        if any(len(r) != len(rows[0]) for r in rows):
            return "truncated RunInfo page"
    if expect == "xml":
        try:
            xml_root(s)
        except Exception as e:  # truncated / empty XML
            return f"invalid XML: {e}"
    if s[:15].upper().startswith("<!DOCTYPE HTML") or s[:5].lower() == "<html":
        return "HTML error page"
    if "<ERROR>" in s[:3000]:
        return s[s.find("<ERROR>"):][:200]
    if s.startswith("{"):
        try:
            j = json.loads(s)
        except ValueError:
            return "invalid JSON"
        return _json_error(s, j)
    return None


class Eutils:
    def __init__(self, email=None, api_key=None, transport=None, retries=5, sleep=time.sleep, workers=None):
        self.email, self.api_key = email, api_key
        self.transport = transport or _urlopen
        self.retries, self.sleep = retries, sleep
        self.gap = 0.11 if api_key else 0.35
        self.workers = workers or (8 if api_key else 3)
        self._lock, self._next = threading.Lock(), 0.0
        self.skipped = []                       # efetch_history 跳过: (db, retstart)

    def _wait(self):
        """按发起时间限速 (线程安全): 每个请求至少间隔 gap 秒发出."""
        with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next - now)
            self._next = max(now, self._next) + self.gap
        if delay:
            self.sleep(delay)

    def map_parallel(self, fn, items):
        """并行执行 fn(item), 结果保持输入顺序; 每个请求仍经 _wait 限速."""
        items = list(items)
        if len(items) <= 1 or self.workers <= 1:
            return [fn(x) for x in items]
        with ThreadPoolExecutor(max_workers=min(self.workers, len(items))) as ex:
            ctxs = [contextvars.copy_context() for _ in items]       # 每个任务一份上下文: 日志实例随之带入线程
            return list(ex.map(lambda c_x: c_x[0].run(fn, c_x[1]), zip(ctxs, items)))

    def get(self, endpoint, params, expect=None, retries=None):
        retries = self.retries if retries is None else retries
        p = {k: v for k, v in params.items() if v not in (None, "")}
        p["tool"] = "organise_sra"
        if self.email:
            p["email"] = self.email
        if self.api_key:
            p["api_key"] = self.api_key
        query = urllib.parse.urlencode(p)
        # 长检索式 (如 200 个 accession OR) 用 POST, 否则 HTTP 414
        url, data = (BASE + endpoint, query.encode()) if len(query) > 1500 else (BASE + endpoint + "?" + query, None)
        last, last_fatal = None, False
        for i in range(retries):
            self._wait()
            start = time.monotonic()
            debug.trace(f"NCBI {'POST' if data else 'GET'} {url} attempt={i + 1}/{retries}")
            try:
                if self.transport is _urlopen:
                    body = _urlopen(url, data)
                else:
                    body = self.transport(url, data) if data else self.transport(url)
                err = _error_in(body, expect)
                debug.trace(f"NCBI {endpoint} attempt={i + 1} elapsed={time.monotonic() - start:.3f}s "
                            f"bytes={len(body)} error={err}")
                runlog.request("NCBI", endpoint, p, len(body), err, i + 1)
                if err is None:
                    return body
                last, last_fatal = err, False
            except Exception as e:  # network / HTTP status
                debug.trace_exception(f"NCBI {endpoint} attempt={i + 1} elapsed={time.monotonic() - start:.3f}s")
                last, last_fatal = f"{type(e).__name__}: {e}", _fatal_transport_exception(e)
                runlog.request("NCBI", endpoint, p, None, last, i + 1)
            if i < retries - 1:
                debug.trace(f"NCBI {endpoint} retry delay={2 ** i}s")
                self.sleep(2 ** i)
        cls = EutilsTransportError if last_fatal else EutilsError
        raise cls(f"{endpoint} 失败 {retries} 次: {last}")

    def ena_text(self, url, what, tries=3):
        """GET 一个 ENA portal 网址, 返回文本; 失败重试 tries 次后抛 EutilsError. what 只用于日志与报错."""
        last = None
        for i in range(tries):
            try:
                body = _urlopen(url) if self.transport is _urlopen else self.transport(url)
                break
            except Exception as e:
                last = f"{type(e).__name__}: {e}"
                runlog.request("ENA", "portal", {"what": what}, None, last, i + 1)
                self.sleep(1 + i)
        else:
            raise EutilsError(f"ENA 查询 {what} 失败: {last}")
        runlog.request("ENA", "portal", {"what": what}, len(body), None, 1)
        return body

    def ena_runs(self, acc):
        """ENA portal filereport: 项目/研究号 -> run 号列表 (NCBI 查不到时的兜底); 失败重试 3 次后抛 EutilsError."""
        body = self.ena_text(ENA_FILEREPORT + urllib.parse.quote(acc), acc)
        runs = [x.split("\t")[0].strip() for x in body.splitlines()[1:]]
        return list(dict.fromkeys(x for x in runs if re.match(r"^[SED]RR\d+$", x)))

    def esearch(self, db, term, retmax=0):
        body = self.get("esearch.fcgi", {"db": db, "term": term, "usehistory": "y",
                                         "retmax": retmax, "retmode": "json"}, expect="json")
        r = json.loads(body)["esearchresult"]
        return {"count": int(r.get("count", 0)), "webenv": r.get("webenv", ""),
                "query_key": r.get("querykey", ""), "ids": r.get("idlist", [])}

    def esearch_ids(self, db, term, page=10000):
        """-> 全部 UID (不用 history; 每页 10000 个, 约 1 s, 页间并行). 增量更新用来比对新增/删除."""
        def one(start):
            body = self.get("esearch.fcgi", {"db": db, "term": term, "retstart": start, "retmax": page,
                                             "retmode": "json"}, expect="json")
            r = json.loads(body)["esearchresult"]
            return int(r.get("count", 0)), r.get("idlist", [])
        n, ids = one(0)
        for _, more in self.map_parallel(one, range(page, n, page)):
            ids += more
        return list(dict.fromkeys(ids))

    def sra_experiments(self, uids, batch=200):
        """db=sra UID -> Experiment 号 (esummary; 已删除/撤回的 UID 查不到则不在结果中)."""
        out = {}
        for body in self.map_parallel(lambda b: self.get("esummary.fcgi", {"db": "sra", "id": ",".join(b),
                                                                           "retmode": "json"}, expect="json"),
                                      [uids[i:i + batch] for i in range(0, len(uids), batch)]):
            res = json.loads(body).get("result", {})
            for u in res.get("uids", []):
                x = res.get(u, {}).get("expxml", "")
                i = x.find('<Experiment acc="')
                if i >= 0:
                    out[u] = x[i + 17:x.find('"', i + 17)]
        return out

    def sra_history_experiments(self, webenv, query_key, count, batch=200):
        """Same WebEnv/query_key snapshot -> (ordered UIDs, {UID: Experiment}).

        ESummary follows the history snapshot instead of a later independent UID search.
        """
        if count <= 0:
            return [], {}
        def one(start):
            n = min(batch, count - start)
            # ESummary retstart is one-based (the first DocSum is 1), unlike EFetch.
            body = self.get("esummary.fcgi", {"db": "sra", "WebEnv": webenv, "query_key": query_key,
                                             "retstart": start + 1, "retmax": n, "retmode": "json"}, expect="json")
            res = json.loads(body).get("result", {})
            uids = [str(u) for u in res.get("uids", [])]
            exp = {}
            for u in uids:
                x = res.get(u, {}).get("expxml", "")
                i = x.find('<Experiment acc="')
                if i >= 0:
                    exp[u] = x[i + 17:x.find('"', i + 17)]
            return uids, exp
        uids, exp = [], {}
        for page_uids, page_exp in self.map_parallel(one, range(0, count, batch)):
            uids.extend(page_uids)
            exp.update(page_exp)
        return uids, exp

    def _split_efetch(self, db, webenv, query_key, start, end, rettype, retmode, expect):
        """取 [start, end): 仍失败则二分 (每段 2 次重试), 单条失败记入 skipped."""
        length = end - start
        params = {"db": db, "WebEnv": webenv, "query_key": query_key,
                  "retstart": start, "retmax": length, "rettype": rettype, "retmode": retmode}
        try:
            return [self.get("efetch.fcgi", params, expect=expect, retries=2)]
        except EutilsError as exc:
            if _fatal_efetch_error(exc):
                raise
            if length <= 1:
                self.skipped.append((db, start))
                return []
            mid = start + length // 2
            return (self._split_efetch(db, webenv, query_key, start, mid, rettype, retmode, expect) +
                    self._split_efetch(db, webenv, query_key, mid, end, rettype, retmode, expect))

    def efetch_history(self, db, webenv, query_key, count, rettype="", retmode="xml", page=500):
        """-> 各页响应列表 (按 retstart 顺序), 页间并行; 服务器无法返回的单条记录跳过并记入 skipped."""
        expect = "xml" if retmode == "xml" else "runinfo" if rettype == "runinfo" else None
        if count <= 0:
            return []

        def one(start):
            params = {"db": db, "WebEnv": webenv, "query_key": query_key,
                      "retstart": start, "retmax": page, "rettype": rettype, "retmode": retmode}
            try:
                return [self.get("efetch.fcgi", params, expect=expect, retries=self.retries)]
            except EutilsError as exc:
                if _fatal_efetch_error(exc):
                    raise
                end = min(start + page, count)
                if end - start <= 1:
                    if start < count:
                        self.skipped.append((db, start))
                    return []
                return self._split_efetch(db, webenv, query_key, start, end, rettype, retmode, expect)

        before_skipped = len(self.skipped)
        parts = self.map_parallel(one, range(0, count, page))
        bodies = [body for part in parts for body in part]
        if not bodies and len(self.skipped) > before_skipped:
            skipped_n = len(self.skipped) - before_skipped
            del self.skipped[before_skipped:]
            raise EutilsError(f"efetch_history 未返回任何记录 ({skipped_n} 条均失败)")
        return bodies

    def efetch_ids(self, db, ids, rettype="", retmode="xml", retries=None):
        """ids 可为 UID; db=sra 时也可直接给 SRR/ERR/DRR 号 (省去 esearch)."""
        return self.get("efetch.fcgi", {"db": db, "id": ",".join(ids), "rettype": rettype, "retmode": retmode},
                        expect="xml" if retmode == "xml" else "runinfo" if rettype == "runinfo" else None,
                        retries=retries)


def resolve_taxid(eu, name):
    """类群名 -> NCBI taxid; 纯数字原样返回; 找不到或多个同名时报错并列出候选."""
    name = name.strip()
    if name.isdigit():
        return name
    r = eu.esearch("taxonomy", f'"{name}"[Scientific Name]', retmax=20)
    if r["count"] == 0:
        raise EutilsError(f"NCBI Taxonomy 未找到类群 {name!r}; 检查拼写或用 --taxid 指定")
    if r["count"] == 1 and len(r["ids"]) == 1:
        return r["ids"][0]
    root = xml_root(eu.efetch_ids("taxonomy", r["ids"]))
    lines = [f"  {t.findtext('TaxId')}  {t.findtext('ScientificName')}  ({t.findtext('Lineage', '')[-80:]})"
             for t in root.findall("Taxon")]
    raise EutilsError(f"类群名 {name!r} 在 NCBI 有 {r['count']} 个同名, 请用 --taxid 指定:\n" + "\n".join(lines))
