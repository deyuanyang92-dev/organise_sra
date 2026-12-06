"""NCBI 命令行选项 -> 身份 (L1): 把 core.paths 里的 identity 搬到这里, 使 core 不再依赖 ncbi."""
from .eutils import load_identity


def identity(a):
    return load_identity(a.email, a.api_key)
