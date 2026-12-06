"""数据源公共件: 回退链顺序与远程文件元组 (https 网址, md5, 字节数)."""
SOURCES = ["auto", "ena-fastq", "aws-http", "ena-sra", "sra-tools"]


SOURCE_CHAIN = ["ena-fastq", "aws-http", "ena-sra", "sra-tools"]      # --source auto 的内置回退顺序


def effective_chain(a):
    """本次下载的数据源回退链: 命令行 / 配置的单个 --source 优先 (链只有它一个); 否则 --source auto 时取配置
    native.sources (doctor --benchmark --apply 写入的实测顺序), 没配置用内置 SOURCE_CHAIN. 返回新列表."""
    src = getattr(a, "source", "auto")
    if src != "auto":
        return [src]
    return list(getattr(a, "sources", None) or SOURCE_CHAIN)
