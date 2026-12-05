"""taxa: 输入号 (Run / BioProject / TaxID) -> TaxID -> 分类阶元. 三级回退: 本地 taxdump (SQLite 索引) -> 本地缓存 (SQLite) -> NCBI.

  dump.py      读 nodes/names/merged/delnodes.dmp (目录或 tar.gz), 建 SQLite 索引 (临时文件 + 原子替换); update-taxdump
  cache.py     NCBI 查询结果的本地缓存 (SQLite, 90 天)
  lineage.py   Resolver: TaxID 列表 -> 完整阶元记录 (merged 修正、deleted / not_found 区分)
  inputs.py    Run / BioProject -> TaxID (ENA 优先, 回退 NCBI RunInfo)
  command.py   organise-sra taxa 命令
"""
import os
from pathlib import Path


def cache_dir():
    """缓存目录: $ORGANISE_SRA_CACHE, 默认 ~/.cache/organise_sra."""
    return Path(os.environ.get("ORGANISE_SRA_CACHE") or Path.home() / ".cache" / "organise_sra")
