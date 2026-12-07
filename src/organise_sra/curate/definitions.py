"""stats 导出时附带的 data_type 定义表: 每个出现的类型 -> 定义、阈值、对应的 NCBI LibraryStrategy 原值.

阈值取自 rules (shallow_max_gb / mt_min_gb), 与 catalog/classify.py 的判定一致; 未登记的类型 (raw 模式下的原始策略名等)
按 "NCBI LibraryStrategy 原值" 处理.
"""
COLS = ["data_type", "definition", "threshold", "raw_strategies"]
WGS = "WGS; WGA"
RAW_DEF = "NCBI LibraryStrategy 原值, 未重分类"


def _table(hi):
    h = f"{hi:g}"
    short = "二代 (short) 平台, 按同一 BioSample 的 WGS+WGA 合计碱基"
    return {
        "shallow_WGS": (f"WGS/WGA, {short}, 合计 < {h} Gb (genome skimming)", f"sample_total_Gb < {h}", WGS),
        "deep_WGS": (f"WGS/WGA, {short}, 合计 >= {h} Gb", f"sample_total_Gb >= {h}", WGS),
        "long_read_WGS": ("WGS/WGA, 长读长平台 (不分 HiFi/CLR/ONT)", "", WGS),
        "HiFi": ("长读长基因组: PacBio HiFi/CCS (long_type_derived)", "", WGS),
        "CLR": ("长读长基因组: PacBio CLR (long_type_derived)", "", WGS),
        "PacBio_unknown": ("长读长基因组: PacBio 但无法区分 HiFi/CLR", "", WGS),
        "ONT": ("长读长基因组: Oxford Nanopore", "", WGS),
        "bulk_RNA": ("短读长 RNA-Seq, 非单细胞 / 空间 (rna_type_derived)", "", "RNA-Seq"),
        "RNA-Seq_unsplit": ("短读长 RNA-Seq, 未拆分 bulk / 空间 / 疑似单细胞 (仅粗口径)", "", "RNA-Seq"),
        "scRNA": ("RNA-Seq 且 LibrarySource 或文本命中单细胞字典", "", "RNA-Seq"),
        "spatial_RNA": ("RNA-Seq 且文本命中空间转录组字典", "", "RNA-Seq"),
        "long_RNA": ("RNA-Seq, 长读长平台 (long_read_RNA)", "", "RNA-Seq"),
        "Hi-C": ("染色质构象捕获", "", "Hi-C"),
        "methylation": ("甲基化测序 (精口径按字典 methylation 判定; 粗口径按 LibraryStrategy 归并)", "", "Bisulfite-Seq; MeDIP-Seq; MBD-Seq; MRE-Seq"),
        "RAD-seq": ("简化基因组 RAD/GBS (精口径按字典 rad_seq 判定; 粗口径按 LibraryStrategy 归并)", "", "RAD-Seq; GBS"),
        "RAD-Seq": ("简化基因组 RAD (策略名直接命中)", "", "RAD-Seq"),
        "AMPLICON": ("扩增子", "", "AMPLICON"),
        "WGS_metagenomic": ("WGS/WGA 但 LibrarySource 属宏基因组来源 (不算物种基因组)", "", WGS),
        "WGS_other_platform": ("WGS 但平台非高通量 (如 CAPILLARY)", "", "WGS"),
        "other_RNA": ("其他 RNA 类策略", "", "EST; FL-cDNA; miRNA-Seq; ssRNA-seq"),
    }


def definition_rows(types, rules, raw=False):
    """出现过的 data_type (按给定顺序) -> 定义行 (dict 列表, 列同 COLS)."""
    tbl = {} if raw else _table(rules["shallow_max_gb"])
    out = []
    for t in types:
        d, th, raw_s = tbl.get(t, (RAW_DEF, "", t))
        out.append({"data_type": t, "definition": d, "threshold": th, "raw_strategies": raw_s})
    return out
