# organise-sra

盘点某个类群在 NCBI SRA 的原始测序资源（谁测了什么、多少数据），出 Excel 总表和 run 清单，并批量下载。纯 Python 标准库，无第三方依赖。

- **元数据**：NCBI E-utilities 按 taxid 子树检索 RunInfo 与样本属性（条数与 esearch Count 核对）；BioProject → run 展开用 ENA / NCBI。
- **分类**：本地 NCBI taxdump → 缓存 → NCBI efetch 补门–种阶元；`--worms` 用 WoRMS REST 校正为海洋分类体系（异名归并、补目 / 科）。
- **数据类型**：按样本 × 策略 × 平台的碱基量规则推断（浅层 / 深度 WGS、HiFi、ONT、转录组、Hi-C……），原始 NCBI 列不改。
- **下载**：ENA / NCBI 数据源 + aria2c / axel / curl / wget（可选 kingfisher、iseq、sra-tools），断点续传，失败写清单。

## 1. 安装、更新与永久配置

```bash
pip install git+https://github.com/deyuanyang92-dev/organise_sra.git       # 安装 (Python >= 3.8)
pip install -U git+https://github.com/deyuanyang92-dev/organise_sra.git    # 更新 (开发副本: git pull && pip install -e .)
```

外部工具只在**下载**时用到，盘点不需要；全不装也能下（回退 urllib）。

| 工具 | 类别 | 用途 |
|---|---|---|
| aria2c（或 axel） | 可选加速 | 多连接下载，优先 aria2c |
| curl / wget | 兜底 | 下载 |
| pigz / gzip | 核心 | gzip 完整性检查与合并 |
| prefetch + fasterq-dump（sra-tools） | 回退 | ENA 没有该 run 的 fastq 时取 .sra 并转换 |
| kingfisher、iseq、ascp、sracat-rs | 可选 | 备选后端 / Aspera 传输 / 合并加速；kingfisher 见 [docs/kingfisher.md](docs/kingfisher.md) |

**一次性永久配置**（配置文件 `~/.config/organise_sra/config.json`；命令行参数优先于它）：

```bash
organise-sra config set ncbi.email you@example.com   # NCBI 邮箱 (必填建议)
organise-sra config set ncbi.api_key YOUR_KEY        # API key 可选, 有 key 快约 3 倍; 文件权限 0600, 显示时脱敏
organise-sra config init --detect-tools              # 生成配置, 并写入自动找到的下载工具路径
organise-sra config set tools.kingfisher /path/to/kingfisher
organise-sra config set jobs 8                       # 同时下载的 run 数
organise-sra config set output_directory /data/sra   # 默认输出目录
organise-sra config show                             # 核对: 每项标 default / config 来源
organise-sra doctor                                  # 体检: 各工具路径 / 版本 / 可用性 + 邮箱 / key 来源
```

可设的键见 `organise-sra config set -h`；`config get ncbi.api_key --reveal` 读真值；邮箱 / key 优先级与旧版兼容写法见 [docs/reference.md](docs/reference.md#配置与体检)。

## 2. 命令总览

`organise-sra <命令> -h` 看常用选项；`organise-sra download --full-help` 看 download 全部参数。读已有项目的命令用 `--name <项目名>` 或 `-o <目录>`（默认目录 `./<name>_sra/`）。

**高频主流程**

| 命令 | 干什么 | 输入 | 输出 |
|---|---|---|---|
| `inventory` | 一步盘点 runinfo→annotate→taxonomy→table→select→brief→dist；再跑即增量更新 | `--taxon` / `--taxid` / `--runs` / `-r` / `-p` / `--runinfo-file` | `<name>_sra/`：`runinfo.tsv` `table.tsv` `brief.tsv` `dist.tsv`、`reports/*.xlsx`、`lists/run_list_default.txt`、`state/runs_new.txt` |
| `select` | 按类型 / 数据量 / 每种每项目条数挑 run | `table.tsv` | `lists/run_list_<tag>.txt`、`lists/selected_<tag>.tsv` |
| `brief` `dist` `result` | 精简表 / 分布表 / 交付表 | `table.tsv`（`--worms` 另读 `worms.tsv`） | 见 3.3 |
| `worms` | 用 WoRMS 校正名称 | `taxonomy.tsv` | `worms.tsv` `worms_unmatched.txt` |
| `download` | 下载 run / 项目 / 样本 / 清单，断点续传 | 登录号、清单文件、项目目录 | `fastq/`、`download_status.tsv`、`failed_runs.txt` |
| `config` `doctor` `clean` | 配置 / 环境体检 / 删可再生中间文件 | — | — |

**底层分步与辅助**（日常不必用）

| 命令 | 干什么 | 输入 | 输出 |
|---|---|---|---|
| `runinfo` `annotate` `taxonomy` `table` | `inventory` 的单独步骤，失败可单独重跑 | 上一步的 TSV | 各自的 TSV |
| `fetch` | 只取 RunInfo，不建项目目录 | 类群 / 清单 | 一个文件 |
| `lineage` | 给 SRR 清单 / 表格补物种名与门–种阶元 | 清单 / 表 | 带阶元的表 |
| `taxa` | Run / BioProject / TaxID → 完整阶元 | 号 | 一张 TSV |
| `genome` | 全基因组组装可用数据，按物种汇总评级 | 类群 | 汇总表 |
| `tools` | `doctor` 的别名：体检 + 检查 kingfisher 与各下载方法 | — | 终端 |

## 3. 实战场景

### 3.1 获取类群元数据与增量更新（以环节动物门 Annelida 为例）

```bash
organise-sra inventory --taxon Annelida          # 首次: 全量, 输出 ./Annelida_sra/
organise-sra inventory --taxon Annelida --worms  # 同上, 并在 taxonomy 后用 WoRMS 校正 (brief / dist 采用 WoRMS 名)
# ... 隔一段时间, 在同一目录再跑 (不要换输出目录):
organise-sra inventory --taxon Annelida          # 增量: 只取 NCBI 上新增 / 修改 / 删除的记录
organise-sra download --name Annelida --runs Annelida_sra/state/runs_new.txt   # 只下本次新增的 run
organise-sra inventory --taxon Annelida --full   # 强制全量 (距上次全量超过 --full-days, 默认 30 天, 也自动全量)
```

关键文件：`Annelida_sra/reports/Annelida_SRA_<date>.xlsx`（总表，含数据类型）、`state/runs_new.txt`（本次新增 run）、`state/update_history.tsv`（每次变动记录）。

### 3.2 下载数据的 4 种方式

```bash
# 1) 登录号列表 (一行一个 SRR/ERR/DRR, 项目号可混写, 自动展开)
organise-sra download ids.txt
# 2) 按类群: download 没有 --taxon, 先盘点再下 (两步)
organise-sra inventory --taxon Polynoidae
organise-sra download --name Polynoidae          # 下 lists/run_list_default.txt (默认 shallow_WGS, deep_WGS, bulk_RNA)
# 3) BioProject: 单个或清单 (一行一个项目号)
organise-sra download PRJNA621514 -o PRJNA621514
organise-sra download bioprojects.txt
# 4) 只要某种数据类型
organise-sra download --list-types                                  # 查看 --type 支持的全部预设
organise-sra download PRJEB64071 --type hifi --dry-run -o hifi_dry  # 先看计划 (hifi_dry/lists/typed_plan.tsv)
organise-sra download PRJEB64071 --type hifi -o hifi_data           # 正式下载
# 类群里只要某类型: 先 select 再下
organise-sra select --name Polynoidae --type HiFi --tag hifi
organise-sra download --name Polynoidae --tag hifi
```

中断后重跑同一命令即续传；失败的 run 写入 `failed_runs.txt`，可直接当清单重跑。`download --type`（预设名 `wgs hifi ont rna hi-c atac amplicon` 等）与 `--max-gb` 只接受项目号或 `--runinfo-file`；`select --type` 用细分类名（`HiFi` `ONT` `shallow_WGS` `bulk_RNA` `Hi-C` …），两者不同。限量 `--max-gb`、部分下载 `--head-gb`、合并 `--merge`、限速 `--max-rate`、后端 `--backend` 见 `--full-help`。

### 3.3 表格整理、WoRMS 分类更新与清理

| 功能 | 命令 | 输入 | 输出 | 加 `--worms` 后 | 什么时候用 |
|---|---|---|---|---|---|
| 精简表 | `brief` | `table.tsv` | `brief.tsv`、`reports/<name>_brief_<date>.xlsx`：科 属 种 数据类型 登录号，一行一个 run | 科 / 属 / 种改用 WoRMS 有效名，加 `class order worms_environment name_source` 列 | 只要"哪个种有哪些登录号"，贴进别的表 |
| 分布表 | `dist` | `table.tsv` | `dist.tsv`（长表）、`dist_summary.tsv`（属级）、`reports/<name>_dist_<date>.xlsx` | 同上；种级记录按 WoRMS 有效 ID 合并异名（TaxID 用 `;` 连接） | 看类群 × 数据类型的样本数 / 数据量，写"数据现状" |
| 交付表 | `result` | `table.tsv` | `reports/<name>_result_<date>.xlsx` 和 `.tsv`：family genus species category_derived Run Gb | 名称改 WoRMS 有效名，另加 `class order worms_environment name_source` 列（名称被改动时再加 `ncbi_*` 原值列） | 给合作者 / 申请书的最终"物种 × 类型 × run"清单 |
| WoRMS 更新 | `worms` | `taxonomy.tsv` | `worms.tsv`、`worms_unmatched.txt` | —（本身就是它的数据源；`--marine-only` 只匹配海洋种） | 异名归并到有效名、补目 / 科、标出与 NCBI 科不一致处；`inventory --worms` 会自动跑 |
| 清理 | `clean` | 项目目录 | 删 `table.tsv` `samples.tsv` `species_summary.tsv` `state/table.stamp.json` | — | 收尾省空间；保留增量要读的文件和全部结果；先 `--dry-run` |

`--worms` 只对 `worms_resolution` 为 accepted / synonym_resolved 的记录改名；no_match、ambiguous、跨门（phylum_mismatch）等一律保留 NCBI 原名，原因记在 `name_source`。非海洋种只在 `worms_environment` 标出，不过滤。不加 `--worms` 时输出与以前一致，`table` 总表始终是 NCBI 原名。

典型串联：

```bash
organise-sra inventory --taxon Opheliidae                          # 盘点 (已自动出 brief 与 dist)
organise-sra worms --name Opheliidae                               # 先跑 WoRMS (或一步: inventory --taxon Opheliidae --worms)
organise-sra result --name Opheliidae --worms --report-dir result  # brief / dist 同样加 --worms 重出
organise-sra clean --name Opheliidae --dry-run                     # 确认后去掉 --dry-run
```

更多规则与字段（数据类型判别、输出目录、WoRMS 匹配）：[docs/reference.md](docs/reference.md) · 设计：[docs/design.md](docs/design.md) · [类型字典](docs/typedict.md) · [kingfisher](docs/kingfisher.md) · [性能对比](docs/benchmark.md)

## License

MIT
