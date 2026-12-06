"""NCBI 命令行选项 -> 身份 (L1): 把 core.paths 里的 identity 搬到这里, 使 core 不再依赖 ncbi."""
import os

from .eutils import load_identity


def identity(a):
    if getattr(a, "ncbi_proxy", None):
        os.environ["ORGANISE_SRA_PROXY"] = a.ncbi_proxy
    return load_identity(a.email, a.api_key)
