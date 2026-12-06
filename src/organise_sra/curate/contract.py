"""L1 -> L2 的数据契约: table.tsv 是一行一个 run 的唯一权威表, 各 L2 命令只强检自己必需的列.

缺必需列时明确报错并提示重跑 table (不静默退化); 其余注释/阶元列缺失不强检 (命令内按空值处理).
"""
from ..core.exceptions import DataError
from ..core.io.tsv import read_tsv

# 命令 -> 必需列 (全部必须有)
REQUIRED = {
    "brief": ("Run", "family", "genus", "species", "id_level_derived", "category_derived"),
    "dist": ("Run", "TaxID", "family", "genus", "bases", "category_derived"),
    "result": ("Run", "family", "genus", "species", "category_derived"),
    "genome": ("Run", "TaxID", "ScientificName", "bases", "Platform", "LibraryStrategy"),
    "select": ("Run", "bases", "Platform", "LibraryLayout", "category_derived"),
}
# 命令 -> [(列组)]: 每组至少有一列
REQUIRED_ONE_OF = {
    "select": [("BioSample", "sample_key_derived")],
}


def missing_columns(cmd, cols):
    have = set(cols)
    bad = [c for c in REQUIRED.get(cmd, ()) if c not in have]
    bad += ["/".join(g) for g in REQUIRED_ONE_OF.get(cmd, ()) if not have & set(g)]
    return bad


def check_columns(cmd, cols, path):
    bad = missing_columns(cmd, cols)
    if bad:
        raise DataError(f"{path} 缺少 {cmd} 必需的列: {', '.join(bad)}; 请先重跑 organise-sra inventory --from table 重建 table.tsv")


def load_table(cmd, path):
    """读 table.tsv (或用户给的同格式表), 检查 cmd 的必需列; 返回 (列, 行)."""
    if not path.is_file():
        raise DataError(f"找不到 {path}; 请先运行 organise-sra inventory (或 table) 生成 table.tsv")
    cols, rows = read_tsv(path)
    check_columns(cmd, cols, path)
    return cols, rows
