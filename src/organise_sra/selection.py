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
import random

from .classify import (
    GROUP_BYS,
    ORDERS,
    TYPE_ALIASES,
    _keep,
    _pick,
    _unit_rows,
    dist_type,
    expand_types,
    split_empty,
)
from .exceptions import UsageError
from .io.tsv import num
from .ncbi.parse import norm_taxid

DEFAULT_TYPES = "shallow_WGS,deep_WGS,bulk_RNA"
POLICIES = ("strict", "fill", "each")
SAMPLE_RUNS = ("all", "best")
ALIASES_HELP = "; ".join(f"{k}={','.join(v)}" for k, v in TYPE_ALIASES.items())
EXTRA_COLS = ["species_key", "sample_key_kind", "runs_in_sample", "fill_from_other_project"]
SELECT_FIELDS = ("type", "platform", "layout", "top", "per", "min_gb", "max_gb", "order", "seed", "group_by",
                 "max_per_project", "project_policy", "sample_runs", "require_biosample")


def add_selection_options(p, skip=()):
    """select 与 download 共用的筛选参数; skip 里的长选项名 (不带 --) 不注册 (调用方已有同名参数时用)."""
    def add(name, *args, **kw):
        if name not in skip:
            p.add_argument("--" + name, *args, **kw)
    add("type", help=f"只要这些数据类型 (逗号分隔, 不分大小写, - 与 _ 等价: hifi, shallow-wgs, bulk-rna); 别名 {ALIASES_HELP}; "
                     f"select 默认 {DEFAULT_TYPES}, brief/result 默认全部")
    add("platform", help="只要这些测序平台 (逗号分隔, 如 ILLUMINA,DNBSEQ)")
    add("layout", default="PAIRED", choices=["PAIRED", "SINGLE", "ALL"], help="文库布局 [PAIRED]")
    add("top", type=int, help="每个物种 × 类型取前 N 个样本 (--per run 时为 run) [3]")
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
    add("tag", help="输出文件名标签: selected_<tag>.tsv, run_list_<tag>.txt [按条件自动生成, 如 hifi_top3]")


def given(a):
    """用户是否显式给了任何筛选条件 (download <目录> 据此决定读默认清单还是现场筛选)."""
    return any(getattr(a, f, None) not in (None, False) for f in
               ("type", "platform", "top", "min_gb", "max_gb", "project_policy", "group_by", "sample_runs",
                "require_biosample", "max_per_project", "seed")) or getattr(a, "order", "largest") != "largest" \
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
    top = getattr(a, "top", None) or 3
    if top < 1:
        raise UsageError("--top 必须 >= 1")
    order, seed = getattr(a, "order", "largest"), getattr(a, "seed", None)
    if order == "random" and seed is None:
        seed = random.SystemRandom().randrange(2 ** 31)
    plats = [x.strip() for x in a.platform.split(",")] if getattr(a, "platform", None) else None
    return {"types": types, "platforms": plats, "layout": getattr(a, "layout", "PAIRED"), "top": top,
            "per": getattr(a, "per", "sample"), "min_gb": lo, "max_gb": hi, "order": order, "seed": seed,
            "group_by": gb, "max_per_project": mpp, "policy": policy,
            "sample_runs": getattr(a, "sample_runs", None) or "all",
            "require_biosample": bool(getattr(a, "require_biosample", False)), "spec": a.type}


def auto_tag(p):
    """没给 --tag 时按条件生成清单标签, 如 hifi_top3; 不同条件不互相覆盖."""
    t = "-".join(x.strip().lower().replace("_", "-") for x in (p["spec"] or "default").split(",") if x.strip())
    tag = f"{t}_top{p['top']}" + ("_run" if p["per"] == "run" else "")
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in tag)[:60]


def species_keys(table, worms=None):
    """{规范 TaxID: 物种键}. worms = {规范 TaxID: worms.tsv 行} (wormsmap.load_worms) 或 None."""
    from .reports.wormsmap import apply_row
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


def select_units(table, cols, p, worms=None):
    """table.tsv 行 -> (列, 入选单元, 说明). 单元 = 样本 × 细类型 (--per run 时为 run)."""
    ok, _ = split_empty(table)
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
    s = (f"类型 {','.join(p['types'])} | {p['layout']} | 每物种×类型前 {p['top']} 个{unit} | 区间 {rng} | order {p['order']}"
         + (f" seed {p['seed']}" if p["order"] == "random" else "") + f" | 项目策略 {p['policy']}"
         + (f" (group-by {p['group_by']})" if p["policy"] == "each" else "")
         + (f" | sample-runs {p['sample_runs']}" if p["sample_runs"] != "all" else "")
         + (" | 须有 BioSample" if p["require_biosample"] else ""))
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
