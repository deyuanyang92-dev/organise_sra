"""输入源: 类群检索 / RunInfo 文件 / run 与项目清单 三组互斥, 以及项目号展开成 run.

  --taxon NAME | --taxid ID [--query 子句]      按类群子树检索 NCBI SRA
  --runinfo-file FILE                          网页导出的 SraRunInfo.csv
  --runs FILE [--column C --sheet S] / -r 号 / -p 项目号   三者可叠加

项目号 (PRJ*/SRP/ERP/DRP) 先查 NCBI SRA; NCBI 查不到 (如 ENA 上层项目) 再用 ENA filereport 得到 run 号,
然后按 run 号向 NCBI 重取 RunInfo. 展开出的行带 input_bioproject 列 (用户给的项目号), 原 BioProject 列不改.
"""
from pathlib import Path

from ..core.exceptions import DataError, UsageError
from ..core.io.intable import Ids, classify, read_ids, split_cell
from ..ncbi.eutils import EutilsError
from ..ncbi.parse import parse_runinfo

DEFAULT_MAX_RUNS = 5000
ACC_BATCH = 70            # 按 run 号 efetch 每批个数 (~1 KB, 直连不超 eutils.DIRECT_MAX)

# 选项组: (组名, [(属性, 选项名)])
SCOPES = ["organism", "all"]
METAGENOME_TXID = "408169"
TAXON_GROUP = [("taxon", "--taxon"), ("taxid", "--taxid"), ("query", "--query")]
FILE_GROUP = [("runinfo_file", "--runinfo-file")]
LIST_GROUP = [("runs", "--runs"), ("run_identifiers", "-r"), ("bioprojects", "-p")]


def add_taxon_arguments(p):
    g = p.add_argument_group("输入: 类群检索 (与 --runinfo-file、--runs/-r/-p 三选一)")
    g.add_argument("--taxon", help="类群名 (如 Polynoidae), 按 NCBI Taxonomy 子树检索")
    g.add_argument("--taxid", help="NCBI TaxID (不给则按 --taxon 解析)")
    g.add_argument("--query", help="附加的 Entrez 检索式, 与类群用 AND 连接; 须和 --taxon 或 --taxid 一起用")
    g.add_argument("--scope", choices=SCOPES, default="organism",
                   help="检索范围: organism = 只取 Organism 属于该类群子树的记录; all = 另加 \"<类群名>\"[All Fields] 命中的记录 "
                        "(差集写入 lists/runs_scope_extra.tsv; 须用 --taxon) [organism]")
    g.add_argument("--include-metagenome", action="store_true",
                   help="--scope all 时不剔除宏基因组 (默认追加 NOT txid408169[Organism:exp])")


def add_file_argument(p):
    g = p.add_argument_group("输入: RunInfo 文件")
    g.add_argument("--runinfo-file", help="网页导出的 SraRunInfo.csv; 给了就不联网取 RunInfo")


def add_list_arguments(p):
    g = p.add_argument_group("输入: run / 项目清单 (--runs、-r、-p 可叠加)")
    g.add_argument("--runs", help="run 或项目号清单 (一行一个, 有无表头均可); 或 TSV/CSV/xlsx 表, 配合 --column")
    g.add_argument("--column", help="--runs 为表格时, 号所在列 (列名或 1 起列号); 不给则自动识别")
    g.add_argument("--sheet", help="--runs 为 xlsx 时的工作表名 [第一个]")
    g.add_argument("-r", "--run-identifiers", nargs="+", help="直接给 Run (SRR/ERR/DRR)")
    g.add_argument("-p", "--bioprojects", nargs="+", help="BioProject / SRA Study 号, 展开成其全部 run")
    g.add_argument("--max-runs", type=int, default=DEFAULT_MAX_RUNS,
                   help=f"单个项目展开的 run 数超过此值时停止, 防止误展开 [{DEFAULT_MAX_RUNS}]")


def organism_term(taxid, query=None):
    """类群子树检索式 (scope=organism)."""
    return f"txid{taxid}[Organism:exp]" + (f" AND ({query})" if query else "")


def scope_term(taxid, taxon, scope="organism", include_metagenome=False, query=None):
    """-> 检索式. all: (txid OR "名"[All Fields]) [NOT 宏基因组], 括号保证 Entrez 自左向右求值不串."""
    if scope != "all":
        return organism_term(taxid, query)
    if not taxon:
        raise UsageError("--scope all 须用 --taxon 给类群名 (用于 [All Fields] 检索)")
    core = f'(txid{taxid}[Organism:exp] OR "{taxon}"[All Fields])'
    if not include_metagenome:
        core += f" NOT txid{METAGENOME_TXID}[Organism:exp]"
    return f"({core}) AND ({query})" if query else core


def add_source_arguments(p):
    add_taxon_arguments(p)
    add_file_argument(p)
    add_list_arguments(p)


def _used(a, group):
    return [opt for attr, opt in group if getattr(a, attr, None)]


def check(a, need=False):
    """只看参数, 不碰文件和网络: 三组互斥 (冲突时两个选项都列出); --query 须配类群; need 时至少要有一个输入源."""
    t, f, li = _used(a, TAXON_GROUP), _used(a, FILE_GROUP), _used(a, LIST_GROUP)
    if getattr(a, "scope", "organism") == "all" and (f or li):
        raise UsageError("--scope all 只用于类群检索 (--taxon), 不能配 --runinfo-file / --runs / -r / -p")
    if t == ["--query"] and not (f or li):
        raise UsageError("--query 须和 --taxon 或 --taxid 一起用")
    used = [g for g in (t, f, li) if g]
    if len(used) > 1:
        raise UsageError(f"{used[0][0]} 与 {used[1][0]} 不能同时使用: 类群检索 (--taxon/--taxid/--query)、"
                         "--runinfo-file、清单 (--runs/-r/-p) 三选一")
    if need and not used:
        raise UsageError("没有输入源: 请给 --taxon/--taxid、--runinfo-file 或 --runs/-r/-p 之一")


def read_inputs(a):
    """--runs 文件 + -r + -p 合并 -> Ids; 非法输入 UsageError (退出码 2), 清单文件不存在 DataError."""
    ids = Ids()
    if getattr(a, "runs", None):
        path = Path(a.runs)
        if not path.exists():
            raise DataError(f"找不到 run 清单 {path} (相对当前目录 {Path.cwd()})")
        got = read_ids(path, getattr(a, "column", None), getattr(a, "sheet", None))
        for bucket, new in ((ids.runs, got.runs), (ids.projects, got.projects), (ids.invalid, got.invalid)):
            bucket += [x for x in new if x not in bucket]
    for x in (getattr(a, "run_identifiers", None) or []) + (getattr(a, "bioprojects", None) or []):
        classify(split_cell(x), ids)
    if ids.invalid:
        raise UsageError(f"{len(ids.invalid)} 个输入不是 Run (SRR/ERR/DRR) 或 PRJ*/SRP/ERP/DRP/SAM*/SRS/ERS/DRS 号: "
                         + " ".join(ids.invalid[:10]) + (" ..." if len(ids.invalid) > 10 else ""))
    return ids


def preflight(ns, need=False):
    """cli 在建任何文件之前调用: 参数互斥与清单合法性 (rc=2) 都在这里挡掉."""
    check(ns, need)
    if any(getattr(ns, attr, None) for attr, _ in LIST_GROUP):
        read_inputs(ns)


def _runinfo_rows(eu, runs):
    """按 run 号取 RunInfo (每批 ACC_BATCH 个, 批间并行)."""
    runs = list(runs)
    rows = []
    for page in eu.map_parallel(lambda b: eu.efetch_ids("sra", b, rettype="runinfo", retmode="text"),
                                [runs[i:i + ACC_BATCH] for i in range(0, len(runs), ACC_BATCH)]):
        rows += parse_runinfo(page)
    want = set(runs)
    return [r for r in rows if r.get("Run") in want]


def _too_many(acc, n, max_runs):
    return DataError(f"项目 {acc} 有 {n} 个 run/experiment, 超过 --max-runs {max_runs}; 确认要全部展开请加大该值")


def _ncbi_rows(eu, acc, max_runs):
    term = f"{acc}[BioProject]" if acc.startswith("PRJ") else f"{acc}[BioSample]" if acc.startswith("SAM") else acc
    r = eu.esearch("sra", term)
    if r["count"] == 0:
        return []
    if r["count"] > max_runs:           # experiment 数已超, run 数只会更多
        raise _too_many(acc, r["count"], max_runs)
    rows = []
    before_skipped = len(getattr(eu, "skipped", []))
    for page in eu.efetch_history("sra", r["webenv"], r["query_key"], r["count"], rettype="runinfo", retmode="text"):
        rows += parse_runinfo(page)
    if len(getattr(eu, "skipped", [])) > before_skipped:
        raise EutilsError(f"项目 {acc} 的 RunInfo 记录 NCBI 无法完整返回; 项目输入不做部分展开")
    if acc.startswith("SAM"):
        rows = [x for x in rows if x.get("BioSample") == acc]
    elif acc[1:3] == "RS":
        rows = [x for x in rows if x.get("Sample") == acc]
    elif not acc.startswith("PRJ"):
        rows = [x for x in rows if x.get("SRAStudy") == acc]
    return rows


def expand_projects(eu, projects, max_runs=DEFAULT_MAX_RUNS, progress=None):
    """项目号 -> (RunInfo 行 [带 input_bioproject], {项目号: [run]}, 查不到 run 的项目号).
    先 NCBI, 0 条再 ENA filereport 兜底; 某项目 run 数超过 max_runs 抛 DataError."""
    rows, by, empty, seen = [], {}, [], set()
    for i, acc in enumerate(projects, 1):
        if progress:
            progress(i, len(projects), acc)
        got = _ncbi_rows(eu, acc, max_runs)
        if not got:
            runs = eu.ena_runs(acc)
            if len(runs) > max_runs:
                raise _too_many(acc, len(runs), max_runs)
            got = _runinfo_rows(eu, runs) if runs else []
        runs = list(dict.fromkeys(r["Run"] for r in got if r.get("Run")))
        if len(runs) > max_runs:
            raise _too_many(acc, len(runs), max_runs)
        by[acc] = runs
        if not runs:
            empty.append(acc)
        for r in got:
            if r.get("Run") and r["Run"] not in seen:
                seen.add(r["Run"])
                rows.append({**r, "input_bioproject": acc})
    return rows, by, empty


def forward_attrs(a):
    """把输入源选项转给另一个步骤 (genome 转给 runinfo 用): 返回 {属性名: 值}, 不经 argparse."""
    out = {}
    for attr, _ in TAXON_GROUP + FILE_GROUP + [("runs", "--runs"), ("column", "--column"), ("sheet", "--sheet")]:
        if getattr(a, attr, None):
            out[attr] = getattr(a, attr)
    for attr in ("run_identifiers", "bioprojects"):
        if getattr(a, attr, None):
            out[attr] = list(getattr(a, attr))
    if getattr(a, "max_runs", None) is not None:
        out["max_runs"] = a.max_runs
    if getattr(a, "scope", "organism") != "organism":
        out["scope"] = a.scope
    if getattr(a, "include_metagenome", False):
        out["include_metagenome"] = True
    return out



