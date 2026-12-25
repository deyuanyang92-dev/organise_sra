"""01 RunInfo: 得到 NCBI SraRunInfo 表 (原列名、原值), 三种输入任选其一.

用法:
  organise-sra inventory --only runinfo --taxon Polynoidae                      # 类群名 -> txid<id>[Organism:exp], 分页取全
  organise-sra inventory --only runinfo --taxon Polynoidae --query 'WGS[Strategy]'   # 追加 Entrez 子句
  organise-sra inventory --only runinfo --runs list.txt                         # SRR/ERR/DRR 列表 (一行一个)
  organise-sra inventory --only runinfo --runs samples.xlsx --column Run        # 任意表格中的一列
  organise-sra inventory --only runinfo --runinfo-file SraRunInfo.csv           # 网页下载的 RunInfo
输出 (--outdir, 默认 ./<name>_sra): runinfo.tsv; state/ 下 manifest.json, sra_uids.txt, runs_new.txt,
      runs_changed.txt, update_history.tsv (每次新增/修改/删除的 run); lists/ 下 runs_not_found.txt (空则不写)
核对: 类群模式下 唯一 Experiment 数 必须 = esearch Count (db=sra 按 experiment 计数).

增量更新 (默认): 同一输出目录已有上次结果时, 只取变化的部分 ——
  类群模式: 列出全部 UID (每 1 万个 ~1 s) 与上次比对得新增/删除, 再查 [MDAT] 修改日期 >= 上次日期-3 天的
  experiment; 只重取这些的 RunInfo, 02 annotate 也只重取这些 run 的 XML.
  --runs 模式: 已有的 run 不再取, 只取清单里新加的.
  距上次全量超过 --full-days (默认 30) 天自动全量; --full 强制全量 (= 0.4.0 及以前的做法).
"""
import argparse
import datetime
import json
import time
from pathlib import Path

from ..core import layout
from ..core.args import parse_strict
from ..core.io.tsv import columns, read_tsv, write_list, write_tsv
from ..core.paths import add_common, data_dir, name_of, summary, today
from ..core.progress import query_progress
from ..ncbi.eutils import Eutils, EutilsError, _fatal_efetch_error, resolve_taxid
from ..ncbi.options import identity
from ..ncbi.parse import parse_runinfo
from . import source
from .source import add_source_arguments

BATCH = 200
UID_BATCH = 100        # 增量: 按 UID efetch RunInfo, 每批 100 个 (~900 B)
OVERLAP_DAYS = 3       # 增量: 修改日期回看上次日期前 3 天 (MDAT 只精确到日, 且 NCBI 索引有延迟)
ACC_BATCH = 70         # --runs: efetch 直接给 run 号, 每批 70 个 (~1 KB, 直连不超 eutils.DIRECT_MAX), 批间并行
REQUIRED = ["Run", "LibraryStrategy", "bases", "TaxID"]


def fetch(eu, term, r=None):
    """-> (esearch Count, RunInfo 行). r: 已有的 esearch 结果 (复用其 WebEnv, 省一次请求)."""
    r = r or eu.esearch("sra", term)
    rows = []
    for page in eu.efetch_history("sra", r["webenv"], r["query_key"], r["count"], rettype="runinfo", retmode="text"):
        rows += parse_runinfo(page)
    return r["count"], rows


def fill_missing(eu, uids, rows, history=None, snapshot=None):
    """esummary 列出全部 UID 的 Experiment, 与已取到的行对比; 缺的按 UID 重取 (失败批二分).
    history: 若是同一次检索的 {"webenv", "query_key", "count"}, UID 与 Experiment
    都取自该 history 快照, 不用独立 UID 检索的旧列表.
    snapshot: 可选 dict; 使用 history 时写入其 UID 列表供调用方更新状态.
    -> (rows + 补取的行, [(retstart, uid)], 已恢复的 UID 集合): 重试后仍取不到的 UID."""
    if not uids and not history:
        return rows, [], set()
    try:
        if history:
            uids, exp = eu.sra_history_experiments(history["webenv"], history["query_key"], history["count"])
            if len(uids) != history["count"]:
                # A short ESummary snapshot cannot verify UID order, so UID repairs
                # (and the history offsets they would filter) must wait for a full one.
                return rows, [], set()
            if snapshot is not None:
                snapshot["uids"] = list(uids)
        else:
            exp = eu.sra_experiments(uids)
    except EutilsError as exc:
        if _fatal_efetch_error(exc):
            raise
        return rows, [], set()
    have = {r.get("Experiment") for r in rows if r.get("Experiment")}
    missing = [u for u in uids if exp.get(u) and exp[u] not in have]
    if not missing:
        recovered = {u for u in uids if exp.get(u) and exp[u] in have}
        return rows, [], recovered
    skipped = []

    def fetch_batch(batch, retries):
        try:
            got = parse_runinfo(eu.efetch_ids("sra", batch, rettype="runinfo", retmode="text", retries=retries))
        except EutilsError as exc:
            if _fatal_efetch_error(exc):
                raise
            if len(batch) <= 1:
                skipped.append(batch[0])
                return []
            mid = len(batch) // 2
            return fetch_batch(batch[:mid], 2) + fetch_batch(batch[mid:], 2)
        found = {r.get("Experiment") for r in got if r.get("Experiment")}
        omitted = [u for u in batch if exp.get(u) and exp[u] not in found]
        if not omitted:
            return got
        if len(omitted) == len(batch):
            if len(batch) <= 1:
                skipped.append(batch[0])
                return got
            mid = len(batch) // 2
            return fetch_batch(batch[:mid], 2) + fetch_batch(batch[mid:], 2)
        return got + fetch_batch(omitted, 2)

    extra = []
    for i in range(0, len(missing), UID_BATCH):
        extra += fetch_batch(missing[i:i + UID_BATCH], eu.retries)
    final_have = {r.get("Experiment") for r in rows + extra if r.get("Experiment")}
    recovered = {u for u in uids if exp.get(u) and exp[u] in final_have}
    pos = {u: i for i, u in enumerate(uids)}
    return rows + extra, [(pos.get(u, ""), u) for u in skipped], recovered


def previous(out, mode, key, full_days):
    """上次同模式、同检索式的成功结果 -> (manifest, 行); 不能增量时 None."""
    try:
        old = json.loads(layout.at(out, "manifest.json").read_text(encoding="utf-8"))
        rows = read_tsv(out / "runinfo.tsv", required=False)[1]
    except (OSError, ValueError):
        return None
    if old.get("mode") != mode or old.get("key") != key or not old.get("ok") or old.get("partial") or not rows:
        return None
    try:
        age = (datetime.date.fromisoformat(today()) - datetime.date.fromisoformat(old["last_full"])).days
    except (KeyError, TypeError, ValueError):
        return None
    return (old, rows) if age <= full_days else None


def update_taxon(eu, term, old, old_rows, old_uids):
    """增量: -> (当前全部 UID, 合并后的行, 重取的 run, 删除的行, 说明) 或 None (UID 对不上, 需全量)."""
    cur = eu.esearch_ids("sra", term)
    since = (datetime.date.fromisoformat(old["date"]) - datetime.timedelta(days=OVERLAP_DAYS)).strftime("%Y/%m/%d")
    changed = set(eu.esearch_ids("sra", f"({term}) AND {since}:3000[MDAT]"))
    have, now = set(old_uids), set(cur)
    new = [u for u in cur if u not in have]
    mod = [u for u in cur if u in have and u in changed]
    gone = [u for u in old_uids if u not in now]
    fetched = []
    todo = new + mod
    for page in eu.map_parallel(lambda b: eu.efetch_ids("sra", b, rettype="runinfo", retmode="text"),
                                [todo[i:i + UID_BATCH] for i in range(0, len(todo), UID_BATCH)]):
        fetched += parse_runinfo(page)
    drop = {r.get("Experiment") for r in fetched}
    if gone:
        exp = eu.sra_experiments(gone)
        if len(exp) < len(gone):           # 撤回的记录 esummary 也查不到 -> 不知道删哪些行, 全量
            return None
        drop |= set(exp.values())
    keep = [r for r in old_rows if r.get("Experiment") not in drop]
    removed = [r for r in old_rows if r.get("Experiment") in drop]
    note = {"since": since, "new_experiments": len(new), "modified_experiments": len(mod),
            "removed_experiments": len(gone)}
    return cur, fetched + keep, [r["Run"] for r in fetched], removed, note


def write_scope_extra(eu, out, m, df, cols, uids, a):
    """scope=all: 与 organism 范围的差集 (只靠 All Fields 命中的 run) -> lists/runs_scope_extra.tsv. -> 差集 run 数 (organism 时 0)."""
    f = layout.at(out, "runs_scope_extra.tsv")
    if m.get("scope") != "all":
        f.unlink(missing_ok=True)
        return 0
    inside = set(eu.esearch_ids("sra", source.organism_term(m["taxid"], a.query)))
    extra_uids = [u for u in (uids or eu.esearch_ids("sra", m["term"])) if u not in inside]
    exps = set(eu.sra_experiments(extra_uids).values()) if extra_uids else set()
    rows = [r for r in df if r.get("Experiment") in exps]
    write_tsv(layout.out(out, "runs_scope_extra.tsv"), cols, rows)
    return len(rows)


def log_changes(out, added, changed, removed, reason):
    """update_history.tsv 追加: 日期, 动作, Run, Experiment, 原因 (删除的行在此留底)."""
    f = layout.out(out, "update_history.tsv")
    new = not f.exists()
    with open(f, "a", encoding="utf-8") as h:
        if new:
            h.write("date\taction\tRun\tExperiment\treason\n")
        for act, rows in (("added", added), ("updated", changed), ("removed", removed)):
            for r in rows:
                h.write(f"{today()}\t{act}\t{r.get('Run', '')}\t{r.get('Experiment', '')}\t"
                        f"{reason if act == 'removed' else ''}\n")


def _input_skip_metadata(path):
    """Read partial/skip sidecars beside an imported RunInfo file."""
    base = Path(path)
    skipped_path = base.with_name(base.name + ".records_skipped.txt")
    manifest_path = base.with_name(base.name + ".manifest.json")
    entries = []
    if skipped_path.is_file():
        for line in skipped_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            pos, sep, uid = line.partition("\t")
            if sep:
                pos = pos.strip()
                entries.append((int(pos) if pos.lstrip("-").isdigit() else pos, uid.strip()))
            else:
                entries.append(("", line.strip()))
    partial = bool(entries)
    if manifest_path.is_file():
        try:
            md = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            md = {}
        if isinstance(md, dict) and md.get("partial"):
            partial = True
    return entries, partial


def add_arguments(p):
    add_common(p)
    add_source_arguments(p)
    p.add_argument("--max-experiments", type=int, default=200000, help="experiment 数超过此值时停止 [200000]")
    p.add_argument("--full", action="store_true", help="不增量, 全部重取 (0.4.0 及以前的行为)")
    p.add_argument("--full-days", type=int, default=30, help="距上次全量超过这么多天自动全量 [30]")


def main(argv, eutils=None):
    """直接调用本步骤 (测试 / 脚本); 命令行经 cli.parser 统一解析."""
    return run(parse_strict(argv, add_arguments, "runinfo"), eutils=eutils)


def run(a, eutils=None, skipped_path=None):
    source.check(a, need=True)
    eu = eutils or Eutils(*identity(a))
    skipped_start = len(eu.skipped)
    out = data_dir(a)
    m = {"taxon": name_of(a), "date": today(), "taxid": "", "term": "", "esearch_count": None,
         "not_found": 0, "problems": []}
    hard = []                                       # 使结果不可信的问题 -> ok=false, 退出码 1
    prev, refetched, removed, uids, t0 = None, None, [], None, time.time()
    all_uids = []
    skipped_records = []                            # [(retstart, SRA UID)] NCBI 无法返回而跳过的记录
    input_partial = False                           # --runinfo-file 输入自带 partial/skip sidecar
    write_list(layout.at(out, "runs_not_found.txt"), [])      # 清掉上次 --runs 留下的清单
    try:
        if a.runinfo_file:
            m["mode"] = "runinfo"
            rows = parse_runinfo(Path(a.runinfo_file).read_text(encoding="utf-8-sig", errors="replace"))
            lack = [c for c in REQUIRED if not rows or c not in rows[0]]
            if lack:
                print(f"[01_runinfo] {a.runinfo_file} 不是 NCBI SraRunInfo 表 (0 行或缺列 {', '.join(lack)}); "
                      "请用网页 Send to → File → RunInfo 导出的 csv")
                return 1
            skipped_records, input_partial = _input_skip_metadata(a.runinfo_file)
        elif a.runs or a.run_identifiers or a.bioprojects:
            m["mode"] = "runs"
            ids = source.read_inputs(a)
            m["key"] = "runs"
            expanded, by_proj, empty = [], {}, []
            if ids.projects:
                cb, close = query_progress("查询 RunInfo", len(ids.projects))
                try:
                    expanded, by_proj, empty = source.expand_projects(eu, ids.projects, a.max_runs, progress=cb)
                finally:
                    close()
            if by_proj:
                m["projects"] = {k: len(v) for k, v in by_proj.items()}
            want = list(dict.fromkeys(ids.runs + [r["Run"] for r in expanded]))
            bad = []
            prev = None if a.full else previous(out, "runs", "runs", a.full_days)
            rows = expanded + [r for r in (prev[1] if prev else []) if r["Run"] in set(want)
                               and r["Run"] not in {x["Run"] for x in expanded}]
            have = {r["Run"] for r in rows}
            todo = [x for x in want if x not in have]
            # 按 run 号直接 efetch (每批 1 次请求; 旧做法 esearch accn OR + efetch 要 2 次且请求体大)
            batches = [todo[i:i + ACC_BATCH] for i in range(0, len(todo), ACC_BATCH)]
            for page in eu.map_parallel(lambda b: eu.efetch_ids("sra", b, rettype="runinfo", retmode="text"),
                                        batches):
                rows += parse_runinfo(page)
            total = None
            wanted = set(want)
            rows = [r for r in rows if r["Run"] in wanted]
            if prev:
                refetched = [r["Run"] for r in rows if r["Run"] not in have]
            got_runs = {r["Run"] for r in rows}
            missing = [x for x in want if x not in got_runs] + bad
            m["esearch_count"], m["not_found"] = total, len(missing)
            write_list(layout.at(out, "runs_not_found.txt"), missing)
            if empty:
                write_list(layout.at(out, "projects_empty.txt"), empty)
                m["problems"].append(f"{len(empty)} 个项目 NCBI 与 ENA 都没有 run: {' '.join(empty)} (见 lists/projects_empty.txt)")
            if missing:
                m["problems"].append(f"{len(missing)} 个 run 查不到或不是 SRR/ERR/DRR 号, 见 lists/runs_not_found.txt")
        else:
            m["mode"] = "taxon"
            m["taxid"] = a.taxid or resolve_taxid(eu, a.taxon)
            scope = getattr(a, "scope", "organism") or "organism"
            meta = bool(getattr(a, "include_metagenome", False))
            term = source.scope_term(m["taxid"], a.taxon, scope, meta, a.query)
            m["scope"], m["include_metagenome"] = scope, meta
            m["term"] = term
            m["key"] = term if scope == "organism" else f"scope=all|{term}"   # organism 保持旧 key, 已有项目不必全量重取
            prev = None if a.full else previous(out, "taxon", m["key"], a.full_days)
            old_uids = layout.at(out, "sra_uids.txt").read_text().split() if layout.at(out, "sra_uids.txt").exists() else []
            res = update_taxon(eu, term, prev[0], prev[1], old_uids) if prev and old_uids else None
            if res:
                uids, rows, refetched, removed, m["update"] = res
                m["esearch_count"] = len(uids)
                all_uids = list(uids)
            else:
                prev = None
        if m["mode"] == "taxon" and not prev:
            term = m["term"]
            uids = eu.esearch_ids("sra", term)
            r = eu.esearch("sra", term)
            n = m["esearch_count"] = r["count"]
            if n > a.max_experiments:
                print(f"[01_runinfo] {term} 有 {n} 条 experiment, 超过 --max-experiments {a.max_experiments}; "
                      f"确认要全部获取请加大该值")
                return 2
            n, rows = fetch(eu, term, r)
            m["history"] = {"webenv": r["webenv"], "query_key": r["query_key"], "count": n,
                            "time": time.time()}            # 02 annotate 复用, 省一次 esearch
            all_uids = list(uids)
            if len(uids) != n:                              # UID 列表与 history 不同步 (中途有新提交): 下次全量
                uids = []
                all_uids = []                               # 失效快照不能用于补取或范围差集
            have_experiments = {r.get("Experiment") for r in rows if r.get("Experiment")}
            history = {"webenv": r["webenv"], "query_key": r["query_key"], "count": n} \
                if r.get("webenv") and r.get("query_key") else None
            recovered = set()
            missing_skipped = []
            if all_uids and len(have_experiments) < n:
                snapshot = {}
                rows, missing_skipped, recovered = fill_missing(eu, all_uids, rows, history=history, snapshot=snapshot)
                if snapshot.get("uids") is not None:
                    uids = list(snapshot["uids"])
                    all_uids = list(uids)
                    if len(uids) != n:
                        uids, all_uids = [], []
                else:
                    # No verified same-history UID order (ESummary failed): do not
                    # map history offsets with the older independent search.
                    uids, all_uids = [], []
            uid_at = {i: u for i, u in enumerate(all_uids)}
            for db, retstart in eu.skipped[skipped_start:]:
                if db == "sra":
                    skipped_records.append((retstart, uid_at.get(retstart, "")))
            skipped_records += missing_skipped
            skipped_records = [entry for entry in skipped_records if entry[1] not in recovered]
            seen_skipped, deduped = set(), []
            for entry in skipped_records:
                key = entry[1] or f"@{entry[0]}"
                if key not in seen_skipped:
                    seen_skipped.add(key)
                    deduped.append(entry)
            skipped_records = deduped
    except EutilsError as e:
        print(f"[01_runinfo] 失败: {e}")
        return 1

    seen, df = set(), []
    for r in rows:                                  # 同一 run 出现多次 (分页重叠) 只留第一条
        if r["Run"] not in seen:
            seen.add(r["Run"])
            df.append(r)
    if any("input_bioproject" in r for r in df):
        for r in df:
            r.setdefault("input_bioproject", "")
    cols = columns(df) if df else ["Run", "Experiment"]
    m["runs"] = len(df)
    m["experiments"] = len({r.get("Experiment") or "" for r in df} - {""}) if "Experiment" in cols else 0
    m["empty_bioproject"] = sum(not r.get("BioProject") for r in df) if "BioProject" in cols else 0
    if m["mode"] == "taxon" and m["experiments"] != m["esearch_count"]:
        if prev:                                    # 增量合并后对不上 -> 自动全量重取一次
            print(f"[01_runinfo] 增量结果 Experiment {m['experiments']} != {m['esearch_count']}, 改为全量")
            return run(argparse.Namespace(**{**vars(a), "full": True}), eutils=eu, skipped_path=skipped_path)
        if not (skipped_records and m["experiments"] + len(skipped_records) == m["esearch_count"]):
            hard.append(f"唯一 Experiment {m['experiments']} != esearch Count {m['esearch_count']}")
    if m["mode"] == "taxon":
        try:
            m["scope_extra"] = write_scope_extra(eu, out, m, df, cols, all_uids, a)
        except EutilsError as e:
            print(f"[01_runinfo] 失败: {e}")
            return 1
    skipped_file = Path(skipped_path) if skipped_path is not None else layout.out(out, "records_skipped.txt")
    if skipped_records:
        skipped_file.parent.mkdir(parents=True, exist_ok=True)
        skipped_file.write_text("".join(f"{pos}\t{uid}\n" for pos, uid in skipped_records), encoding="utf-8")
        try:
            skipped_label = str(skipped_file.relative_to(out))
        except ValueError:
            skipped_label = str(skipped_file)
        if input_partial:
            m["problems"].append(f"输入 RunInfo 不完整 (partial): {len(skipped_records)} 条记录已跳过 (见 {skipped_label})")
        else:
            m["problems"].append(f"{len(skipped_records)} 条记录 NCBI 无法返回, 已跳过 (见 {skipped_label})")
        m["partial"] = True
    elif input_partial:
        m["problems"].append(f"输入 RunInfo 标记为 partial (见 {Path(a.runinfo_file).name}.manifest.json)")
        m["partial"] = True
        skipped_file.unlink(missing_ok=True)
    else:
        skipped_file.unlink(missing_ok=True)
    m["problems"] = hard + m["problems"]
    m["ok"] = not hard
    m["incremental"] = bool(prev)
    m["last_full"] = prev[0]["last_full"] if prev else today()
    try:
        same = json.loads(layout.at(out, "manifest.json").read_text(encoding="utf-8")).get("key") == m.get("key")
    except (OSError, ValueError):
        same = False
    old_rows = prev[1] if prev else read_tsv(out / "runinfo.tsv", required=False)[1] if same else []
    old_runs = {r["Run"] for r in old_rows}
    added = [r for r in df if r["Run"] not in old_runs]
    if not prev:                                    # 全量: 与上次文件比对, 删除的也记录
        now = {r["Run"] for r in df}
        removed = [r for r in old_rows if r["Run"] not in now] if m["mode"] == "taxon" else []
        refetched = None
    upd = [r for r in df if refetched and r["Run"] in set(refetched) and r["Run"] in old_runs]
    removed = [r for r in removed if r["Run"] not in {x["Run"] for x in df}]
    m["new_runs"], m["updated_runs"], m["removed_runs"] = len(added), len(upd), len(removed)
    if old_rows:
        log_changes(out, added, upd, removed, "NCBI 检索不再返回 (撤回/改类群)")
    write_list(layout.at(out, "runs_new.txt"), [r["Run"] for r in added])
    # 02 annotate 据此只重取这些 run 的 XML; 全量时为空文件且 incremental=false
    # 增量: 与上次尚未被 annotate 消费的变化累积 (annotate 成功后才清); 全量: 02 会整体重取, 清空
    pending = []
    if prev:
        try:
            pending = layout.at(out, "runs_changed.txt").read_text(encoding="utf-8").split()
        except OSError:
            pending = []
    now_runs = {r["Run"] for r in df}
    write_list(layout.at(out, "runs_changed.txt"),
               [x for x in dict.fromkeys(pending + list(refetched or [])) if x in now_runs])
    if m["mode"] == "taxon":
        layout.out(out, "sra_uids.txt").write_text("".join(u + "\n" for u in (uids or [])))
    write_tsv(out / "runinfo.tsv", cols, df)
    # The project manifest/lists are authoritative; stale filename sidecars from an
    # earlier partial fetch saved under runinfo.tsv must not outlive this rewrite.
    for sidecar in (out / "runinfo.tsv.manifest.json", out / "runinfo.tsv.records_skipped.txt"):
        sidecar.unlink(missing_ok=True)
    layout.out(out, "manifest.json").write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    how = (f"增量 (上次 {prev[0]['date']}): 新增 {len(added)}、更新 {len(upd)}、删除 {len(removed)} run"
           if prev else "全量")
    scope_note = (f"; scope=all: 另有 {m['scope_extra']} 个 run 只靠 [All Fields] 命中 "
                  "(lists/runs_scope_extra.tsv)") if m.get("scope") == "all" else ""
    lines = [f"{m['mode']}: {m['term'] or a.runs or a.runinfo_file or 'runs/projects'}",
             f"{m['experiments']} experiment / {m['runs']} run; BioProject 为空 {m['empty_bioproject']}",
             f"{how}; {time.time() - t0:.1f} s" + ("; 新 run 见 state/runs_new.txt" if added and old_rows else "") + scope_note,
             f"-> {out / 'runinfo.tsv'}"]
    if m["problems"]:                              # 摘要最多 5 行: 多条警告合并到第 5 行, 不被 scope 行挤掉
        lines.append("；".join(f"警告: {x}" for x in m["problems"]))
    summary("01_runinfo", lines)
    return 0 if m["ok"] else 1

