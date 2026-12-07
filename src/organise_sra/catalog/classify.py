"""数据类型派生 (NCBI 无"浅层"字段, 按样本数据量推断) + 样本/物种汇总 + 下载清单筛选. 纯函数, 无网络."""
import functools
import json
import math
import re
from pathlib import Path

from ..core.io.tsv import num
from ..taxonomy.names import id_level
from ..taxonomy.names import val as _v
from . import typedict
from .categories import CATEGORY_ORDER

HERE = Path(__file__).resolve().parent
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
        elif s == "WGS" and t == "other":       # CAPILLARY 等非高通量平台: 不当二代 WGS, 也不并入 AMPLICON
            c, w = "WGS_other_platform", f"{sn} & {_v(r, 'Platform')} (non-high-throughput) -> WGS_other_platform"
        elif s == "RNA-SEQ" and t == "long":
            c, w = "long_read_RNA", "RNA-Seq & long -> long_read_RNA"
        else:
            c, w = raw or "unknown", f"LibraryStrategy={raw}"
        r["category_derived"], r["category_rule_derived"] = c, w
        # 提示用标记, 不改分类: WGS/WGA 却标 TRANSCRIPTOMIC 来源 (多为登记错误或 RNA 数据误标)
        r["qc_flag_derived"] = "WGS_with_TRANSCRIPTOMIC_source" if gs == "WGS" and src in TRANSCRIPTOMIC_SOURCES else ""
        # 能否拼线粒体基因组 (经验阈值, 未确证): 仅对非宏基因组的 WGS/WGA (短读长或长读长) 判, 其余 na
        mt = float(rules.get("mt_min_gb", 2))
        if s == "WGS" and not excluded and t in ("short", "long"):
            r["mt_assembly_derived"] = "likely" if g >= mt else "unlikely"
        else:
            r["mt_assembly_derived"] = "na"
    return out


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


OTHER_RNA_STRATEGIES = ("EST", "FL-cDNA", "miRNA-Seq", "ssRNA-seq")     # 与 typedict presets.other-rna 一致 (tests/test_other_types.py 核对)
OTHER_RNA = "other_RNA"
TRANSCRIPTOMIC_SOURCES = ("TRANSCRIPTOMIC", "TRANSCRIPTOMIC SINGLE CELL")
LONG_GENOMIC = ("HiFi", "CLR", "ONT", "PacBio_unknown")
DIST_ORDER = ["shallow_WGS", "deep_WGS", "HiFi", "CLR", "PacBio_unknown", "ONT", "bulk_RNA", "scRNA", "spatial_RNA", "long_RNA", "Hi-C",
              "methylation", "RAD-seq", "RAD-Seq", "AMPLICON", "WGS_metagenomic", "WGS_other_platform", OTHER_RNA]


COARSE_ORDER = ["shallow_WGS", "deep_WGS", "long_read_WGS", "RNA-Seq_unsplit", "scRNA", "long_RNA", "Hi-C", "AMPLICON",
                "WGS_metagenomic", "WGS_other_platform", "RAD-seq", "methylation", OTHER_RNA]
# 粗口径只按 LibraryStrategy 归并 (不依赖 annotate); 原值视角用 stats --mode raw
COARSE_MERGE = {**{s.upper(): "RAD-seq" for s in ("GBS", "RAD-Seq")},
                **{s.upper(): OTHER_RNA for s in OTHER_RNA_STRATEGIES},
                **{s.upper(): "methylation" for s in ("Bisulfite-Seq", "MeDIP-Seq", "MBD-Seq", "MRE-Seq")}}
RNA_UNSPLIT = "RNA-Seq_unsplit"


@functools.lru_cache(maxsize=None)
def _single_cell_sources():
    return frozenset(x.upper() for x in typedict.load()["single_cell"]["sources"])


def coarse_type(r):
    """粗口径数据类型: 只用 RunInfo 自带列 (无 annotate): category_derived 为准; 短读长 RNA-Seq 仅当 LibrarySource
    属单细胞来源才记 scRNA, 其余记 RNA-Seq_unsplit (bulk / 空间 / 疑似单细胞不拆); 长读长基因组不分 HiFi/CLR/ONT."""
    cat = r.get("category_derived", "")
    if cat == "RNA-Seq":
        return "scRNA" if _v(r, "LibrarySource").upper() in _single_cell_sources() else RNA_UNSPLIT
    if cat == "long_read_RNA":
        return "long_RNA"
    return COARSE_MERGE.get(cat.upper(), cat)


def dist_type(r, coarse=False):
    """一行 run 的分布数据类型: 长读长基因组 -> long_type_derived (HiFi/CLR/ONT/PacBio_unknown), 长读长转录组 -> long_RNA.
    coarse=True: 粗口径 (见 coarse_type), 默认 False 行为不变."""
    if coarse:
        return coarse_type(r)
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
    if cat.upper() in {x.upper() for x in OTHER_RNA_STRATEGIES}:
        return OTHER_RNA
    return "long_RNA" if cat == "long_read_RNA" else cat
