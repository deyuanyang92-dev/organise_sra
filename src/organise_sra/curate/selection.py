"""筛选引擎: select 与 download 共用. 从 table.tsv 的 run 行挑出要下载的 样本 × 数据类型 单元.

规则 (docs/design.md 有完整说明):
- 物种键: 默认 TaxID; --worms 时种及种下用 WoRMS valid_AphiaID (同一有效种的异名合并), 属/科级仍用 TaxID.
- --project-policy: strict (默认) 每个 物种 × 类型 只锁定得分最高的一个 BioProject, 不足 N 个也不跨项目补;
  fill 先取最优项目, 不足的名额由次优项目补并标 fill_from_other_project=1; each 每个物种 × BioProject × 类型 各取 N (旧行为).
- 项目得分 (越大越好): (min(候选数, N), 入选样本总 Gb (order=smallest 时取负), 最新发布日期), 并列取 BioProject 号小者.
- 没有 BioSample 的 run 默认保留, 以 Run 号作样本键并标 sample_key_kind=run_fallback; --require-biosample 排除它们.
- --sample-runs all (默认) 选中样本的全部 run 都下载; best 同一样本同一类型只留数据量最大的 1 个 run.
纯函数, 无网络.
"""
import hashlib
import json
import random
import re

from ..catalog.classify import CATEGORY_ORDER, DIST_ORDER, LONG_GENOMIC, dist_type, split_empty, summarize_samples
from ..core.exceptions import UsageError
from ..core.io.tsv import num
from ..ncbi.parse import norm_taxid
from ..taxonomy.wormsmap import apply_row
from .fieldfilter import is_internal

TYPE_ALIASES = {"RNA": ["bulk_RNA", "scRNA", "spatial_RNA", "long_RNA"], "WGS": ["shallow_WGS", "deep_WGS"],
                "long-read": list(LONG_GENOMIC), "short-RNA": ["bulk_RNA", "scRNA", "spatial_RNA"], "sc-RNA": ["scRNA"]}
ORDERS = ("largest", "smallest", "random", "newest", "first")
GROUP_BYS = ("species-project", "species", "project")

DEFAULT_TYPES = "shallow_WGS,deep_WGS,bulk_RNA"
UNLIMITED = 10 ** 9                      # --all / --top 0: 每组不限量 (_pick 里 n >= top 永不成立)
POLICIES = ("strict", "fill", "each")
SAMPLE_RUNS = ("all", "best")
ALIASES_HELP = "; ".join(f"{k}={','.join(v)}" for k, v in TYPE_ALIASES.items())
EXTRA_COLS = ["species_key", "sample_key_kind", "runs_in_sample", "fill_from_other_project"]
PATTERN_FIELDS = ("all_fields", "all_fields_any", "exclude_all_fields")
MATCH_FIELDS = PATTERN_FIELDS + ("all_fields_regex", "all_fields_case_sensitive")
SELECT_FIELDS = ("type", "platform", "layout", "top", "per", "min_gb", "max_gb", "order", "seed", "group_by",
                 "max_per_project", "project_policy", "sample_runs", "require_biosample") + MATCH_FIELDS


def _v(r, name):
    v = r.get(name)
    return "" if v is None else str(v)


def _keep(rows, types, platforms, layout):
    want = {p.upper() for p in platforms or []}
    out = []
    for r in rows:
        if r.get("category_derived") not in types:
            continue
        if want and not want & set(_v(r, "Platform").upper().split(";")):
            continue
        # 精确比较 (F10): 样本混合布局 "PAIRED;SINGLE" 不能同时被 PAIRED 与 SINGLE 放行, 只在 ALL 下保留
        if layout.upper() != "ALL" and layout.upper() != _v(r, "LibraryLayout").strip().upper():
            continue
        out.append(r)
    return out


def norm_type(t):
    """类型名归一: 不分大小写, '-' 与 '_' 等价 (HiFi = hifi; shallow_WGS = shallow-wgs)."""
    return t.strip().lower().replace("-", "_")


def expand_types(spec):
    """'RNA,deep_WGS' -> (['bulk_RNA','scRNA','spatial_RNA','long_RNA','deep_WGS']); 别名展开, 未知类型 (含旧 RNA-Seq) 抛 ValueError."""
    known = [t for t in DIST_ORDER]
    by_norm, alias_norm = {}, {norm_type(k): v for k, v in TYPE_ALIASES.items()}
    for t in known:
        by_norm.setdefault(norm_type(t), []).append(t)
    out = []
    for t in (x.strip() for x in spec.split(",")):
        if not t:
            continue
        if norm_type(t) in alias_norm:
            out += alias_norm[norm_type(t)]
        elif norm_type(t) in by_norm:
            out += by_norm[norm_type(t)]
        else:
            al = "; ".join(f"{k}={','.join(v)}" for k, v in TYPE_ALIASES.items())
            raise ValueError(f"未知数据类型 {t!r}. 可用类型: {', '.join(known)}. 别名: {al}")
    return list(dict.fromkeys(out))


def type_predicate(types):
    """brief / result 的 --type (名字列表) -> 行判定函数; 与 select 同一套细分类词表 (dist_type + 别名).
    'RNA-Seq' 有歧义 (含单细胞/空间) 报错并提示; category_derived 原值 (如 long_read_WGS) 仍可直接匹配; 其余未知名报错."""
    names, raw = set(), set()
    cats = {norm_type(c) for c in CATEGORY_ORDER}
    for t in types:
        if norm_type(t) == "rna_seq":
            raise UsageError("--type RNA-Seq 有歧义 (含单细胞/空间转录组); 全部转录组用 RNA, 常规转录组用 bulk_RNA")
        try:
            names.update(norm_type(x) for x in expand_types(t))
        except ValueError as e:
            if norm_type(t) not in cats:
                raise UsageError(str(e)) from e
            raw.add(norm_type(t))
    return lambda r: norm_type(dist_type(r)) in names or norm_type(r.get("category_derived", "")) in raw


def _unit_rows(runs, cols, per):
    """run 表 -> 挑选单元: 类型改用 dist_type 细分类; per=sample 时按 样本 x 细类型 汇总 (列同 samples.tsv)."""
    ok, _ = split_empty(runs)
    rows = [dict(r, category_derived=dist_type(r)) for r in ok]
    if per == "run":
        return cols + [c for c in ("total_Gb", "runs") if c not in cols], \
            [dict(x, total_Gb=round(num(x.get("bases")) / 1e9, 3), runs=x.get("Run", ""), _rel=x.get("ReleaseDate", ""))
             for x in rows]
    s_cols, out = summarize_samples(rows, cols)
    rel = {}
    for x in rows:
        k = (x["sample_key_derived"], x["category_derived"])
        rel[k] = max(rel.get(k, ""), x.get("ReleaseDate", "") or "")
    for s in out:
        s["_rel"] = rel[(s["sample_key_derived"], s["category_derived"])]
    return s_cols, out


def _unit_id(x):
    return x.get("runs", "") if "sample_key_derived" not in x else x["sample_key_derived"] + "|" + x["category_derived"]


def _pick(rows, order, seed, group_by, top, max_per_project):
    rows = sorted(rows, key=_unit_id) if order != "first" else list(rows)   # 先按 id 定序: 同输入同结果
    if order == "random":
        random.Random(seed).shuffle(rows)
    elif order in ("largest", "smallest"):
        rows.sort(key=lambda r: num(r.get("total_Gb")), reverse=order == "largest")
    elif order == "newest":
        rows.sort(key=lambda r: r.get("_rel", ""), reverse=True)
    n, nb, out = {}, {}, []
    for r in rows:
        bp = r.get("BioProject_derived") or r.get("BioProject")
        tid, cat = norm_taxid(r.get("TaxID")), r.get("category_derived")
        k = {"species-project": (tid, bp, cat), "species": (tid, cat), "project": (bp, cat)}[group_by]
        if n.get(k, 0) >= top:
            continue
        if max_per_project and nb.get((k, bp), 0) >= max_per_project:
            continue
        n[k] = n.get(k, 0) + 1
        nb[(k, bp)] = nb.get((k, bp), 0) + 1
        out.append(r)
    return out


def add_selection_options(p, skip=()):
    """select 与 download 共用的筛选参数; skip 里的长选项名 (不带 --) 不注册 (调用方已有同名参数时用)."""
    def add(name, *args, **kw):
        if name not in skip:
            p.add_argument("--" + name, *args, **kw)
    add("type", help=f"只要这些数据类型 (逗号分隔, 不分大小写, - 与 _ 等价: hifi, shallow-wgs, bulk-rna); 别名 {ALIASES_HELP}; "
                     f"select 默认 {DEFAULT_TYPES}, brief/result 默认全部")
    add("platform", help="只要这些测序平台 (逗号分隔, 如 ILLUMINA,DNBSEQ)")
    add("layout", default="PAIRED", choices=["PAIRED", "SINGLE", "ALL"], help="文库布局 [PAIRED]")
    add("top", type=int, help="每个物种 × 类型取前 N 个样本 (--per run 时为 run); 0 = 不限量 [select 默认 3; download 默认不限量]")
    add("all", action="store_true", help="不限量, 等价 --top 0 (select 默认每个物种 × 类型取前 3 个)")
    add("per", default="sample", choices=["sample", "run"], help="按样本还是按 run 取前 N [sample]")
    add("min-gb", type=float, help="单个样本数据量下限 Gb (闭区间) [不限]")
    add("max-gb", type=float, help="单个样本数据量上限 Gb (闭区间) [不限]")
    add("order", default="largest", choices=ORDERS,
        help="取样顺序: largest 最大优先, smallest 最小优先, random 随机, newest 按 ReleaseDate 新到旧, first 表中原顺序 [largest]")
    add("seed", type=int, help="--order random 的随机种子; 不给则自动生成并打印")
    add("project-policy", choices=POLICIES,
        help="同一物种 × 类型的来源项目策略: strict 锁定最优 BioProject 不跨项目补 (默认, 宁缺毋滥); "
             "fill 不足 N 时由次优项目补齐并标 fill_from_other_project; each 每个项目各取 N (旧行为) [strict]")
    add("group-by", choices=GROUP_BYS,
        help="旧分组方式 (给了即等于 --project-policy each): species-project / species / project")
    add("max-per-project", type=int, help="仅 --group-by species: 组内单个 BioProject 最多入选几个 [不限]")
    add("sample-runs", choices=SAMPLE_RUNS,
        help="同一样本有多个 run 时: all 全下 (默认, 可配 --merge sample); best 只留数据量最大的 1 个 [all]")
    add("require-biosample", action="store_true", help="排除没有 BioSample 的 run (默认保留, 以 Run 号作样本键并标 run_fallback)")
    add("all-fields", action="append", metavar="PATTERN", help="All Fields：在每列检索子串，可重复（全部须命中）")
    add("all-fields-any", action="append", metavar="PATTERN", help="All Fields：可重复（至少命中一项）")
    add("exclude-all-fields", action="append", metavar="PATTERN", help="All Fields：可重复（命中任一项则排除）")
    add("all-fields-regex", action="store_true", help="将 All Fields 模式解释为 Python 正则表达式")
    add("all-fields-case-sensitive", action="store_true", help="All Fields 匹配区分大小写")
    add("tag", help="输出文件名标签: selected_<tag>.tsv, run_list_<tag>.txt [按条件自动生成, 如 hifi_top3]")


def given(a):
    """用户是否显式给了任何筛选条件 (download <目录> 据此决定读默认清单还是现场筛选)."""
    return any(getattr(a, f, None) is not None and getattr(a, f, None) is not False for f in
               ("type", "platform", "top", "all", "min_gb", "max_gb", "project_policy", "group_by", "sample_runs",
                "require_biosample", "max_per_project", "seed") + MATCH_FIELDS) or getattr(a, "order", "largest") != "largest" \
        or getattr(a, "per", "sample") != "sample" or getattr(a, "layout", "PAIRED") != "PAIRED"


def params(a, default_types=DEFAULT_TYPES):
    """命令行参数 -> 筛选参数 dict (校验并展开类型, 补默认值)."""
    try:
        types = expand_types(a.type or default_types)
    except ValueError as e:
        raise UsageError(str(e)) from None
    policy, gb = getattr(a, "project_policy", None), getattr(a, "group_by", None)
    if gb and policy and policy != "each":
        raise UsageError(f"--group-by {gb} 是旧的分组方式, 与 --project-policy {policy} 冲突; 去掉 --group-by 或用 --project-policy each")
    policy = policy or ("each" if gb else "strict")
    gb = gb or "species-project"
    mpp = getattr(a, "max_per_project", None)
    if mpp is not None and gb != "species":
        raise UsageError("--max-per-project 只能与 --group-by species 一起用")
    lo, hi = getattr(a, "min_gb", None), getattr(a, "max_gb", None)
    if lo is not None and hi is not None and lo > hi:
        raise UsageError(f"--min-gb {lo} 大于 --max-gb {hi}")
    top = getattr(a, "top", None)
    if top is not None and top < 0:
        raise UsageError("--top 必须 >= 0 (0 = 不限量)")
    if getattr(a, "all", False) and top:
        raise UsageError(f"--all (不限量) 与 --top {top} 矛盾: 二选一")
    if getattr(a, "all", False) or top == 0 or (top is None and getattr(a, "top_default_all", False)):
        top = UNLIMITED
    elif top is None:
        top = 3
    order, seed = getattr(a, "order", "largest"), getattr(a, "seed", None)
    if order == "random" and seed is None:
        seed = random.SystemRandom().randrange(2 ** 31)
    plats = [x.strip() for x in a.platform.split(",")] if getattr(a, "platform", None) else None
    patterns = tuple(tuple(getattr(a, field, None) or ()) for field in PATTERN_FIELDS)
    regex = getattr(a, "all_fields_regex", False)
    sensitive = getattr(a, "all_fields_case_sensitive", False)
    try:
        compiled = tuple(tuple(re.compile(pattern if regex else re.escape(pattern),
                                          0 if sensitive else re.IGNORECASE) for pattern in group) for group in patterns)
    except re.error as exc:
        raise UsageError(f"All Fields 正则表达式无效: {exc.pattern!r}: {exc}") from exc
    return {"all_fields": compiled, "all_fields_spec": (patterns, regex, sensitive), "types": types, "platforms": plats, "layout": getattr(a, "layout", "PAIRED"), "top": top,
            "per": getattr(a, "per", "sample"), "min_gb": lo, "max_gb": hi, "order": order, "seed": seed,
            "group_by": gb, "max_per_project": mpp, "policy": policy,
            "sample_runs": getattr(a, "sample_runs", None) or "all",
            "require_biosample": bool(getattr(a, "require_biosample", False)), "spec": a.type}


def top_text(top):
    return "不限量" if top >= UNLIMITED else f"前 {top} 个"


def auto_tag(p):
    """没给 --tag 时按条件生成清单标签, 如 hifi_top3; 不同条件不互相覆盖."""
    t = "-".join(x.strip().lower().replace("_", "-") for x in (p["spec"] or "default").split(",") if x.strip())
    tag = f"{t}_" + ("all" if p["top"] >= UNLIMITED else f"top{p['top']}") + ("_run" if p["per"] == "run" else "")
    tag = "".join(c if c.isalnum() or c in "-_" else "-" for c in tag)
    spec = p.get("all_fields_spec")
    if spec and any(spec[0]):
        digest = hashlib.sha256(json.dumps(spec).encode("ascii")).hexdigest()[:12]
        return f"{tag[:40]}_fields-{digest}"
    return tag[:60]


def species_keys(table, worms=None):
    """{规范 TaxID: 物种键}. worms = {规范 TaxID: worms.tsv 行} (wormsmap.load_worms) 或 None."""
    out = {}
    for r in table:
        tid = norm_taxid(r.get("TaxID", ""))
        if tid in out:
            continue
        g = apply_row(r, worms.get(tid))["_group"] if worms is not None else ""
        out[tid] = g or tid
    return out


def _runs_in_sample(rows):
    n = {}
    for r in rows:
        k = (r["sample_key_derived"], dist_type(r))
        n[k] = n.get(k, 0) + 1
    return n


def _best_run_only(rows):
    best = {}
    for r in rows:
        k = (r["sample_key_derived"], dist_type(r))
        if k not in best or num(r.get("bases")) > num(best[k].get("bases")):
            best[k] = r
    keep = {id(v) for v in best.values()}
    return [r for r in rows if id(r) in keep]


def _score(picked, cand, top, order):
    gb = sum(num(u.get("total_Gb")) for u in picked)
    return (min(len(cand), top), -gb if order == "smallest" else gb, max(u.get("_rel", "") for u in cand))


def _by_policy(units, p, sp):
    """units 已过滤. -> 入选单元 (带 fill_from_other_project)."""
    top, order, seed = p["top"], p["order"], p["seed"]
    if p["policy"] == "each":
        view = [dict(u, TaxID=sp[norm_taxid(u.get("TaxID", ""))], _i=i) for i, u in enumerate(units)]
        got = _pick(view, order, seed, p["group_by"], top, p["max_per_project"])
        return [dict(units[v["_i"]], fill_from_other_project=0) for v in got]
    groups = {}
    for u in units:
        groups.setdefault((sp[norm_taxid(u.get("TaxID", ""))], u.get("category_derived")), {}).setdefault(
            u.get("BioProject_derived") or u.get("BioProject") or "", []).append(u)
    out = []
    for _, projs in sorted(groups.items()):
        ranked = []
        for bp in sorted(projs):
            picked = _pick(projs[bp], order, seed, "project", top, None)
            ranked.append((_score(picked, projs[bp], top, order), picked))
        ranked.sort(key=lambda x: x[0], reverse=True)       # 稳定排序: 得分并列时 BioProject 号小者在前
        got = [dict(u, fill_from_other_project=0) for u in ranked[0][1]]
        if p["policy"] == "fill":
            for _, picked in ranked[1:]:
                for u in picked:
                    if len(got) < top:
                        got.append(dict(u, fill_from_other_project=1))
        out += got
    return out


def _match_fields(row, required, alternatives, excluded, skip_internal=False):
    values = [str(value) for key, value in row.items()
              if value not in (None, "") and not (skip_internal and is_internal(key))]

    def hits(pattern):
        return any(pattern.search(value) for value in values)

    return (all(map(hits, required)) and (not alternatives or any(map(hits, alternatives)))
            and not any(map(hits, excluded)))


def select_units(table, cols, p, worms=None):
    """table.tsv 行 -> (列, 入选单元, 说明). 单元 = 样本 × 细类型 (--per run 时为 run)."""
    ok, _ = split_empty(table)
    fields = p.get("all_fields", ())
    if any(fields):
        skip = bool(p.get("exclude_internal"))
        ok = [row for row in ok if _match_fields(row, *fields, skip_internal=skip)]
    if p["require_biosample"]:
        ok = [r for r in ok if (r.get("BioSample") or "").strip()]
    n_in = _runs_in_sample(ok)
    if p["sample_runs"] == "best" and p["per"] == "sample":
        ok = _best_run_only(ok)
    cols, units = _unit_rows(ok, cols, p["per"])
    units = _keep(units, p["types"], p["platforms"], p["layout"])
    units = [u for u in units if (p["min_gb"] is None or num(u.get("total_Gb")) >= p["min_gb"])
             and (p["max_gb"] is None or num(u.get("total_Gb")) <= p["max_gb"])]
    sp = species_keys(table, worms)
    sel = _by_policy(units, p, sp)
    for u in sel:
        kind = "biosample" if (u.get("BioSample") or "").strip() else "run_fallback"
        u.update(species_key=sp[norm_taxid(u.get("TaxID", ""))], sample_key_kind=kind,
                 runs_in_sample=n_in.get((u.get("sample_key_derived", u.get("runs", "")), u["category_derived"]), 1)
                 if p["per"] == "sample" else 1)
    cols = cols + [c for c in EXTRA_COLS if c not in cols]
    return cols, sel


def run_ids(sel):
    out, seen = [], set()
    for x in sel:
        for r in str(x.get("runs", "")).split(";"):
            if r and r not in seen:
                seen.add(r)
                out.append(r)
    return out


def condition_text(p):
    rng = f"{'' if p['min_gb'] is None else p['min_gb']}~{'' if p['max_gb'] is None else p['max_gb']} Gb"
    unit = "样本" if p["per"] == "sample" else "run"
    s = (f"类型 {','.join(p['types'])} | {p['layout']} | 每物种×类型{top_text(p['top'])}{unit} | 区间 {rng} | order {p['order']}"
         + (f" seed {p['seed']}" if p["order"] == "random" else "") + f" | 项目策略 {p['policy']}"
         + (f" (group-by {p['group_by']})" if p["policy"] == "each" else "")
         + (f" | sample-runs {p['sample_runs']}" if p["sample_runs"] != "all" else "")
         + (" | 须有 BioSample" if p["require_biosample"] else ""))
    patterns, regex, sensitive = p.get("all_fields_spec", (((), (), ()), False, False))
    if any(patterns):
        terms = [f"{label} {', '.join(map(repr, group))}" for label, group in zip(("AND", "OR", "排除"), patterns) if group]
        s += " | All Fields " + " / ".join(terms)
        s += f" ({'正则' if regex else '子串'}, {'区分大小写' if sensitive else '忽略大小写'})"
    return s


def preview_lines(sel, limit=60):
    """物种 × BioProject × 类型 × 样本 × Run 预览 (download --dry-run 用)."""
    rows = sorted(sel, key=lambda x: (str(x.get("ScientificName", "")), str(x.get("BioProject", "")),
                                      str(x.get("category_derived", "")), str(x.get("sample_key_derived", ""))))
    out = ["物种 | BioProject | 类型 | 样本 | Run | Gb"]
    for x in rows[:limit]:
        flag = " (补自其他项目)" if x.get("fill_from_other_project") else ""
        out.append(f"{x.get('ScientificName', '')} | {x.get('BioProject', '')}{flag} | {x.get('category_derived', '')} | "
                   f"{x.get('sample_key_derived', '')} | {x.get('runs', '')} | {num(x.get('total_Gb')):.2f}")
    if len(rows) > limit:
        out.append(f"... 另有 {len(rows) - limit} 行, 见 selected 清单")
    return out


def cap_mib(max_gb):
    """--max-gb (GiB, 可为小数) -> MiB: int(max_gb * 1024)."""
    return int(max_gb * 1024)


def knapsack(items, cap):
    """0/1 背包: items = [(run, MiB)], 最大化总 MiB 且 <= cap -> 选中 run 的有序列表.
    平手: 先比 run 数 (少者优先), 再比排序后 run 号元组 (字典序小者优先)."""
    best = {0: ()}
    for run, size in sorted(items, key=lambda x: (-x[1], x[0])):
        for tot, sel in sorted(best.items(), reverse=True):
            n = tot + size
            if n > cap:
                continue
            cand = tuple(sorted(sel + (run,)))
            old = best.get(n)
            if old is None or (len(cand), cand) < (len(old), old):
                best[n] = cand
    return list(best[max(best)])


def plan_budget(groups, col, want, cap, over_limit, run_cap=None):
    """限量选择 (纯函数): 每个 input_bioproject 独立 0/1 背包. reason: type / size_zero / over_run_cap / selected /
    over_limit_smallest / run_over_limit / cap_full. -> (plan_rows, summary_rows)."""
    plan_rows, summary_rows = [], []
    for bp in sorted(groups):
        cands, lines = [], []
        for r in groups[bp]:
            t, size = r[col], int(num(r.get("size_MB")))
            row = {"input_bioproject": bp, "Run": r["Run"], col: t, "size_MB": size}
            if want is not None and not (want(r) if callable(want) else t in want):
                lines.append({**row, "selected": "no", "reason": "type"})
            elif size <= 0 and (cap is not None or run_cap is not None):
                lines.append({**row, "selected": "no", "reason": "size_zero"})
            elif run_cap is not None and size > run_cap:
                lines.append({**row, "selected": "no", "reason": "over_run_cap"})
            else:
                cands.append(row)
        if cap is None:
            sel = [r["Run"] for r in cands]
        else:
            sel = knapsack([(r["Run"], r["size_MB"]) for r in cands], cap)
        if not sel and cands and over_limit == "smallest":
            sel = [min(cands, key=lambda r: (r["size_MB"], r["Run"]))["Run"]]
        chosen = set(sel)
        total = sum(r["size_MB"] for r in cands if r["Run"] in chosen)
        for r in cands:
            if r["Run"] in chosen:
                why = "selected" if cap is None or total <= cap else "over_limit_smallest"
            elif cap is not None and r["size_MB"] > cap:
                why = "run_over_limit"
            else:
                why = "cap_full"
            lines.append({**r, "selected": "yes" if r["Run"] in chosen else "no", "reason": why})
        plan_rows += sorted(lines, key=lambda r: r["Run"])
        summary_rows.append({"input_bioproject": bp, "candidates": len(cands),
                             "candidate_MiB": sum(r["size_MB"] for r in cands), "selected": len(chosen),
                             "selected_MiB": total, "cap_MiB": cap})
    return plan_rows, summary_rows
