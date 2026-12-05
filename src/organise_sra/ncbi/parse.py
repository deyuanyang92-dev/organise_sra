"""NCBI 响应的纯解析函数 (无网络, 便于离线测试)."""
import csv
import io
import xml.etree.ElementTree as ET


def xml_root(text):
    """标准库解析 NCBI XML. 先拒绝 <!ENTITY 声明 (实体膨胀攻击的唯一入口, NCBI 响应从不含),
    而标准库 ElementTree 本身不加载外部实体/DTD, 因此不需要 defusedxml."""
    if "<!ENTITY" in text:
        raise ValueError("XML 含实体声明 (<!ENTITY), 拒绝解析")
    return ET.fromstring(text)


def parse_runinfo(text):
    """SraRunInfo CSV -> [dict]; 去 BOM、空行和重复表头行 (分页拼接/网页导出常见)."""
    text = text.lstrip("﻿")
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        run = (r.get("Run") or "").strip()
        if run and run != "Run":
            rows.append({k.lstrip("﻿"): (v or "") for k, v in r.items() if k is not None})
    return rows


def _text(el, path):
    x = el.find(path)
    return (x.text or "").strip() if x is not None and x.text else ""


def _protocol(pkg):
    """LIBRARY_CONSTRUCTION_PROTOCOL: 先取 LIBRARY_DESCRIPTOR 里的, 没有再取 EXPERIMENT_ATTRIBUTE 里同名 TAG 的."""
    x = _text(pkg, "EXPERIMENT/DESIGN/LIBRARY_DESCRIPTOR/LIBRARY_CONSTRUCTION_PROTOCOL")
    if x:
        return x
    for a in pkg.findall("EXPERIMENT/EXPERIMENT_ATTRIBUTES/EXPERIMENT_ATTRIBUTE"):
        if _text(a, "TAG") == "LIBRARY_CONSTRUCTION_PROTOCOL" and _text(a, "VALUE"):
            return _text(a, "VALUE")
    return ""


def parse_sra_packages(xml):
    """efetch db=sra 完整 XML -> 每个 RUN 一行 (仿 kingfisher annotate 字段; 不取联系人姓名/邮箱).

    样本属性 TAG -> 列名 (原样); 无 VALUE 的跳过; 与已有字段重名的加前缀 sample_.
    """
    import json
    rows = []
    for pkg in xml_root(xml).iter("EXPERIMENT_PACKAGE"):
        org = pkg.find("Organization")
        links = []
        for x in pkg.findall("STUDY/STUDY_LINKS/STUDY_LINK/XREF_LINK"):
            links.append({"db": _text(x, "DB").lower(), "id": _text(x, "ID")})
        for x in pkg.findall("STUDY/STUDY_LINKS/STUDY_LINK/URL_LINK"):
            links.append({"label": _text(x, "LABEL"), "url": _text(x, "URL")})
        d = {
            "experiment_title": _text(pkg, "EXPERIMENT/TITLE"),
            "design_description": _text(pkg, "EXPERIMENT/DESIGN/DESIGN_DESCRIPTION"),
            "study_title": _text(pkg, "STUDY/DESCRIPTOR/STUDY_TITLE"),
            "study_abstract": _text(pkg, "STUDY/DESCRIPTOR/STUDY_ABSTRACT").replace("\r", ""),
            "study_links": json.dumps(links, ensure_ascii=False) if links else "",
            "organisation": _text(org, "Name") if org is not None else "",
            "organisation_department": _text(org, "Address/Department") if org is not None else "",
            "organisation_country": _text(org, "Address/Country") if org is not None else "",
            "bioproject": _text(pkg, 'STUDY/IDENTIFIERS/EXTERNAL_ID[@namespace="BioProject"]'),
            "sample_title": _text(pkg, "SAMPLE/TITLE"),
            "sample_description": _text(pkg, "SAMPLE/DESCRIPTION"),
            "sample_alias": (pkg.find("SAMPLE").get("alias", "") if pkg.find("SAMPLE") is not None else ""),
            "number_of_runs_for_sample": str(len(pkg.findall("RUN_SET/RUN"))),
            "library_protocol": _protocol(pkg),
        }
        for a in pkg.findall("SAMPLE/SAMPLE_ATTRIBUTES/SAMPLE_ATTRIBUTE"):
            tag, val = _text(a, "TAG"), a.find("VALUE")
            if not tag or val is None or val.text is None:
                continue
            key = tag if (tag not in d or (tag == "sample_description" and not d[tag])) and tag != "Run" \
                else "sample_" + tag
            d[key] = val.text.strip()
        for run in pkg.findall("RUN_SET/RUN"):
            files = [f.get("filename", "") for f in run.findall('SRAFiles/SRAFile[@supertype="Original"]')]
            rows.append({"Run": run.get("accession", ""), **d, "original_files": ";".join(x for x in files if x)})
    return rows


RANKS = ("phylum", "class", "order", "family", "genus", "species")


def norm_taxid(s):
    """'46593.0' / ' 46593 ' -> '46593'; 空值 -> ''."""
    s = str(s or "").strip()
    if s.lower() in ("", "nan", "none"):
        return ""
    return s[:-2] if s.endswith(".0") else s


LINEAGE_RANKS = ("domain", "kingdom", "phylum", "class", "order", "family", "genus", "species")


def canon_rank(rank):
    """NCBI 2025 起把 superkingdom 改名 domain; 两种写法都归到 domain, 其余原样."""
    return "domain" if rank == "superkingdom" else rank


def parse_taxonomy_records(xml):
    """efetch db=taxonomy XML -> [{taxid, name, rank, lineage {domain…species}, genetic_code, mito_genetic_code,
    aka [已合并的旧 TaxID]}]; 阶元名取该节点自身与祖先, 自身优先 (与 efetch LineageEx + 自身的顺序一致)."""
    out = []
    for t in xml_root(xml).findall("Taxon"):
        lin = {}
        for x in t.findall("LineageEx/Taxon") + [t]:
            r = canon_rank(x.findtext("Rank", ""))
            if r in LINEAGE_RANKS:
                lin[r] = x.findtext("ScientificName", "")
        out.append({"taxid": t.findtext("TaxId", ""), "name": t.findtext("ScientificName", ""),
                    "rank": t.findtext("Rank", ""), "lineage": lin,
                    "genetic_code": t.findtext("GeneticCode/GCId", ""),
                    "mito_genetic_code": t.findtext("MitoGeneticCode/MGCId", ""),
                    "aka": [a.text for a in t.findall("AkaTaxIds/TaxId") if a.text]})
    return out


def parse_taxonomy_xml(xml):
    """efetch db=taxonomy XML -> [{TaxID, rank_derived, phylum…species}]; 已合并的旧 taxid (AkaTaxIds) 也各给一行."""
    rows = []
    for t in parse_taxonomy_records(xml):
        r = {"TaxID": t["taxid"], "rank_derived": t["rank"], **{k: t["lineage"].get(k, "") for k in RANKS}}
        rows.append(r)
        rows += [{**r, "TaxID": aka} for aka in t["aka"]]
    return rows
