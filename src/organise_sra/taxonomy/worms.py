"""worms: 用学名到 WoRMS 核对科/属/种 (不按 taxid), 标出与 NCBI 不一致处. 可选步骤, 不在 inventory 里.

用法: organise-sra worms --name <项目名> [--marine-only]
输入: taxonomy.tsv (03 taxonomy)     输出: worms.tsv, worms_unmatched.txt
查询名: 鉴定到种用种名, 只到属用属名, 只到科用科名 (名称带 sp. 的按属查; 不拿 'Genus sp. A123' 去匹配).
接口: WoRMS REST AphiaRecordsByName/<name>?like=false (标准库 urllib, 逐名称, 3 路并行; 批量接口 MatchNames 实测会挂起故不用).
worms.tsv 的 worms_note: 没有与 NCBI 同门的记录而回退取了其他门的记录时为 phylum_mismatch.
多条同名记录 (同名异物): 优先与 NCBI 门一致的 accepted 记录; 仍无法唯一确定的列入 worms_unmatched.txt (理由 ambiguous), 不静默取第一条.
异名: 用有效名再查一次, worms_family/worms_valid_* 取有效名的分类.
worms.tsv 新增列 (0.8): worms_phylum/class/authority/rank/environment/resolution. worms_resolution 取值: accepted /
synonym_resolved (异名, 已取到有效名记录) / valid_not_found (异名但查不到有效名, 下游不采用) / phylum_mismatch /
no_match / ambiguous / no_name. 属级记录的 WoRMS genus 字段 = 属名本身 (2026-12-05 实测 Polynoe), 科级记录为空; order 可为空 (如 Travisiidae).
worms.tsv 的 family_agree: NCBI 科与 WoRMS 科是否一致 (如 Travisia: NCBI Opheliidae / WoRMS Travisiidae).
"""
import contextvars
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from ..core import network, runlog
from ..core.args import parse_strict
from ..core.exceptions import DataError
from ..core.io.tsv import read_tsv, write_tsv
from ..core.paths import add_common, add_project_dir, data_dir, summary
from .names import id_level

URL = "https://www.marinespecies.org/rest/AphiaRecordsByName"
COLS = ["TaxID", "query_name", "query_level", "AphiaID", "worms_status", "worms_valid_name", "worms_valid_AphiaID",
        "worms_order", "worms_family", "worms_genus", "match_type", "ncbi_family", "family_agree", "worms_note",
        "worms_phylum", "worms_class", "worms_authority", "worms_rank", "worms_environment", "worms_resolution"]
ENV_FLAGS = (("isMarine", "marine"), ("isBrackish", "brackish"), ("isFreshwater", "freshwater"),
             ("isTerrestrial", "terrestrial"))


def environment(rec):
    """WoRMS isMarine/isBrackish/isFreshwater/isTerrestrial -> 'marine;brackish' (全为空/0 时为空串)."""
    return ";".join(label for key, label in ENV_FLAGS if rec.get(key) in (1, True, "1"))


def http_get(url, tries=3):
    for i in range(tries):
        try:
            with network.opener().open(urllib.request.Request(url, headers={"Accept": "application/json"}),
                                        timeout=60) as r:
                body = r.read().decode("utf-8")
                return "[]" if r.status == 204 or not body.strip() else body
        except urllib.error.HTTPError as e:
            if e.code == 204:
                return "[]"
            err = e
        except (urllib.error.URLError, OSError) as e:
            err = e
        time.sleep(2 * (i + 1))
    raise DataError(f"WoRMS 请求失败: {err}")


def match_names(names, marine_only=False, fetch=http_get, sleep=time.sleep):
    """-> {name: [record,...]}. 逐个名称查 AphiaRecordsByName (like=false 精确匹配), 3 路并行.
    不用 AphiaRecordsByMatchNames: 2026-12-04 实测批量接口对 5 个名称 100 s 无响应, 单名接口约 6 s 返回."""
    def one(n):
        body = fetch(f"{URL}/{urllib.parse.quote(n)}?like=false&marine_only={'true' if marine_only else 'false'}") or "[]"
        runlog.request("WoRMS", "AphiaRecordsByName", {"name": n, "marine_only": marine_only}, len(body))
        sleep(0.2)
        return n, json.loads(body) or []
    with ThreadPoolExecutor(max_workers=3) as ex:     # 每个任务一份上下文: run.log 的日志实例随之带入线程
        ctxs = [contextvars.copy_context() for _ in names]
        return dict(ex.map(lambda cn: cn[0].run(one, cn[1]), zip(ctxs, names)))


def query_name(t):
    lvl, _ = id_level(t)
    name = {"species": t.get("species"), "genus": t.get("genus"), "family": t.get("family")}.get(lvl, "")
    return lvl, name or ""


def pick(recs, phylum):
    """-> (record|None, 理由). 同名异物按 NCBI 门过滤, 再偏好 accepted."""
    if not recs:
        return None, "no_match"
    cand = [r for r in recs if not phylum or r.get("phylum") == phylum]
    note = ""
    if not cand:                                    # 没有同门记录: 回退到全部记录, 理由列记 phylum_mismatch
        cand, note = recs, "phylum_mismatch"
    if len(cand) > 1:
        acc = [r for r in cand if r.get("status") == "accepted"]
        cand = acc or cand
    if len(cand) > 1 and len({r.get("valid_AphiaID") or r.get("AphiaID") for r in cand}) > 1:
        return None, "ambiguous"
    return cand[0], note


def build(tax_rows, matches, valid_matches):
    rows, unmatched = [], []
    for t in tax_rows:
        lvl, name = query_name(t)
        base = {"TaxID": t["TaxID"], "query_name": name, "query_level": lvl, "ncbi_family": t.get("family", "")}
        rec, why = pick(matches.get(name, []), t.get("phylum", "")) if name else (None, "no_name")
        if rec is None:
            unmatched.append(f"{t['TaxID']}\t{name}\t{why}")
            rows.append(dict(base, worms_status=why, worms_resolution=why))
            continue
        top, res = rec, "phylum_mismatch" if why == "phylum_mismatch" else "accepted"
        if rec.get("status") != "accepted":
            v = None
            if rec.get("valid_name"):
                v, _ = pick(valid_matches.get(rec["valid_name"], []), t.get("phylum", ""))
            # 异名必须取到有效名记录才算归并; 取不到时不拿异名记录的分类冒充 (下游当未匹配回退 NCBI)
            top = v or rec
            if not v and res == "accepted":
                res = "valid_not_found"
            elif v and res == "accepted":
                res = "synonym_resolved"
        fam = top.get("family") or ""
        rows.append(dict(base, AphiaID=rec.get("AphiaID", ""), worms_status=rec.get("status", ""),
                         worms_valid_name=rec.get("valid_name", ""), worms_valid_AphiaID=rec.get("valid_AphiaID", ""),
                         worms_order=top.get("order") or "", worms_family=fam, worms_genus=top.get("genus") or "",
                         match_type=rec.get("match_type", ""),
                         family_agree="" if not fam or not t.get("family") else str(fam == t.get("family")).lower(),
                         worms_note=why, worms_phylum=top.get("phylum") or "", worms_class=top.get("class") or "",
                         worms_authority=top.get("authority") or "", worms_rank=top.get("rank") or "",
                         worms_environment=environment(top), worms_resolution=res))
    return rows, unmatched


def add_arguments(p):
    add_project_dir(p)
    add_common(p)
    p.add_argument("--marine-only", action="store_true", help="只匹配海洋种 (默认不限, 淡水/半咸水也查)")


def main(argv, fetch=http_get):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "worms"), fetch=fetch)


def run(a, fetch=http_get):
    d = data_dir(a)
    tax = read_tsv(d / "taxonomy.tsv")[1]
    names = sorted({query_name(t)[1] for t in tax} - {""})
    matches = match_names(names, a.marine_only, fetch)
    valid = sorted({r["valid_name"] for t in tax for r in [pick(matches.get(query_name(t)[1], []),
                                                               t.get("phylum", ""))[0] or {}]
                    if r.get("valid_name") and r.get("status") != "accepted"})
    valid_matches = match_names(valid, a.marine_only, fetch) if valid else {}
    rows, unmatched = build(tax, matches, valid_matches)
    write_tsv(d / "worms.tsv", COLS, rows)
    (d / "worms_unmatched.txt").write_text("".join(x + "\n" for x in unmatched), encoding="utf-8")
    diff = [r for r in rows if r.get("family_agree") == "false"]
    summary("worms", [f"{len(rows) - len(unmatched)}/{len(rows)} 个 TaxID 匹配到 WoRMS, 未匹配 {len(unmatched)}",
                      f"科与 NCBI 不一致 {len(diff)} 个", f"-> {d / 'worms.tsv'}"])
    return 0
