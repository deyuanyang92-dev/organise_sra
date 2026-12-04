"""worms: 用学名到 WoRMS 核对科/属/种 (不按 taxid), 标出与 NCBI 不一致处. 可选步骤, 不在 all 里.

用法: organise-sra worms <Taxon> [--marine-only]
输入: taxonomy.tsv (03 taxonomy)     输出: worms.tsv, worms_unmatched.txt
查询名: 鉴定到种用种名, 只到属用属名, 只到科用科名 (名称带 sp. 的按属查; 不拿 'Genus sp. A123' 去匹配).
接口: WoRMS REST AphiaRecordsByMatchNames (标准库 urllib, 每批 50 个名称, 限速 ~3 次/秒).
多条同名记录 (同名异物): 优先与 NCBI 门一致的 accepted 记录; 仍无法唯一确定的列入 worms_unmatched.txt (理由 ambiguous), 不静默取第一条.
异名: 用有效名再查一次, worms_family/worms_valid_* 取有效名的分类.
worms.tsv 的 family_agree: NCBI 科与 WoRMS 科是否一致 (如 Travisia: NCBI Opheliidae / WoRMS Travisiidae).
"""
import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .classify import id_level
from .paths import add_common, data_dir, summary
from .tsv import read_tsv, write_tsv

URL = "https://www.marinespecies.org/rest/AphiaRecordsByMatchNames"
BATCH = 50
COLS = ["TaxID", "query_name", "query_level", "AphiaID", "worms_status", "worms_valid_name", "worms_valid_AphiaID",
        "worms_order", "worms_family", "worms_genus", "match_type", "ncbi_family", "family_agree"]


def http_get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}),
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
    raise SystemExit(f"WoRMS 请求失败: {err}")


def match_names(names, marine_only=False, fetch=http_get, sleep=time.sleep):
    """-> {name: [record,...]}; 每批 BATCH 个."""
    out = {}
    for i in range(0, len(names), BATCH):
        b = names[i:i + BATCH]
        q = "&".join("scientificnames[]=" + urllib.parse.quote(n) for n in b)
        res = json.loads(fetch(f"{URL}?{q}&marine_only={'true' if marine_only else 'false'}") or "[]")
        for n, recs in zip(b, res):
            out[n] = recs or []
        sleep(0.35)
    return out


def query_name(t):
    lvl, _ = id_level(t)
    name = {"species": t.get("species"), "genus": t.get("genus"), "family": t.get("family")}.get(lvl, "")
    return lvl, name or ""


def pick(recs, phylum):
    """-> (record|None, 理由). 同名异物按 NCBI 门过滤, 再偏好 accepted."""
    if not recs:
        return None, "no_match"
    cand = [r for r in recs if not phylum or r.get("phylum") == phylum] or recs
    if len(cand) > 1:
        acc = [r for r in cand if r.get("status") == "accepted"]
        cand = acc or cand
    if len(cand) > 1 and len({r.get("valid_AphiaID") or r.get("AphiaID") for r in cand}) > 1:
        return None, "ambiguous"
    return cand[0], ""


def build(tax_rows, matches, valid_matches):
    rows, unmatched = [], []
    for t in tax_rows:
        lvl, name = query_name(t)
        base = {"TaxID": t["TaxID"], "query_name": name, "query_level": lvl, "ncbi_family": t.get("family", "")}
        rec, why = pick(matches.get(name, []), t.get("phylum", "")) if name else (None, "no_name")
        if rec is None:
            unmatched.append(f"{t['TaxID']}\t{name}\t{why}")
            rows.append(dict(base, worms_status=why))
            continue
        top = rec
        if rec.get("status") != "accepted" and rec.get("valid_name"):
            v, _ = pick(valid_matches.get(rec["valid_name"], []), t.get("phylum", ""))
            top = v or rec
        fam = top.get("family", "")
        rows.append(dict(base, AphiaID=rec.get("AphiaID", ""), worms_status=rec.get("status", ""),
                         worms_valid_name=rec.get("valid_name", ""), worms_valid_AphiaID=rec.get("valid_AphiaID", ""),
                         worms_order=top.get("order", ""), worms_family=fam, worms_genus=top.get("genus", ""),
                         match_type=rec.get("match_type", ""),
                         family_agree="" if not fam or not t.get("family") else str(fam == t.get("family")).lower()))
    return rows, unmatched


def main(argv, fetch=http_get):
    p = argparse.ArgumentParser()
    add_common(p)
    p.add_argument("--marine-only", action="store_true", help="只匹配海洋种 (默认不限, 淡水/半咸水也查)")
    a, _ = p.parse_known_args(argv)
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
