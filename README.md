# organise_sra

盘点某个类群在 NCBI SRA 上的原始测序资源，并按需批量下载：

1. **RunInfo**：类群名（含全部下级 taxid）、SRR/ERR/DRR 列表、BioProject 号，或网页导出的 `SraRunInfo.csv` → NCBI RunInfo 原表，并核对条数（唯一 Experiment 数 = 检索条数）
2. **元数据**：实验/研究标题、研究摘要、提交单位、**样本全部属性**（采集地、经纬度、日期、凭证号、组织……），做法同 `kingfisher annotate`
3. **分类阶元**：TaxID → 门/纲/目/科/属/种（NCBI Taxonomy）
4. **数据类型**：自动区分浅层 WGS（genome skimming）、深度 WGS、长读长 WGS、转录组、Hi-C、宏基因组等
5. **Excel 总表 + 下载清单**
6. **已有 SRR 清单 / 表格 → 分类阶元**（`lineage`）
7. **全基因组组装数据整理**（`genome`）：给科 / 门 / 种，自动挑出 HiFi、PacBio、ONT、二代 WGS、Hi-C、转录组，按物种汇总数据量与覆盖度并评级
8. **批量下载**（`download`）：从 ENA / NCBI 并行下载 fastq.gz（也可用 kingfisher 后端），md5 校验、断点续跑、可限速；**`--long-read`** 按 BioProject 限量挑选 HiFi / ONT 长读长 run

下载默认不需要 kingfisher：`--source auto` 按 ENA fastq → NCBI .sra → ENA .sra → sra-tools 回退，HTTPS 文件由 aria2c / axel / curl / wget 之一下载（按 aria2c > axel > kingfisher > curl > wget > sra-tools 取第一个装了的）。kingfisher 后端的安装见 [docs/kingfisher.md](docs/kingfisher.md)；盘点各步骤不需要 kingfisher。

*English: inventory a taxon's NCBI SRA raw data (RunInfo + sample attributes + phylum–species lineage + inferred data type such as shallow vs. deep WGS), write an Excel report and run lists, and batch-download with `kingfisher get` (parallel, md5-checked, resumable); `download --long-read` picks HiFi/ONT runs per BioProject under a size cap. Pure Python standard library, no dependencies.*

## 0.7.0 不兼容 0.6

0.7.0 是一次完全重构，**不兼容 0.6.x**，没有兼容层、没有弃用别名、没有迁移命令：

- 旧命令 `all` 已删除，改名 `inventory`；位置参数 `<taxon>` 已删除，改用输入源参数（`--taxon` 等，见下）。
- 同名异义的参数已改名：`annotate --kingfisher` → `--annotations`；`download/tools --kingfisher` → `--kingfisher-bin`；`runinfo --runinfo` → `--runinfo-file`；`lineage --full` → `--with-metadata`。
- 输出目录分层（`reports/`、`lists/`、`state/`），文件位置变了。**0.6 留下的扁平目录（如 `Annelida_sra/`）不能直接续用，须重跑**（增量更新的状态在 `state/` 下，旧目录没有）。
- 解析严格：不接受参数缩写，未知参数退出码 2；`-h` 和参数错误不创建目录、不写 `run.log`。

## 安装

只需 Python ≥ 3.8，**没有任何第三方依赖**（只用标准库）。

```bash
pip install git+https://github.com/deyuanyang92-dev/organise_sra.git
# 或: git clone 后 pip install .   不安装也可: PYTHONPATH=src python3 -m organise_sra
```

**本地源码更新方式**（开发副本，可编辑安装；改源码后立即生效）：

```bash
cd organise_sra
git pull && pip install -e .
```

NCBI API key 可选（有 key 快约 3 倍）：`--api-key`，或环境变量 `NCBI_API_KEY` / `NCBI_EMAIL`，或 `~/.config/organise_sra/ncbi.json`：

```json
{"email": "you@example.com", "api_key": "..."}
```

## 命令总览

`organise-sra <命令> -h` 看每个命令的全部选项。

| 命令 | 作用 |
|---|---|
| `inventory` | 盘点：runinfo → annotate → taxonomy → table → select → brief → dist（不下载） |
| `fetch` | 只取 RunInfo 写到一个文件，不建项目目录、不写 run.log |
| `lineage` | 给表 / SRR 清单补物种名与门–种阶元 |
| `genome` | 全基因组组装可用数据，按物种汇总评级 |
| `runinfo` `annotate` `taxonomy` `table` `select` | inventory 的各单独步骤，可单独重跑 |
| `brief` `dist` `result` | 精简登录号表 / 科×属×种×类型分布 / 一张交付表 |
| `worms` | 按学名核对 WoRMS |
| `download` | 下载 run 清单（数据源回退链 + HTTPS 引擎，或 kingfisher 后端），可断点续跑；`--long-read` 限量挑长读长 |
| `tools` | 检查下载引擎、数据源所需程序与 kingfisher 可用方法 |
| `clean` | 删可再生的中间文件 |

## 输入源参数

没有位置参数 `taxon`。输入由下列参数给出，分三类，**类与类之间互斥**：

| 类 | 参数 | 说明 |
|---|---|---|
| 类群检索 | `--taxon` 类群名、`--taxid` TaxID、`--query` 追加的 Entrez 子句 | 按 `txid<id>[Organism:exp]` 子树检索；`--query` 须与 `--taxon` 或 `--taxid` 同用，单独给退出码 2 |
| RunInfo 文件 | `--runinfo-file` | 网页 Send to → File → RunInfo 导出的文件，不联网取 RunInfo |
| run / 项目清单 | `--runs`（配 `--column`、`--sheet`）、`-r` 直接给 run 号、`-p` BioProject / SRA Study 号 | 三者可叠加；项目号展开成全部 run（`--max-runs` 限制单项目展开数，默认 5000） |

`--name` 是可选的项目名，只影响输出目录（默认 `./<name>_sra`）与文件名；缺省取 `--taxon`、清单文件名或第一个项目号。`-o` 指定输出目录；清单模式（`--runs/-r/-p`）下默认输出到当前目录。

## 用法

```bash
organise-sra inventory --taxon Polynoidae                    # 类群名 → ./Polynoidae_sra/
organise-sra inventory --taxon Polynoidae --query 'WGS[Strategy]'      # 追加 Entrez 子句
organise-sra inventory --name 我的项目 --runs list.txt        # SRR/ERR/DRR 列表, 一行一个
organise-sra inventory --name 我的项目 --runs samples.xlsx --column Run   # 表格中的一列 (TSV/CSV/xlsx)
organise-sra inventory --name 我的项目 --runinfo-file SraRunInfo.csv      # 网页导出的 RunInfo
organise-sra inventory --name 我的项目 -p PRJNA621514         # 项目号展开成全部 run

# 单独步骤 / 换条件重新筛选 (不必重跑前几步); --name 或 -o 指定项目, 都不给时自动识别 (见下)
organise-sra select --name Polynoidae --type RNA --top 1 --tag rna                       # RNA = bulk_RNA,scRNA,spatial_RNA,long_RNA
organise-sra select --name Polynoidae --type bulk_RNA --min-gb 1 --max-gb 10 --order newest --group-by species --max-per-project 2 --tag rna2
organise-sra annotate --name Polynoidae --annotations kf.tsv   # 元数据改用已有的 kingfisher annotate -a 结果 (自动修复其乱码)

# fetch: 只取 RunInfo, 不建项目目录
organise-sra fetch --taxon Polynoidae --out polynoidae.runinfo.tsv
organise-sra fetch --runs list.txt --out x.csv --format csv   # --out - 写到标准输出; 默认 ./<name>_runinfo.tsv

# 增量更新 (默认): 同一输出目录再跑一次, 只取 NCBI 上新增/修改/删除的部分
organise-sra inventory --taxon Annelida                      # 第一次全量; 之后只取变化
#   -> Annelida_sra/state/runs_new.txt (本次新增 run), state/update_history.tsv (每次新增/更新/删除记录)
organise-sra download --name Annelida --runs Annelida_sra/state/runs_new.txt   # 只下新增的
organise-sra inventory --taxon Annelida --full               # 强制全量; 距上次全量超过 --full-days (默认 30) 天也自动全量

# 已有 SRR 清单或表格 → 补物种名与门–种阶元 (原表全部列保留, 新列加在后面)
organise-sra lineage sra_list.txt                            # 一行一个 SRR/ERR/DRR
organise-sra lineage samples.xlsx --column Run               # 指定列: 列名或 1 起列号
organise-sra lineage samples.tsv                             # 不给 --column: 自动取 run 号最多的列
organise-sra lineage samples.xlsx --sheet Sheet2 --with-metadata   # --with-metadata 另出样本属性与 Excel 总表
#   -> samples_sra/samples_lineage.tsv 和 .xlsx
#      新列: ScientificName TaxID rank phylum class order family genus species BioProject LibraryStrategy Platform Gb lineage_note

# 全基因组组装数据: 按物种汇总 HiFi/PacBio/ONT/WGS/Hi-C/RNA/Iso-Seq, 评级, 已有组装, 每种一份 run 清单
organise-sra genome --taxon Nereididae                       # 科; 也可 Annelida (门) 或 "Perinereis aibuhitensis" (种)
organise-sra genome --taxon Nereididae --genome-size 800     # 无已有组装时按 800 Mb 算覆盖度 (或 --genome-sizes 表)
#   -> Nereididae_sra/genome/ 下: genome_species.tsv genome_runs.tsv genome_assemblies.tsv run_lists/<物种>_<TaxID>/{all,HiFi,ONT,HiC,WGS,RNA,...}.txt
```

### 下载

```bash
organise-sra download --name Polynoidae                      # lists/run_list_default.txt -> Polynoidae_sra/fastq/
organise-sra download --name Polynoidae --tag rna -j 4       # 下 select --tag rna 的清单, 同时 4 个 run
organise-sra download --runs sra_list.txt                    # SRR/ERR/DRR 与 PRJ*/SRP/ERP/DRP 可混写, 项目号自动展开
organise-sra download -r SRR12118866 ERR1739691              # 直接给 run 号
organise-sra download -p PRJNA621514                         # 整个 BioProject: 全部 run, 无类型/大小过滤; 完整 RunInfo 存 runinfo_expanded.tsv; 总量 > --confirm-gb 须终端确认
organise-sra download --runs sra_list.txt --check-only       # 只检查哪些已下好
organise-sra download --runs list.txt --dry-run              # 只打印 kingfisher 命令
organise-sra download --runs list.txt --conda-env kingfisher       # 指定 kingfisher 所在 conda 环境 (自动激活)
organise-sra download --runs list.txt --kingfisher-bin /path/to/env  # 或给环境目录 / 可执行文件
organise-sra download --runs list.txt -j 4 -t 8 --download-threads 4   # 4 个 run 并行; 每 run 8 线程; aria2/axel 每文件 4 连接 (总约 16)
organise-sra download --runs list.txt --backend-args='--max-overall-download-limit=50M'   # 限速, 原样传给当前后端
organise-sra download -p PRJEB64071 --fasterq-args='--mem 4G'   # 仅 sra-tools 后端: 追加给 fasterq-dump
organise-sra tools                                           # 检查 kingfisher 与 fasterq-dump/aria2c/ascp 等, 列出可用方法
```

**中断后重跑同一命令即续传。** `-j` 并行；成功写 `fastq/.done/<run>.json`；已有文件做 gzip / 成对检查后才跳过；失败的 run 写 `runs_failed.txt`，可直接作 `--runs` 重跑。

### 数据源、下载引擎与配置

```bash
organise-sra download --runs list.txt                          # 默认 --source auto: ENA fastq.gz 优先, 没有该 run 再取 NCBI .sra 并转换
organise-sra download --runs list.txt --source aws-http        # 只用 NCBI SDL 的 .sra (需 fasterq-dump, 缺则报错退出)
organise-sra download --runs list.txt --downloader aria2 -j 4 --download-threads 4   # 指定 HTTPS 引擎
organise-sra download --runs list.txt --max-rate 50M           # 每个下载进程 50 MB/s; 总限速约 -j x 50M (只对 aria2/axel/curl/wget 生效)
organise-sra download --runs list.txt --backend kingfisher     # 旧的 kingfisher 后端 (-m 选方法)
organise-sra download --runs list.txt --backend iseq           # 调 iseq -i RUN -o DIR -t N -g (默认 -g 输出 fastq.gz; --backend-args 透传)
```

默认 (auto) 先用原生直连下载 (aria2 > axel > curl > wget)，某个 run 失败后依次回退到已可用的 kingfisher / iseq / sra-tools；显式给 `--backend` / `--source` / `--downloader` 则不回退。iseq 后端按其文档的参数组装，只用假 iseq 脚本测试过，**未对照真实 iseq 验证**。

用户默认值写在 `~/.config/organise_sra/config.json` (环境变量 `ORGANISE_SRA_CONFIG` 可指定其它路径)，命令行参数优先：

```json
{"download": {"source": "auto", "downloader": "aria2", "jobs": 8, "max_rate": "50M", "min_free_gb": 100,
              "outdir": "/data/sra", "formats": ["fastq.gz"]},
 "tools": {"kingfisher": "/path/to/envs/kingfisher/bin/kingfisher", "iseq": "", "ascp": "", "ascp_key": ""}}
```

`tools` 段 (kingfisher iseq aria2c prefetch fasterq_dump ascp ascp_key) 留空 = 从 PATH / conda 环境自动找；写了路径必须存在且可执行，其所在目录会放进下载子进程的 PATH。找不到工具时提示 `organise-sra config set tools.kingfisher /path/to/kingfisher` 并回退到其它后端。不用手改 JSON：

```bash
organise-sra config show                           # 生效的配置 (每项标 default / config 来源) 与工具解析结果, NCBI API key 只显示是否已设
organise-sra config init --detect-tools            # 生成配置文件并填入自动找到的工具路径 (已存在不覆盖, 加 --force)
organise-sra config set tools.kingfisher /path/to/kingfisher
organise-sra config set download.threads 8         # 别名: download_threads(=connections) download_methods output_format output_directory
organise-sra config unset tools.kingfisher         # path / reset [--yes] 同理
```

常用配置示例（优先级：命令行参数 > config.json > 内置默认；写入前校验，非法值退出码 2）：

```bash
organise-sra config set source auto                # 默认下载方式 (数据源回退链; 取值同 download --source)
organise-sra config set download.downloader aria2  # 默认 HTTPS 引擎
organise-sra config set jobs 8                     # 同时下载的 run 数 (-j)
organise-sra config set threads 8                  # 每个 run 的 CPU 线程 (-t)
organise-sra config set output_format fastq.gz    # 默认输出格式 (-f)
organise-sra config set output_directory /data/sra  # 默认输出目录 (-o)
organise-sra config set min_free_gb 100            # 磁盘剩余低于此值不开始新下载
organise-sra config show                           # 核对: 每项标 default / config 来源
```

`download` 核心参数（与 `organise-sra download --help` 一致；全部参数见 `--full-help`）：

| 参数 | 说明 |
|---|---|
| `TARGET` | 要下载的对象，自动识别：run 号（SRR/ERR/DRR）、BioProject（PRJ*/SRP/ERP/DRP）、BioSample（SAM*）、SRA 样本（SRS/ERS/DRS）；或清单文件（一行一个，可混合，非空非 # 行）；或已有项目目录（如 `Annelida_sra`） |
| `-o, --outdir, --output-directory OUTDIR` | 输出目录，默认 `./<name>_sra`（清单模式 `--runs/-r/-p` 为当前目录） |
| `--type TYPE` | 只下这些数据类型（逗号分隔）：字典预设（wgs rna hifi ont long-read hi-c atac amplicon sc-rna ...）、`category_derived` 名（shallow_WGS ...）或 SRA LibraryStrategy 词；预设可用 `--type-dict` 增改；不能与 `--long-read` 同用；先写 `lists/typed_plan.tsv` |
| `-f, --output-format {sra,fastq,fastq.gz,fasta,fasta.gz} ...` | 输出格式（多个时尽量少转换），默认 `fastq.gz` |
| `-m, --download-methods {auto,aws-http,prefetch,aws-cp,gcp-cp,ena-ascp,ena-ftp,ngdc-ascp,ngdc-http} ...` | 依次尝试的 kingfisher 下载方法；默认 `auto` = 内置回退链，不依赖 kingfisher，给了具体方法才走 kingfisher |
| `-j, --jobs JOBS` | 同时下载的 run 数，默认 4 |
| `-t, --threads THREADS` | 每个 run 的 CPU 线程（fasterq-dump -e、pigz -p、kingfisher -t 与 `--download-threads`，上限 16），默认 8 |
| `--merge {none,sample,project}` | 下载后合并：`none` 不合并（默认）；`sample` 按 BioSample 分组；`project` 按 BioProject 分组 |
| `--head-gb GB` | 每个 run 只取前 GB（1e9 碱基；双端两端合计），停在完整 read（对）处；与 `--max-spots` 互斥 |
| `--force` | 忽略完成标记与已有文件，全部重下 |
| `--dry-run` | 只打印将执行的下载命令 |

键名见 `src/organise_sra/fetch/config.py`；语法错误、未知键或取值非法时退出码 2。细节与设计取舍见 [docs/design.md](docs/design.md) §3.2。

### 按数据类型 / 限量下载：`download --type`、`--max-gb`

BioProject 清单（txt / 表格列 / `-p`）→ 按推断的数据类型（`category_derived`）筛选 → 每个项目单独限量。

```bash
organise-sra download --runs bp.txt --type wgs --max-gb 20 --dry-run   # 只要 WGS, 每个项目 <= 20 GiB, 先看计划
organise-sra download --runs bp.txt --type rna --yes                   # 只要转录组, 不限量
organise-sra download --runs bp.txt --max-gb 20 --yes                  # 不分类型, 每个项目 <= 20 GiB
```

- `--type`：逗号分隔，不分大小写。**`wgs` 只含二代短读长（`platform_type_derived=short`），不含 HiFi / ONT**；要 HiFi 用 `--type hifi`，HiFi+ONT 用 `long-read`。`download --list-types` 列出全部预设（`-v` 加筛选条件）。先查**字典预设**（`wgs rna hifi ont long-read hi-c atac amplicon sc-rna`），再查 `category_derived` 名（shallow_WGS 等），再查 SRA `LibraryStrategy` 词（如 ATAC-seq）。预设和长读长判别规则都在 `typedict.json`，用 `--type-dict FILE` 覆盖（深合并，`null` 删键），详见 [docs/typedict.md](docs/typedict.md)。不能与 `--long-read` 同用。
- `--max-run-gb`：单个 run 的上限（SRA 大小），超过的 run 不下载（`over_run_cap`）；`--max-project-gb`（别名 `--max-gb`）：每个项目的总量上限。
- `table`/`brief`/`dist`/`result` 的 `--report-format xlsx|tsv|csv|all`：reports/ 下交付表的格式（默认 xlsx）。
- `--max-gb`：不给则不限量；给了按 0/1 背包选 run，单个 run 大于上限时跳过（`run_over_limit`）；大小未知（size_MB 为 0）的 run 在限量时跳过（`size_zero`）。`--over-limit`、`--confirm-gb`、`--yes` 同长读长模式。
- 类型按各 BioProject 展开的全部 run 判别（样本数据量来自 RunInfo 的 bases，与 `inventory` 同一套规则）。计划写 `lists/typed_plan.tsv`、`typed_summary.tsv`、`run_list_typed.txt`。
- 只接受项目号或 `--runinfo-file`，不接受 run 号和 `--taxon`。

### 示例：下载指定 BioProject 的 HiFi 数据

`PRJNA123456` 为占位符，换成你的项目号。先 `--dry-run` 预览（只写计划，不下载），确认后去掉 `--dry-run` 正式下载：

```bash
# 1. 预览: 展开该项目的全部 run, 按推断类型只留 HiFi, 打印将执行的命令; 计划写入 lists/typed_plan.tsv
organise-sra download PRJNA123456 --type hifi -o PRJNA123456_hifi --dry-run

# 2. 看计划 (哪些 run 入选 / 被排除及原因)
less PRJNA123456_hifi/lists/typed_plan.tsv

# 3. 正式下载 (同一命令去掉 --dry-run; 中断后重跑同一命令即续传)
organise-sra download PRJNA123456 --type hifi -o PRJNA123456_hifi

# 可选: 每个样本合并成一个文件, 供组装
organise-sra download PRJNA123456 --type hifi -o PRJNA123456_hifi --merge sample
```

总量超过 `--confirm-gb`（默认 200 GiB）时，正式下载前须在终端确认；要限量加 `--max-gb 20`。

**`bp.txt` 与限量的行为**（以 PRJEB64071 实测，`--dry-run`）：

- `bp.txt` 一行一个项目号（PRJNA/PRJEB/PRJDB/SRP/ERP/DRP）（也可用表格列 `--column`）；`--type` / `--max-gb` 模式只接受项目号。
- `--type wgs` 对 HiFi 项目选 0 个 run（`typed_plan.tsv` 里 reason 全是 `type`）；改 `--type hifi` 才会选中。
- `--max-gb` **按每个 BioProject 单独计**，不是整个清单的总量，也不是单 run 上限；按 RunInfo 的 `size_MB`（SRA 文件大小）用 0/1 背包尽量装满。单 run 上限用 `--max-run-gb`。
- 单个 HiFi run 本身大于 `--max-gb`：该 run 不下载，plan 里 reason=`run_over_limit`；项目内一个都放不下时默认选 0 个（`--over-limit skip`），加 `--over-limit smallest` 则选最小的那个 run（reason=`over_limit_smallest`，会超出上限）。
- 计划在 `<outdir>/lists/typed_plan.tsv`（逐 run 的 selected / reason），汇总在 `typed_summary.tsv`；dry-run 终端每项目一行：`候选 N run X GiB → 选 M run Y GiB (上限 Z GiB)`。

### 长读长限量下载：`download --long-read`

> `--long-read` 仍保留；新写法推荐 `--type hifi` / `--type ont`（不能与 `--long-read` 同用）。

按 BioProject 取长读长（PacBio HiFi / Oxford Nanopore）数据，用于组装全基因组；**每个输入 BioProject 单独限量**。

```bash
organise-sra download -p PRJEB64071 PRJEB77886 --long-read both --max-gb 20 --dry-run   # 先看计划, 不下载
organise-sra download -p PRJEB64071 --long-read hifi --yes                               # 只要 HiFi, 不询问直接下
organise-sra download --runs projects.xlsx --column bioproject --long-read ont           # 项目号在表格的 bioproject 列
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--long-read {both,hifi,ont}` | 不给则不启用 | 选哪种长读长；给了才进入本模式，不给时 download 行为不变 |
| `--max-gb` | 20 | 每个输入 BioProject 的上限，单位 GiB，可为小数；按 RunInfo 的 `size_MB`（SRA 文件大小，不是 fastq 解压后）计算；与 `--long-read` 合用默认 20，也可与 `--type` 合用或单独使用（见下节，默认不限量），≤0 退出码 2 |
| `--over-limit {skip,smallest}` | skip | 一个 run 都放不进上限时：skip 选 0 个；smallest 选最小的 1 个并标"超限" |
| `--include-unknown` | 关 | 把判不出 HiFi / CLR 的 `PacBio_unknown` 当作 HiFi 候选 |
| `--confirm-gb` | 200 | 计划总量超过此值（GiB）时，即使给了 `--yes` 也须在终端确认 |
| `--yes` | 关 | 不询问，直接下载 |

只能与 `-p`、带项目号的 `--runs`、或 `--runinfo-file` 合用（后者的项目取 RunInfo 的 BioProject 列），不能与 `--taxon` 合用。

- 类型判别 `long_type_derived`：HiFi / CLR / ONT / PacBio_unknown / short_read / other_strategy；依据优先级为原始上传文件名 > 仪器型号 > 文库文本 > 字节/碱基比。**CLR、短读长、非基因组策略一律不选。** HiFi 与 ONT 共用同一个上限。
- 选择算法：每个项目一个 0/1 背包，让选中总量最大且不超上限；平手时 run 数少者优先，再比 run 号。不用降序贪心（实测 PRJEB57261 贪心 12.2 GiB，最优 16.3 GiB）。
- 先写计划再下载（`lists/` 下）：`longread_plan.tsv`（每个 run 一行，`selected` 与 `reason`）、`longread_summary.tsv`（每个项目一行：候选量、选中量、上限）、`run_list_longread.txt`（选中的 run；一个都没选则不写）。终端每个项目打一行，例如：`PRJEB64071  候选 2 run 20.6 GiB → 选 1 run 11.4 GiB (上限 20 GiB)`。
- `--dry-run`：写完计划即退出（退出码 0），不要求装有 kingfisher。无 `--yes` 且 stdin 不是终端时退出码 3（提示加 `--yes`）。
- 例：PRJEB64071 的两个 HiFi run 合计 20.57 GiB，超过 20 GiB，所以只选 1 个（11.4 GiB），另一个记 `cap_full`；这是正确结果。

### 精简表、分布表、交付表、WoRMS、清理

```bash
organise-sra brief --name Opheliidae                         # brief.tsv: family genus species data_type accession (一行一个 run; inventory 已自动生成)
organise-sra brief --name Opheliidae --type shallow_WGS,deep_WGS --add BioProject,Platform,geo_loc_name   # 追加列取自 table.tsv
organise-sra dist --name Opheliidae                          # dist.tsv + dist_summary.tsv + reports/ 下 Excel (Summary 属级汇总/Long/Matrix): 科×属×种×数据类型 (长读长拆 HiFi/CLR/ONT, 长读长转录组 long_RNA)
organise-sra worms --name Opheliidae                         # 按学名查 WoRMS (不按 taxid) -> worms.tsv, worms_unmatched.txt
organise-sra result --name Opheliidae --worms                # 一张交付表: family genus species category_derived Run Gb
organise-sra clean --name Opheliidae --dry-run               # 删 table.tsv samples.tsv species_summary.tsv state/table.stamp.json
organise-sra inventory --taxon Opheliidae --clean            # 跑完自动清理
```

`result` 一行一个 run；`--worms` 用 `worms.tsv` 的有效名与科。推荐把中间文件放临时目录、结果放另一个目录：`organise-sra inventory --taxon X -o temp/X` → `worms -o temp/X` → `result -o temp/X --report-dir result`。

`worms`：逐名称查 AphiaRecordsByName（批量 MatchNames 接口实测会挂起）。鉴定到种用种名，只到属/科用属名/科名（带 sp. 的按属查）；同名异物按 NCBI 门过滤，仍不唯一的列入 `worms_unmatched.txt`（ambiguous），不静默取第一条；跨门回退取到的记录在 `worms_note` 标 `phylum_mismatch`；异名取有效名的科/属；`family_agree` 标出与 NCBI 科不一致处（如 Travisia：NCBI Opheliidae / WoRMS Travisiidae）。`table` 暂不读 `worms.tsv`。

**run.log**：每次运行在输出目录追加写 `run.log`（英文纯文本）：命令行、版本、各步参数最终值（api key / email 打码）、步骤前后文件（大小、行数、md5）、全部 NCBI / WoRMS 请求与重试、耗时、退出码。`--no-log` 关闭。

### 安装 kingfisher（下载才需要）

```bash
bash scripts/install_kingfisher.sh      # conda 环境 kingfisher, kingfisher 0.5.0 + ascp
# 或: mamba create -n kingfisher -c conda-forge -c bioconda kingfisher=0.5.0
```

不必 `conda activate`：`download` 自动找 `<conda>/envs/kingfisher`（或 `--conda-env 名字` / `--kingfisher-bin 路径`），把该环境放到 PATH 最前（相当于激活）。不给 `-m` 时**自动检查软件**并按 aws-http → prefetch → ena-ftp → ena-ascp 取可用的（ena-ascp 排最后，国内 UDP 33001 常超时）；ena-ascp 只有在 ascp 真实试下载 2/2 成功后才启用（结果缓存 6 小时，`organise-sra tools --reprobe` 重测）。方法对比、全部选项、Snakemake 用法、常见报错见 **[docs/kingfisher.md](docs/kingfisher.md)**。

## 输出目录

`inventory --taxon Polynoidae` 产出 `./Polynoidae_sra/`（`--name` 改名，`-o` 改位置）。数据 TSV 在根目录，其余分层：

```
Polynoidae_sra/
  runinfo.tsv annotate.tsv taxonomy.tsv table.tsv samples.tsv species_summary.tsv brief.tsv dist.tsv dist_summary.tsv   # 数据 TSV (根)
  worms.tsv worms_unmatched.txt              # worms 步骤 (根)
  run.log
  reports/    <name>_SRA_<date>.xlsx  <name>_brief_<date>.xlsx  <name>_dist_<date>.xlsx  (result 的交付表 / genome 的 Excel 由各命令的 --report-dir 决定)
  lists/      run_list_<tag>.txt  selected_<tag>.tsv  runs_not_found.txt  annotate_missing.txt  taxonomy_missing.txt
              longread_plan.tsv  longread_summary.tsv  run_list_longread.txt  projects_empty.txt      # 为空的清单不写
  state/      manifest.json  sra_uids.txt  update_history.tsv  runs_new.txt  runs_changed.txt  table.stamp.json  download_history.tsv
  fastq/      下载的 fastq.gz 与 .done/ 标记 (download)
  genome/     genome 命令的输出 (Excel <name>_genome_<date>.xlsx 在 reports/)
```

`--report-dir` 改 Excel 位置（默认 `<outdir>/reports`）。

**项目自动识别**：`select`、`brief`、`dist`、`worms`、`result`、`clean`、`download` 等读已有项目的命令，没给 `-o` 与 `--name` 时：当前目录有 `runinfo.tsv` 就用当前目录；否则取当前目录下**唯一**的 `*_sra` 子目录；有多个时退出码 2 并列出，须用 `--name` 或 `-o` 指定。

`state/runs_changed.txt`：每次 runinfo 把新增和修改的 run 并入此文件，annotate **成功后**才清空；annotate 失败时保留，下次重取。

## 各步骤

| 步骤 | 输入 → 输出 | 说明 |
|---|---|---|
| `runinfo` | 输入源 → `runinfo.tsv`、`state/manifest.json`、`lists/runs_not_found.txt` | `txid<id>[Organism:exp]` 检索，history 分页取全；条数不符退出码 1；同名类群列出候选，用 `--taxid` 指定 |
| `annotate` | → `annotate.tsv` | efetch db=sra 完整 XML（含 `bioproject`、`sample_description`、`original_files`、`library_protocol`）；样本属性列名 = XML 原 TAG；不取联系人姓名/邮箱；`--annotations` 改读 kingfisher 结果 |
| `taxonomy` | → `taxonomy.tsv` | phylum/class/order/family/genus/species，含已合并的旧 TaxID |
| `table` | → `table.tsv`、`samples.tsv`、`species_summary.tsv`、`reports/<Taxon>_SRA_<date>.xlsx` | 按 Run/TaxID 合并（行数不变）；派生数据类型与 `BioProject_derived`；Excel：Summary / Samples / 各类型 / Runs / QC / Query |
| `select` | → `lists/selected_<tag>.tsv`、`lists/run_list_<tag>.txt` | 读 `table.tsv`（不再读 samples.tsv）。`--type` 用 dist 细分类：`bulk_RNA` `scRNA` `spatial_RNA` `long_RNA` `HiFi` `CLR` `ONT` `PacBio_unknown` `RAD-seq` `methylation` `shallow_WGS` `deep_WGS` `Hi-C` 等；别名 `RNA`=bulk_RNA,scRNA,spatial_RNA,long_RNA，`WGS`=shallow_WGS,deep_WGS；默认 `shallow_WGS,deep_WGS,bulk_RNA`；旧值 `RNA-Seq` 已删，未知类型退出并列出可用类型。`--min-gb/--max-gb` 闭区间，先过滤再分组（`--per sample` 看样本 total_Gb，`--per run` 看 bases/1e9）。`--group-by {species-project,species,project}` 默认 `species-project`（TaxID×BioProject×类型；`species`=TaxID×类型；`project`=BioProject×类型）。`--max-per-project N` 仅配 `--group-by species`，否则退出码 2。`--order {largest,smallest,random,newest,first}` 默认 `largest`（`newest` 按 ReleaseDate 新到旧）；`--seed` 配 `random`，不给则自动生成，并在 summary 和 run.log 打印。`--platform`、`--layout PAIRED|SINGLE|ALL`、`--per sample|run`。summary 打印全部生效条件 |
| `lineage` | SRR 清单或 TSV/CSV/xlsx 的一列 → `<文件名>_lineage.tsv/.xlsx` | = runinfo + taxonomy 两步，结果按行写回原表；`--column`、`--sheet`、`--with-metadata` |
| `genome` | 输入源 → `genome/` | 复用已有 `table.tsv`（没有则先跑 runinfo / annotate / taxonomy / table，`--refresh` 强制重跑）；角色判定与评级规则见 `organise-sra genome -h` |
| `tools` | — | 检查 kingfisher 环境与各下载方法所需程序，ascp 真实试下载 |
| `download` | `lists/run_list_<tag>.txt` / `--runs` / `-r` / `-p` → `fastq/`、`download_status.tsv`、`runs_failed.txt`、`state/download_history.tsv` | 混合清单里的项目号展开为 run 后去重；项目查不到 run 则不开始下载；kingfisher 后端每个 run 一次 `kingfisher get`，其余后端按数据源回退链取文件；只解析本次尝试的日志 |

## 数据类型（`category_derived`，阈值在 `rules.json`，可用 `table --rules` 换）

NCBI 没有"浅层"字段，按样本数据量推断。原列不改，派生列都带 `_derived` 后缀，`category_rule_derived` 写明命中的规则和数值。按顺序首个命中：

1. WGS + LibrarySource METAGENOMIC/METATRANSCRIPTOMIC → `WGS_metagenomic`
2. WGS + PacBio/Nanopore → `long_read_WGS`
3. WGS/WGA 短读长，样本总量 < `shallow_max_gb`（默认 10 Gb）→ `shallow_WGS`；≥ 10 Gb → `deep_WGS`（0.7.2 起不再有 `low_data_WGS`）
   - `bases` = 0 或为空的 run（只看 bases，不看 size_MB）不进样本表、`select`、`dist` 和下载候选；仍留在 `table.tsv` / Runs 页，另列 `lists/empty_runs.tsv` 与 QC 页 `empty_run_bases0`，终端提醒条数与涉及的 BioProject
   - `dist` 里短读长 RNA-Seq 按 `rna_type_derived` 拆成 `bulk_RNA` / `scRNA` / `spatial_RNA`，与 `long_RNA` 并列；DNA 实验按 `assay_type_derived` 单列 `methylation` / `RAD-seq`（见 docs/typedict.md）
4. RNA-Seq + 长读长 → `long_read_RNA`
5. 其余 = LibraryStrategy 原值（RNA-Seq、Hi-C、RAD-Seq、AMPLICON……）

LibraryStrategy=WGA 按 WGS 同一套阈值归类。推断列 `mt_assembly_derived`：非宏基因组 WGS/WGA 的样本总量 ≥ 2 Gb 为 `likely`，否则 `unlikely`，其余 `na`；界限在 `rules.json` 的 `mt_min_gb`，可用 `table --mt-min-gb` 改。**2 Gb 是经验阈值，未确证**（真实判据是基因组大小与测序量）。`id_level_derived`（species/genus/family/higher）与 `id_qualifier_derived`（sp./cf./aff.）：名称带 sp. 的只算到属。

**0.7.0 新增 `long_type_derived`**（见 `download --long-read`）：HiFi / CLR / ONT / PacBio_unknown / short_read / other_strategy，证据写进 `long_type_rule_derived`；`genome` 的 HiFi / PacBio 角色也用它。

样本 = BioSample（空则 Run）；样本总量 = 同样本、同策略、同平台类型的 run 碱基和。LibrarySelection=PCR 的 WGS 不排除，只在 QC 表标 `WGS_selection_PCR`。

## 分类阶元：`taxa`

`organise-sra taxa` 把 Run、BioProject、TaxID 解析成 TaxID 和完整阶元，输出一张 TSV，不建项目目录。`taxonomy` 步骤用同一套解析，`taxonomy.tsv` 仍是原来的 8 列。

```bash
organise-sra taxa -r SRR123 ERR456 --out t.tsv      # run → TaxID（ENA 优先，查不到回退 NCBI）→ 阶元
organise-sra taxa -p PRJEB64071 --out p.tsv         # 项目展开成 run，每个 run 一行
organise-sra taxa --taxids 6340 46594 --out -       # 直接查 TaxID，输出到标准输出
organise-sra taxa update-taxdump                    # 下载官方最新 taxdump 到缓存目录，建 SQLite 索引
```

- 阶元查询顺序（`--taxonomy-source auto`）：本地 taxdump → 缓存 `taxa.sqlite` → NCBI efetch；`local` 只用 taxdump，`remote` 不读 taxdump。`--no-cache` 不读写缓存。
- taxdump 位置：`--taxdump DIR|tar.gz` > 环境变量 `ORGANISE_SRA_TAXDUMP` / `TAXONKIT_DB` > `taxa update-taxdump` 维护的副本。不会去猜别处的文件。索引先写临时文件再原子替换，源文件变了自动重建。
- `--taxid-source auto|ena|ncbi`：Run/项目 → TaxID 的来源，输出列 `taxid_source` 记录每行用了哪个。
- 输出列：`input input_type run bioproject taxid_source TaxID_input TaxID merged_note status ScientificName rank domain kingdom phylum class order family genus species genetic_code mito_genetic_code lineage_source`。`status`：ok / deleted（taxdump 的 delnodes）/ not_found / no_taxid。合并过的旧 TaxID 沿 merged.dmp 链解析（防环），`merged_note` 写明路径。顶层阶元列名固定为 `domain`，taxdump 与 efetch 里的 `superkingdom` 也归入该列。

## 为什么按 taxid 检索，不按 BioProject 绕路

2026-10-27 实测：Polynoidae / Nereididae 按 taxid 直接检索不缺目标 run；BioProject 绕路补回 0 条，多出的全是非目标物种；且 Polynoidae 有 51 条 run 的 BioProject 为空，绕路反而会漏。

## 实测

以下用时来自 0.4.0–0.5.0（命令当时叫 `all`，现为 `inventory`；数据流程未变）。

| 类群 / 任务 | run | 0.1.0 用时 | 0.4.0 用时（无 key） | 内存峰值 |
|---|---|---|---|---|
| Polynoidae（多鳞虫科）盘点 | 525 | 35–55 秒 | **12 秒** | 65 MB |
| Annelida（环节动物门）runinfo + annotate | 14,641 | 约 8 分钟 | **2.4 分钟** | 0.9 GB |
| Annelida taxonomy（1,087 个 TaxID） | — | 约 35 秒 | **9 秒**（缓存命中 1 秒） | — |
| `lineage` 1,000 个 run | 1,000 | — | **11–13 秒** | — |
| `genome Nereididae`（含 runinfo–table） | 1,553 | — | **21 秒** | — |
| Annelida 盘点再跑（增量，NCBI 无变化） | 14,641 | 约 2.7 分钟（全量） | **7 秒**（0.5.0） | — |
| Annelida 盘点再跑（新增 50、修改 25 个 run） | 14,641 | 同上 | **27 秒**（0.5.0；其中重写 Excel 9 秒） | — |

提速做法：① 自动直连 NCBI，请求体 >1.2 KB 时走代理（见 `ncbi/eutils.py` 的 `DIRECT_MAX`）；② 请求按 NCBI 限速（无 key 3 次/秒、有 key 10 次/秒）并行，XML 每页 100 条；③ annotate 复用 runinfo 的检索结果；④ 阶元本地缓存 `~/.cache/organise_sra/taxa.sqlite`（SQLite，90 天；旧 taxonomy.tsv 缓存不再读）；⑤ 增量更新：列出全部 SRA UID 与上次比对得新增/删除，再按 `[MDAT]` 找修改过的 experiment，只重取这些，实测增量结果与全量逐行逐列一致。`--ncbi-proxy direct|env` 可强制连接方式。

与其他工具的对比见 [docs/benchmark.md](docs/benchmark.md)，设计见 [docs/design.md](docs/design.md)。

## 测试

```bash
pip install pytest && python3 -m pytest -q                        # 离线
PYTHONPATH=src python3 -m organise_sra inventory --taxon Polynoidae && python3 tests/check_polynoidae.py Polynoidae_sra   # 联网回归
```

## License

MIT
