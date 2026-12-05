"""taxonomy / taxa 共用的 TaxID->阶元 选项 (同名选项含义一致)."""


def add_taxonomy_arguments(p):
    g = p.add_argument_group("阶元来源 (本地 taxdump -> 缓存 -> NCBI)")
    g.add_argument("--taxonomy-source", choices=["auto", "local", "remote"], default="auto",
                   help="auto: taxdump (有就用) -> 缓存 -> NCBI; local: 只用 taxdump, 不联网; remote: 缓存 -> NCBI, 不读 taxdump [auto]")
    g.add_argument("--taxdump", metavar="DIR", help="NCBI taxdump 目录或 taxdump.tar.gz (也可用环境变量 "
                   "ORGANISE_SRA_TAXDUMP / TAXONKIT_DB); 不给则只用 organise-sra taxa update-taxdump 维护的副本")
    g.add_argument("--no-cache", action="store_true", help="不读本地缓存, 全部重新查询")
