"""数据类型派生 (NCBI 无"浅层"字段, 按样本数据量推断) + 样本/物种汇总 + 下载清单筛选. 纯函数, 无网络."""
import json
import math
import random
import re
from pathlib import Path

from . import typedict
from .io.tsv import num
from .ncbi.parse import norm_taxid

HERE = Path(__file__).resolve().parent
CATEGORY_ORDER = ["shallow_WGS", "deep_WGS", "long_read_WGS", "RNA-Seq", "long_read_RNA", "Hi-C",
                  "RAD-Seq", "AMPLICON", "WGS_metagenomic"]
SAMPLE_INFO = ["experiment_title", "study_title", "geo_loc_name", "lat_lon", "collection_date",
               "specimen_voucher", "isolate", "tissue"]
GENOMIC_STRATEGIES = {"WGS", "WGA"}      # WGA (全基因组扩增) 按样本数据量与短读长 WGS 同一套阈值
LINEAGE = ["rank_derived", "phylum", "class", "order", "family", "genus", "species"]


def load_rules(path=None, typedict_path=None):
    """阈值等规则 (rules.json 或 --rules 文件); 平台名单与宏基因组来源若规则文件没写, 取类型字典."""
    rules = json.loads(Path(path or HERE / "rules.json").read_text(encoding="utf-8"))
    td = typedict.load(typedict_path)
    rules.setdefault("long_platforms", td["platforms"]["long"])
    rules.setdefault("other_platforms", td["platforms"]["other"])
    rules.setdefault("metagenomic_sources", td["metagenomic_sources"])
    order = ["shallow_max_gb", "mt_min_gb", "long_platforms", "other_platforms", "pcr_selections",
             "metagenomic_sources"]       # 键序固定: Query 表里的 rules 文本与 0.7.0 逐字一致
    return {**{k: rules[k] for k in order if k in rules}, **{k: v for k, v in rules.items() if k not in order}}


def platform_type(platform, rules):
    p = str(platform or "").upper()
    if p in rules["long_platforms"]:
        return "long"
    if p in rules.get("other_platforms", []) or not p:
        return "other"
    return "short"


def _v(r, name):
    v = r.get(name)
    return "" if v is None else str(v)


LONG_TYPES = sorted(typedict.LONG_TYPES)


def _side(pats, text):
    """HiFi / CLR 两个正则只命中一边时返回 'HiFi' 或 'CLR', 否则 None."""
    h, c = pats["HiFi"].search(text), pats["CLR"].search(text)
    if h and not c:
        return "HiFi"
    if c and not h:
        return "CLR"
    return None


def long_type(r, td=None):
    """长读长类型 -> (long_type_derived, long_type_rule_derived); 取第一个命中的规则, 规则与顺序都在类型字典
    long_read 段 (docs/typedict.md). HiFi / CLR / PacBio_unknown / ONT / short_read / other_strategy.
    只读 RunInfo + annotate 的列, 无网络."""
    td = td or typedict.load()
    lr = td["long_read"]
    pats = typedict.compiled(td)
    strat, src, sel = _v(r, "LibraryStrategy").upper(), _v(r, "LibrarySource").upper(), _v(r, "LibrarySelection")
    plat, model = _v(r, "Platform").upper(), _v(r, "Model").strip()
    ml = model.lower()
    if (src not in {x.upper() for x in lr["sources"]} or strat not in {x.upper() for x in lr["strategies"]}
            or sel.strip().lower() in {x.lower() for x in lr["exclude_selections"]}):
        return "other_strategy", f"strategy={strat} source={src} selection={sel}"
    if plat in lr["ont_platforms"]:
        return "ONT", f"platform={plat}"
    if plat not in lr["pacbio_platforms"]:
        return "short_read", f"platform={plat}"
    if any(s in ml for s in lr["short_models"]):
        return "short_read", f"model={model} (短读长型号)"
    for step in lr["order"]:
        if step == "file":
            files = _v(r, "original_files").lower()
            s = _side(pats["file"], files) if files else None
            if s:
                return s, f"file:{_v(r, 'original_files')}"
        elif step == "model":
            if ml in lr["models"]:
                return lr["models"][ml], f"model={model}"
        elif step == "text":
            text = " ".join(_v(r, c) for c in lr["text_fields"])
            s = _side(pats["text"], text.lower())
            if s:
                return s, f"text:{s}"
        elif step == "bytes_per_base":
            size, bases = num(r.get("size_MB")), num(r.get("bases"))
            if size > 0 and bases > 0:
                bpb = size * 1048576 / bases
                for x in lr["bytes_per_base"]:
                    if ml != x["model"].lower():
                        continue
                    if ("min" in x and bpb >= x["min"]) or ("max" in x and bpb < x["max"]):
                        cond = f">= {x['min']}" if "min" in x else f"< {x['max']}"
                        return x["type"], f"bytes_per_base={bpb:.3f} ({x['model']} {cond})"
    return "PacBio_unknown", "no signal"


def split_empty(rows):
    """按 bases == 0 (或空) 拆成 (有数据的 run, 空 run). 只看 bases, 不看 size_MB (<1 MB 的小文库 size_MB 取整为 0 也是正常的)."""
    ok, empty = [], []
    for r in rows:
        (empty if num(r.get("bases")) == 0 else ok).append(r)
    return ok, empty


def empty_notice(empty, where):
    """bases == 0 的提醒文字 (列表); 空则返回 []. where = 被排除出哪里 (如 'dist 统计和下载候选')."""
    if not empty:
        return []
    bp = {}
    for r in empty:
        k = _v(r, "BioProject_derived") or _v(r, "BioProject") or _v(r, "input_bioproject") or "(无 BioProject)"
        bp[k] = bp.get(k, 0) + 1
    top = sorted(bp.items(), key=lambda x: (-x[1], x[0]))
    return [f"提醒: {len(empty)} 个 run 的 bases=0 (RunInfo 无碱基数), 已排除出 {where}; 涉及 {len(bp)} 个 BioProject: "
            + " ".join(f"{k}({n})" for k, n in top),
            "  bases=0 可能是空壳占位, 也可能是 ENA 尚未同步完的项目, 请人工扫一眼; 清单见 lists/empty_runs.tsv (table 步骤)"]


def add_long_type(rows, td=None):
    """每行加 long_type_derived / long_type_rule_derived (返回新行列表, 不改输入)."""
    out = []
    for r in rows:
        r = dict(r)
        r["long_type_derived"], r["long_type_rule_derived"] = long_type(r, td)
        out.append(r)
    return out


def _sc_compiled(td):
    sc = td["single_cell"]
    return [re.compile(x, re.I) for x in sc["patterns"]], re.compile(sc["ignore_pattern"], re.I)


def _text_hit(r, fields, patterns):
    """字段依次找正则 (大小写不敏感) -> (字段名, 命中文本) 或 None."""
    for c in fields:
        for p in patterns:
            m = re.search(p, _v(r, c), re.I)
            if m:
                return c, m.group(0)
    return None


def _up(xs):
    return {x.upper() for x in xs}


def assay_needs_text(r, td=None):
    """该 run 判 assay_type 是否需要标题 / 摘要 (供下载预设决定要不要补取注释)."""
    td = td or typedict.load()
    return _v(r, "LibrarySource").upper() in _up(td["rad_seq"]["sources"]) \
        and _v(r, "LibraryStrategy").upper() not in _up(td["rad_seq"]["exclude_strategies"]) \
        or _v(r, "LibraryStrategy").upper() in _up(td["methylation"]["text_strategies"])


def assay_type(r, td=None):
    """DNA 测序实验类型 -> (assay_type_derived, assay_type_rule_derived): methylation / RAD-seq / ''.
    级联 (字典 methylation, rad_seq): methylation (策略 > 文本) 先于 RAD-seq (策略 > 文本 > 建库选择).
    只看本行的值, 不读旧派生列. Hi-C 仍由 LibraryStrategy 记入 category_derived, 并被 rad_seq 排除. 无网络."""
    td = td or typedict.load()
    strat, src, sel = _v(r, "LibraryStrategy").upper(), _v(r, "LibrarySource").upper(), _v(r, "LibrarySelection").upper()
    me = td["methylation"]
    if strat in _up(me["strategies"]):
        return "methylation", f"LibraryStrategy={_v(r, 'LibraryStrategy')}"
    if src in _up(me["text_sources"]) and strat in _up(me["text_strategies"]):
        hit = _text_hit(r, me["text_fields"], me["patterns"])
        if hit:
            return "methylation", f"text:{hit[0]}~{hit[1]}"
    rs = td["rad_seq"]
    if src not in _up(rs["sources"]) or strat in _up(rs["exclude_strategies"]):
        return "", ""
    if strat in _up(rs["strategies"]):
        return "RAD-seq", f"LibraryStrategy={_v(r, 'LibraryStrategy')}"
    hit = _text_hit(r, rs["text_fields"], rs["patterns"])
    if hit:
        return "RAD-seq", f"text:{hit[0]}~{hit[1]}"
    if strat in _up(rs["selection_strategies"]) and sel in _up(rs["selections"]):
        return "RAD-seq", f"LibrarySelection={_v(r, 'LibrarySelection')}"
    return "", ""


def add_assay_type(rows, td=None):
    """每行加 assay_type_derived / assay_type_rule_derived (返回新行列表, 总是重判)."""
    out = []
    for r in rows:
        r = dict(r)
        r["assay_type_derived"], r["assay_type_rule_derived"] = assay_type(r, td)
        out.append(r)
    return out


def rna_type(r, td=None):
    """转录组类型 -> (rna_type_derived, rna_type_rule_derived): spatial_RNA / scRNA / long_RNA / bulk_RNA / non_RNA.
    单细胞按字典 single_cell 的级联 (source > text > attribute) 取首个命中; 判别只看本行的值, 不读旧派生列,
    所以换字典 (--type-dict) 后重判结果随之改变. 无网络."""
    td = td or typedict.load()
    sc = td["single_cell"]
    strat, src = _v(r, "LibraryStrategy").upper(), _v(r, "LibrarySource").upper()
    sp = td["spatial_rna"]
    if strat in {x.upper() for x in sp["strategies"]}:     # 空间转录组先判 (防 10x Visium 被单细胞规则抢走)
        hit = _text_hit(r, sp["text_fields"], sp["patterns"])
        if hit:
            return "spatial_RNA", f"text:{hit[0]}~{hit[1]}"
    in_strat = strat in {x.upper() for x in sc["strategies"]}
    pats, ignore = _sc_compiled(td)
    for step in sc["order"]:
        if step == "source" and src in {x.upper() for x in sc["sources"]}:
            return "scRNA", f"LibrarySource={_v(r, 'LibrarySource')}"
        if not in_strat:
            continue
        if step == "text":
            for c in sc["text_fields"]:
                for p in pats:
                    m = p.search(_v(r, c))
                    if m:
                        return "scRNA", f"text:{c}~{m.group(0)}"
        elif step == "attribute":
            for c in sc["attribute_columns"]:
                v = _v(r, c).strip()
                if v and not ignore.match(v):
                    return "scRNA", f"attribute:{c}={v}"
    if not in_strat:
        return "non_RNA", f"strategy={strat}"
    if platform_type(_v(r, "Platform"), {"long_platforms": td["platforms"]["long"],
                                         "other_platforms": td["platforms"]["other"]}) == "long":
        return "long_RNA", f"platform={_v(r, 'Platform')}"
    return "bulk_RNA", "no single-cell signal"


def add_rna_type(rows, td=None):
    """每行加 rna_type_derived / rna_type_rule_derived (返回新行列表, 总是重判, 不复用旧值)."""
    out = []
    for r in rows:
        r = dict(r)
        r["rna_type_derived"], r["rna_type_rule_derived"] = rna_type(r, td)
        out.append(r)
    return out


def classify_runs(rows, rules):
    """每行加 platform_type_derived / sample_key_derived / sample_total_Gb_derived / category_derived /
    category_rule_derived; 返回新行列表 (不改输入)."""
    meta = {x.upper() for x in rules["metagenomic_sources"]}
    out, keys = [], []
    for r in rows:
        r = dict(r)
        strat, src = _v(r, "LibraryStrategy").upper(), _v(r, "LibrarySource").upper()
        r["platform_type_derived"] = platform_type(_v(r, "Platform"), rules)
        r["sample_key_derived"] = _v(r, "BioSample").strip() or _v(r, "Run")
        # RunInfo 的 BioProject 可能为空 (Polynoidae 51 个 DRR), 用 SRA XML 的 STUDY 补 (同 kingfisher)
        r["BioProject_derived"] = _v(r, "BioProject").strip() or _v(r, "bioproject").strip()
        # LibrarySelection=PCR 不排除: Annelida 实测 WGS+PCR 多为 genome skimming / 基因组数据, 只在 QC 提示
        gs = "WGS" if strat in GENOMIC_STRATEGIES else strat     # 同一 BioSample 的 WGS+WGA 合计数据量
        excluded = gs == "WGS" and src in meta
        gb = num(r.get("bases")) / 1e9
        out.append(r)
        keys.append(((r["sample_key_derived"], gs, r["platform_type_derived"]), gb, excluded))
    total = {}
    for k, gb, excluded in keys:
        total.setdefault(k, []).append(0 if excluded else gb)
    total = {k: math.fsum(v) for k, v in total.items()}
    hi = rules["shallow_max_gb"]      # 二代 WGS/WGA 只按 shallow_max_gb 二分 (low_data_WGS 已取消)
    for r, (k, gb, excluded) in zip(out, keys):
        g = round(gb if excluded else total[k], 3)
        r["sample_total_Gb_derived"] = g
        s, t, raw = k[1], k[2], _v(r, "LibraryStrategy")
        sn = "WGA(as WGS)" if raw.upper() == "WGA" else "WGS"
        if excluded:
            c, w = "WGS_metagenomic", f"{sn} & {_v(r, 'LibrarySource').upper()} -> WGS_metagenomic"
        elif s == "WGS" and t == "long":
            c, w = "long_read_WGS", f"{sn} & {_v(r, 'Platform')} -> long_read_WGS"
        elif s == "WGS" and t == "short":
            if g < hi:
                c, rng = "shallow_WGS", f"< {hi:g}"
            else:
                c, rng = "deep_WGS", f">= {hi:g}"
            w = f"{sn} & {_v(r, 'LibrarySelection').upper()} & short & {g:.2f} Gb {rng} -> {c}"
        elif s == "RNA-SEQ" and t == "long":
            c, w = "long_read_RNA", "RNA-Seq & long -> long_read_RNA"
        else:
            c, w = raw or "unknown", f"LibraryStrategy={raw}"
        r["category_derived"], r["category_rule_derived"] = c, w
        # 能否拼线粒体基因组 (经验阈值, 未确证): 仅对非宏基因组的 WGS/WGA (短读长或长读长) 判, 其余 na
        mt = float(rules.get("mt_min_gb", 2))
        if s == "WGS" and not excluded and t in ("short", "long"):
            r["mt_assembly_derived"] = "likely" if g >= mt else "unlikely"
        else:
            r["mt_assembly_derived"] = "na"
    return out


_QUAL = [("sp.", re.compile(r"(?:^|\s)sp(?:\.|\s|$)")), ("cf.", re.compile(r"(?:^|\s)cf(?:\.|\s|$)")),
         ("aff.", re.compile(r"(?:^|\s)aff(?:\.|\s|$)"))]
SPECIES_RANKS = {"species", "subspecies", "varietas", "forma", "strain", "isolate"}


def id_level(row):
    """-> (id_level_derived, id_qualifier_derived). 级别: species / genus / family / higher;
    名称带 sp. 的只算到属 (NCBI 常把 'Genus sp. XYZ' 标成 species 级), cf./aff. 仍算种并标出限定词.
    NCBI 原名与原阶元列不改."""
    name = _v(row, "ScientificName") or _v(row, "species")     # taxonomy.tsv 没有 ScientificName 列, 种列即名称
    qual = next((q for q, rx in _QUAL if rx.search(name)), "")
    species, genus, family = _v(row, "species"), _v(row, "genus"), _v(row, "family")
    rank = _v(row, "rank_derived")
    if species and (rank in SPECIES_RANKS or not rank) and qual != "sp.":
        return "species", qual
    if genus:
        return "genus", qual
    if family:
        return "family", qual
    return "higher", qual


def add_id_level(rows):
    for r in rows:
        r["id_level_derived"], r["id_qualifier_derived"] = id_level(r)
    return rows


def _join(xs):
    out = []
    for x in xs:
        x = "" if x is None else str(x)
        if x and x != "nan" and x not in out:
            out.append(x)
    return ";".join(out)


def _first(xs):
    for x in xs:
        if x is not None and str(x) not in ("", "nan"):
            return x
    return ""


def _groups(rows, key):
    g = {}
    for r in rows:
        g.setdefault(key(r), []).append(r)
    return g


SAMPLE_COLS = ["sample_key_derived", "category_derived", "TaxID", "ScientificName", "BioProject", "BioSample",
               "n_runs", "total_Gb", "Platform", "LibraryLayout", "runs"]


def summarize_samples(rows, cols):
    """一行一个 样本 × 数据类型 (挑选用). cols = 总表列名 (决定带哪些阶元/样本信息列). -> (cols, rows)"""
    extra = [c for c in LINEAGE + SAMPLE_INFO if c in cols]
    out = []
    for (key, cat), g in _groups(rows, lambda r: (r["sample_key_derived"], r["category_derived"])).items():
        r = {"sample_key_derived": key, "category_derived": cat, "n_runs": len(g),
             "total_Gb": round(math.fsum(num(x.get("bases")) / 1e9 for x in g), 3),
             "runs": _join(x.get("Run") for x in g), "Platform": _join(x.get("Platform") for x in g),
             "LibraryLayout": _join(x.get("LibraryLayout") for x in g)}
        for c in ["TaxID", "ScientificName", "BioSample"] + extra:
            r[c] = _first(x.get(c) for x in g)
        r["BioProject"] = _first(x.get("BioProject_derived") or x.get("BioProject") for x in g)
        out.append(r)
    return SAMPLE_COLS + extra, out


def ordered_categories(cats):
    cats = list(dict.fromkeys(cats))
    return [c for c in CATEGORY_ORDER if c in cats] + sorted(c for c in cats if c not in CATEGORY_ORDER)


def summarize_species(samples, tax_cols, taxonomy):
    """一行一个 TaxID: 阶元 + 各数据类型的样本数与 Gb. -> (cols, rows)"""
    if not samples:
        return ["TaxID", "ScientificName"] + LINEAGE, []
    lin = [c for c in LINEAGE if c in tax_cols] if taxonomy else []
    tax = {}
    for t in taxonomy:
        tax.setdefault(str(t.get("TaxID", "")), t)
    by = _groups(samples, lambda r: re.sub(r"\.0$", "", str(r.get("TaxID", ""))))
    cats = ordered_categories(r["category_derived"] for r in samples)
    out = []
    for tid, g in by.items():
        r = {"TaxID": tid, "ScientificName": g[0].get("ScientificName", "")}
        r.update({c: tax.get(tid, {}).get(c, "") for c in lin})
        for cat in cats:
            gc = [x for x in g if x["category_derived"] == cat]
            r[f"{cat}_samples"] = len(gc)
            r[f"{cat}_Gb"] = round(math.fsum(num(x.get("total_Gb")) for x in gc), 3)
        out.append(r)
    cols = ["TaxID", "ScientificName"] + lin + [f"{c}_{k}" for c in cats for k in ("samples", "Gb")]
    return cols, out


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


LONG_GENOMIC = ("HiFi", "CLR", "ONT", "PacBio_unknown")
DIST_ORDER = ["shallow_WGS", "deep_WGS", "HiFi", "CLR", "PacBio_unknown", "ONT", "bulk_RNA", "scRNA", "spatial_RNA", "long_RNA", "Hi-C",
              "methylation", "RAD-seq", "RAD-Seq", "AMPLICON", "WGS_metagenomic"]


def dist_type(r):
    """一行 run 的分布数据类型: 长读长基因组 -> long_type_derived (HiFi/CLR/ONT/PacBio_unknown), 长读长转录组 -> long_RNA."""
    at = r.get("assay_type_derived", "")
    if at:       # methylation / RAD-seq (字典 methylation / rad_seq 判定) 优先于策略名
        return at
    lt = r.get("long_type_derived", "")
    if lt in LONG_GENOMIC:
        return lt
    cat = r.get("category_derived", "")
    if cat == "RNA-Seq":     # 短读长转录组按 rna_type_derived 拆 (字典 single_cell 判定)
        rt = r.get("rna_type_derived")
        return rt if rt in ("scRNA", "spatial_RNA") else "bulk_RNA"
    return "long_RNA" if cat == "long_read_RNA" else cat



TYPE_ALIASES = {"RNA": ["bulk_RNA", "scRNA", "spatial_RNA", "long_RNA"], "WGS": ["shallow_WGS", "deep_WGS"],
                "long-read": list(LONG_GENOMIC), "short-RNA": ["bulk_RNA", "scRNA", "spatial_RNA"], "sc-RNA": ["scRNA"]}
ORDERS = ("largest", "smallest", "random", "newest", "first")
GROUP_BYS = ("species-project", "species", "project")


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
    from .exceptions import UsageError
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


def select_samples(runs, cols, types, platforms, layout, top, per="sample", order="largest", seed=None,
                   group_by="species-project", max_per_project=None, min_gb=None, max_gb=None):
    """从 table.tsv 的 run 行挑选. 先按细类型/平台/布局/Gb 区间过滤, 再按 group_by 分组, 组内按 order 取前 top 个.
    per=sample: 单元 = 样本 x 细类型 (Gb = total_Gb); per=run: 单元 = run (Gb = bases/1e9). -> (cols, rows)"""
    cols, units = _unit_rows(runs, cols, per)
    units = _keep(units, types, platforms, layout)
    units = [u for u in units if (min_gb is None or num(u.get("total_Gb")) >= min_gb)
             and (max_gb is None or num(u.get("total_Gb")) <= max_gb)]
    return cols, _pick(units, order, seed, group_by, top, max_per_project)
