# organise_sra 设计文档

版本 0.7.4（2026-12-08，stats 口径：n_samples 去重、instrument 别名、coarse 归并）；0.7.3（2026-12-06，P1–P6 重构：七层架构、10 条命令（其后新增 stats 为 11 条）、config v2；见文末「0.7.3 重构」；以下各节凡写旧命令名处按文末对照表读）；0.7.2（2026-12-06；0.7.1 同日；0.7.0 为 2026-12-04；0.6.0 同日；0.5.0 为 2026-10-28；0.1.0 为 2026-10-27）。0.7.0 为完全重构，不兼容 0.6（见 §6、§11）。来源：yzz 分类工作流 `sra` 模块（需求表见文末附录），拆为独立软件。

## 1. 定位

**一句话**：给定一个类群，盘点它在 NCBI SRA 的全部原始测序资源，回答"有哪些物种、哪些样本、什么类型的数据（浅层/深度 WGS、长读长、转录组、Hi-C……）、多少数据量、从哪里来"，并给出可直接下载的 run 清单。

**用户**：分类学、系统发育、比较基因组研究者。典型问题："多鳞虫科有哪些物种做过 genome skimming？""环节动物哪些种已有深度 WGS + 转录组，可以直接用？"

**分工**（用户 2026-10-27 决定）：

| 环节 | 用谁 |
|---|---|
| 取 RunInfo（类群 / SRR 列表 / 网页 csv） | organise_sra |
| 取元数据（标题、样本属性） | organise_sra 内置（默认），或 kingfisher annotate 的结果（见 §5） |
| 分类阶元（门–种） | organise_sra |
| 数据类型判别、总表、筛选 | organise_sra |
| 下载 fastq | 默认 ENA / NCBI 数据源 + HTTPS 引擎（aria2c/axel/curl/wget）或 sra-tools；kingfisher 为可选后端（§3.2）。organise_sra 的 `download`（0.2.0 起）只做批量调度、续传与核对；`--long-read`（0.7.0）按 BioProject 限量挑 HiFi/ONT run（§6.1），见 [kingfisher.md](kingfisher.md) |

**不做**：自己实现下载协议与格式转换（HTTP 交给 aria2c/axel/curl/wget，`.sra` 转 fastq 交给 fasterq-dump / pigz，kingfisher 与 sra-tools 后端也由外部程序完成）；组装、注释；物种有效名校订（另用 WoRMS 工具）；图形界面。

## 2. 设计原则

1. **不静默丢数据**：检索条数与取回条数核对（db=sra 的 Count = 唯一 Experiment 数）；NCBI 返回错误页、`<ERROR>`、截断响应一律重试，仍失败则非零退出；查不到的 run 单独列出。
2. **原始值不改**：RunInfo 原列名、原值保留；新增列沿用 kingfisher 同名字段；样本属性列名 = XML 原 TAG；所有推断出来的列带 `_derived` 后缀，并写明命中规则与数值（`category_rule_derived`）。
3. **零依赖**：只用 Python 标准库（csv、zipfile+XML 写 xlsx、urllib、xml.etree）。`pip install` 不拉任何包，离线机器拷过去就能用。
4. **一步一文件**：每步只读上一步的 TSV、只写自己的 TSV；失败可单独重跑；换筛选条件不必重新联网。
5. **按 taxid 子树检索**（长读长模式例外：输入本来就是 BioProject 号，按项目展开）：`txid<id>[Organism:exp]`，不用自由文本、不按 BioProject 绕路（实测理由见 README）。
6. **贴近用户原流程**：步骤与用户旧做法一一对应（网页 RunInfo → kingfisher annotate → 补阶元 → 整理 Excel → 筛选 → kingfisher get），只是自动化。

## 3. 流程与数据契约

```
输入源: --taxon/--taxid/--query | --runinfo-file | --runs/-r/-p
        │
  runinfo ───► runinfo.tsv, state/manifest.json, lists/runs_not_found.txt
        │
  annotate ──► annotate.tsv, lists/annotate_missing.txt     （或: kingfisher annotate 结果, §5）
        │
  taxonomy ──► taxonomy.tsv, lists/taxonomy_missing.txt
        │
  table ─────► table.tsv, samples.tsv, species_summary.tsv, reports/<Taxon>_SRA_<date>.xlsx
        │
  select ────► lists/selected_<tag>.tsv, lists/run_list_<tag>.txt
        │
  brief, dist ► brief.tsv, dist.tsv, reports/<Taxon>_{brief,dist}_<date>.xlsx
                                         （以上七步 = inventory，一条命令串联；各步可单独重跑）
  download ──► fastq/, download_status.tsv, failed_runs.txt   （数据源回退链与 HTTPS 引擎；kingfisher 后端调用 kingfisher get; 不在 inventory 中）
  fetch ─────► 一个 RunInfo 文件（不建项目目录）
  lineage (= taxa --table) / genome / result / worms / clean / tools (= doctor): 独立命令
```

| 文件 | 一行是 | 内容 |
|---|---|---|
| `runinfo.tsv` | 一个 run | NCBI RunInfo 原表（Run、Experiment、BioSample、BioProject、bases、spots、LibraryStrategy/Source/Selection/Layout、Platform、Model、TaxID、ScientificName……） |
| `state/manifest.json` | — | 检索式、taxid、esearch Count、取回 experiment/run 数、核对结果 `ok`、问题列表 |
| `annotate.tsv` | 一个 run | experiment_title、design_description、study_title、study_abstract、study_links、提交单位 + 样本全部属性 |
| `taxonomy.tsv` | 一个 TaxID | phylum…species，以及查询时 NCBI 合并后的新 TaxID |
| `table.tsv` | 一个 run | 以上合并 + 派生列（数据类型、样本总量 Gb 等），行数 = runinfo |
| `samples.tsv` | 一个样本×数据类型 | 挑数据用的视图：总 Gb、run 数、run 列表、采集地、凭证号 |
| `species_summary.tsv` | 一个 TaxID | 各数据类型的样本数与 Gb |
| `lists/selected_<tag>.tsv` / `lists/run_list_<tag>.txt` | 一个样本 / 一个 run | 筛选结果（select 读 `table.tsv`；`category_derived` 为 dist 细分类，如 bulk_RNA、HiFi）；run 清单一行一个，直接给 `kingfisher get --run-identifiers-list` |
| `reports/*.xlsx` | — | Summary / Samples / shallow_WGS / deep_WGS / long_read_WGS / RNA-Seq / Hi-C / Other / Runs / QC / Query |

### 3.1 分类阶元解析（`taxonomy/` 与 `curate/taxa/`）

- 唯一入口 `taxa.lineage.Resolver`：taxdump（SQLite 索引）→ 缓存（`taxa.sqlite`，90 天）→ NCBI efetch（每批 100，批间并行）。`taxonomy` 步骤与 `taxa` 命令共用，`taxonomy.tsv` 仍是 8 列（TaxID, rank_derived, phylum…species），只取 Resolver 记录里的这几个字段。
- taxdump 不设默认路径：`--taxdump`、`ORGANISE_SRA_TAXDUMP` / `TAXONKIT_DB`、`taxa update-taxdump` 维护的副本（下载 → md5 校验 → 建索引 → 原子替换）。显式给的路径不存在即报错。
- `merged.dmp` 沿链解析，遇环或深度 >50 判 not_found 并写明链；`delnodes.dmp` 命中判 deleted。NCBI 在线查不到的号无法区分，一律 not_found。
- 顶层阶元 `domain` 与旧名 `superkingdom` 在 taxdump 和 efetch XML 里都归为 `domain`。
- Run/项目 → TaxID：`--taxid-source auto` 先问 ENA portal（search/filereport，带 `limit=0`，否则默认截断 10 万行），ENA 没有再回退 NCBI RunInfo，每行记 `taxid_source`。
- 旧的 `taxonomy.tsv` 缓存不再读取，也不导入。

### 3.2 下载：数据源、引擎、续传与配置

数据源与下载引擎解耦（`fetch/backends.py`、`downloaders.py`、`sources.py`），`download` 只调度，不实现协议。

- **数据源 `--source`** `auto|ena-fastq|aws-http|ena-sra|sra-tools`，默认 `auto`，回退链 `ena-fastq → aws-http → ena-sra → sra-tools`。
  - `ena-fastq`：ENA filereport 的 `fastq_ftp`（转 https）、`fastq_md5`、`fastq_bytes`，逐文件下载。
  - `aws-http`：NCBI SDL API 的免费 S3 完整 `.sra`（官方 md5；排除 lite 与 `payRequired`），下完 `fasterq-dump --split-3` + pigz / gzip，删 `.sra`。
  - `ena-sra`：ENA 的 `sra_ftp`（排除 lite），同样下 `.sra` 再转换。尽力而为：2026-12-05 实测 SRR390728、ERR3335404 该列为空。
  - `sra-tools`：`prefetch --max-size u` → `fasterq-dump --split-3` → 压缩 → 删 `.sra`。
- **换源条件**：只有「该源没有这个 run」或「缺工具」才换下一个源。已找到文件但下载或校验失败不换源，由 `--retries` 重跑整条链。显式 `--source aws-http` 缺 `fasterq-dump` 报错；`auto` 下则跳过该源。
- **HTTPS 引擎 `--downloader`** `auto|aria2|axel|curl|wget`：`auto` 按 aria2c > axel > curl > wget 取第一个在 PATH 或 conda 环境里的。三个 HTTPS 数据源共用同一引擎。
- **续传**：aria2 保留 `.aria2`，axel 保留 `.st`，curl 用 `-C -`，wget 用 `-c`。文件大小已够但 md5 / gzip 校验失败的，删掉后重下；否则 `-c` 会把已满的坏文件当成完成而跳过。
- **限速 `--max-rate`**（如 `50M`、`500K`、`1G`、字节数）：每个下载进程各自限速，总限速约 `-j × --max-rate`。只对四个 HTTPS 引擎生效；kingfisher 与 sra-tools 忽略该参数并在 stderr 提示。
- **兼容参数 `--backend`**：`aria2/axel/curl/wget` = `--source auto --downloader 该引擎`；`sra-tools` = `--source sra-tools`；`kingfisher` 独立后端（`kingfisher.py`）；`iseq` 独立后端（见下）。显式 `--backend` 与显式 `--source` / `--downloader` 冲突时报错退出（退出码 1，与缺程序同）。`--backend auto` 的探测顺序为 aria2 > axel > curl > wget > kingfisher > iseq > sra-tools > urllib（原生直连下载在前），只检查程序是否存在，不联网；给了 `-m` / `--kingfisher-bin` 时 kingfisher 提到最前。
- **kingfisher 自动方法顺序**（不给 `-m` 时）：aws-http > prefetch > ena-ftp > ena-ascp。ena-ascp 排最后，因为国内访问 UDP 33001 常超时，会拖慢整个 run。

- **iseq 后端 `--backend iseq`**：命令 `iseq -i <run> -o <fastq 目录> -t <线程> -g [--backend-args ...]`。`-g` 默认加上以输出 fastq.gz；`-f fastq`（只要未压缩 fastq）时不加；`-f sra` 不支持，返回「缺资源」。日志、gzip 校验、完成标记与其它后端共用。**注意：`-g` 与参数组装按 iseq 文档编写，只用假 iseq 脚本测试，未对照真实 iseq 验证。**
- **auto 失败回退**：`--backend` / `--source` / `--downloader` 都未指定时，原生下载（一次 run 的全部 `--retries` 用尽）失败后，依次回退到已可用的 kingfisher、iseq、sra-tools（`backends.fallbacks`；`download.download_one` 对共享的参数对象做副本，线程安全）。回退写入 `download_history.tsv`（事件 `fallback_backend`）和状态表 note。`--dry-run` / `--check-only` / 部分下载不回退。

**配置优先级**：命令行 > `~/.config/organise_sra/config.json` > 代码内置 `DEFAULTS`。环境变量 `ORGANISE_SRA_CONFIG` 可指定 config.json 的路径（只指它，不再兼作 ncbi.json）。格式 `{"ncbi": {...}, "download": {...}, "tools": {...}}`，三段都可省略；`ncbi` 键为 `email api_key`（`config set ncbi.*` 写入，含 key 时 chmod 0600，drvfs 上无效；顶层 `email`/`api_key` 旧写法读入时并入 `ncbi`）。`download` 的键为 `source downloader backend conda_env kingfisher_bin methods jobs threads connections retries max_rate min_free_gb backend_args fasterq_args outdir formats`。`tools` 的键为 `kingfisher iseq aria2c prefetch fasterq_dump ascp ascp_key`：值为空或没写 = 运行时从 PATH / conda 环境自动找；写了路径则必须存在且可执行（`ascp_key` 是文件），否则退出码 2。找工具顺序：显式参数 > `$KINGFISHER`（仅 kingfisher）> config `tools` > PATH > conda 环境；已配置工具所在目录会前置到子进程 PATH，`tools.ascp_key` 填 `--ascp-key`。用 `organise-sra config path|show|init [--detect-tools] [--force]|set|unset|reset [--yes]` 读写（`fetch/configcmd.py`，`set` 写前校验、原子写入；别名 `download_threads`→`connections`、`download_methods`→`methods`、`output_format`→`formats`、`output_directory`→`outdir`）。`config get <键> [--reveal]` 读生效值；`config show` / `doctor` 显示邮箱、脱敏 key 与来源。原先 `load_identity` 把 `ORGANISE_SRA_CONFIG` 也当 `ncbi.json` 路径、致使指向 config.json 时身份丢失的冲突已消除（`tests/test_identity.py`）。文件不存在时静默忽略；语法错误、未知段、未知键或取值非法时报错，退出码 2。`--backend-args` / `--fasterq-args` 在命令行给出时整体替换配置里的值，不做合并。

**设计取舍**
- 数据源决定「下什么、校验值是多少」，引擎只决定「怎么把一个 URL 下到文件」。同一 URL 可由任一引擎下，md5 只来自数据源。
- 不自己实现 HTTP 续传与限速，交给 aria2c / axel / curl / wget。
- 只在「源里没有」时换源，不因校验失败换源。否则同一批 run 可能混合来自不同源的文件，且难以溯源。
- 本轮不做 `--merge`，留待下一轮。版本号未变。

## 4. 数据类型判别（04）

> 长读长（HiFi/CLR/ONT）判别规则、`download --type` 预设、SRA 受控词表均在 `typedict.json`，可用 `--type-dict` 覆盖，见 [typedict.md](typedict.md)；SRA 元数据模型见 [sra_metadata.md](sra_metadata.md)。

NCBI 没有"浅层测序"字段，按**样本**数据量推断（同一 BioSample、同 LibraryStrategy、同平台类型的 run 碱基数之和；BioSample 为空时用 Run）。规则顺序与阈值在 `rules.json`，用户可用 `table --rules my.json` 替换：

1. WGS + METAGENOMIC/METATRANSCRIPTOMIC → `WGS_metagenomic`
2. WGS + PacBio/Nanopore → `long_read_WGS`
3. WGS/WGA 短读长：< `shallow_max_gb`(10 Gb) `shallow_WGS`；≥ 10 Gb `deep_WGS`。bases=0/空的 run 先剔除（`classify.split_empty`，不看 size_MB），不进样本表 / select / dist / 下载候选，写 `lists/empty_runs.tsv` 与 QC `empty_run_bases0`；dist 的 RNA-Seq 按 `rna_type_derived` 拆 bulk_RNA / scRNA
4. RNA-Seq + 长读长 → `long_read_RNA`
5. 其余 = LibraryStrategy 原值

阈值 0.5 / 10 Gb 是设计方初值（依据：Annelida 每样本 1–3 Gb 峰 251 个样本）。WGS + LibrarySelection=PCR **不排除**，只在 QC 标出（Annelida 实测 1642 条多为 genome skimming / 基因组）。

**0.6.0 补充**：WGA 与 WGS 同一套阈值、同 BioSample 合计（key 用归一后的策略）；`mt_assembly_derived`（likely/unlikely/na，界限 `mt_min_gb`=2 Gb，经验值未确证，agy 审查指出的边界已定：仅非宏基因组 WGS/WGA 的短/长读长判，RNA/AMPLICON/宏基因组为 na）；`id_level_derived` / `id_qualifier_derived` 见 classify.id_level。新增子命令 brief / dist / clean / worms（EXTRA；all 末尾调用 brief、dist，`--clean` 调 clean）。clean 保留 runinfo/annotate/taxonomy/manifest/sra_uids/update_history（增量更新要读）。

**0.7.0 新增 `long_type_derived`**（`classify.long_type()`，`download --long-read` 与 `genome` 共用；证据写入 `long_type_rule_derived`）：按顺序取首个命中规则。(1) LibrarySource≠GENOMIC、LibraryStrategy 不在 {WGS, WGA, OTHER} 或 LibrarySelection=cDNA → `other_strategy`；(2) Platform=OXFORD_NANOPORE → `ONT`；(3) Platform≠PACBIO_SMRT 或 Model 含 onso → `short_read`；(4) 原始上传文件名（annotate 新增 `original_files` 列，取 XML `SRAFile supertype="Original"`）命中 HiFi 或 CLR 正则之一 → 按命中一边；(5) Model 为 Revio / Sequel IIe / Vega → `HiFi`，PacBio RS / RS II → `CLR`；(6) 文库文本（LibraryName、实验标题、DESIGN_DESCRIPTION、annotate 新增 `library_protocol` 列）命中单边正则 → 按命中一边；(7) bpb = size_MB×1048576/bases：Sequel II 且 ≥0.28 → `HiFi`，Sequel 且 0<bpb<0.26 → `CLR`；(8) 其余 `PacBio_unknown`。实测（Annelida 335 个 PacBio GENOMIC run，真值为原始文件名）：读文件名时 HiFi 256、CLR 78、unknown 1；不读文件名时在 298 个有标签 run 上错 1 个；0.6.0 的规则错 32.2%，主要漏判 HiFi。

**已知局限**：数据量与"浅层/深度"的关系取决于基因组大小（1 Gb 对 0.5 Gb 基因组是 2×，对 5 Gb 基因组只有 0.2×）。路线图 §8 用基因组大小估算覆盖度。

## 5. 元数据来源：内置 vs kingfisher

两种来源产出**同形**的 `annotate.tsv`（以 `Run` 为键），后续步骤不区分：

| | 内置（默认） | `annotate --kingfisher kf.tsv` |
|---|---|---|
| 怎么取 | efetch db=sra 完整 XML（与 kingfisher 同一数据源、同样字段名） | 读用户已有的 `kingfisher annotate -a -f tsv` 结果，不联网 |
| 列 | 标题、摘要、提交单位、样本全部属性、`bioproject`、`sample_description` | kingfisher 的全部列（多机构地址、read 长度、submitter 等），`run` → `Run` |
| 编码 | 正确（urllib 取字节，XML 按 UTF-8 解析） | kingfisher 把无 charset 的 UTF-8 按 Latin-1 解码（实测 49/525 run 乱码），导入时**自动还原** |
| 联系人姓名/邮箱 | 不取 | 导入时丢弃 |

Polynoidae 实测（2026-10-27）：用 kingfisher 结果导入后 525/525 run、乱码 0；与内置结果同名列逐格比较，只有 `sample_name` 不同（474 格），因为 kingfisher 的 `sample_name` 是合成列（取 `sample name` 属性，没有则取 Title、library_name）。数据类型、样本、筛选结果完全相同。

推荐：直接用内置（一条命令、无需安装 kingfisher）；已经有 kingfisher 结果、或需要 read 长度等额外列时用 `--kingfisher`。

**BioProject 回填**（来自实测）：RunInfo 的 BioProject 可能为空（Polynoidae 51 个 DRR），XML 的 `STUDY/IDENTIFIERS/EXTERNAL_ID[@namespace="BioProject"]` 有值。`table` 生成 `BioProject_derived` = RunInfo 值，为空时取 XML 值；原 `BioProject` 列不改。Samples 表与 `select` 的分组都用它，避免不同研究因 BioProject 为空被并到同一组。

## 6. 命令行与输出目录

### 6.0 命令行（0.7.0）

全部子命令由 `cli/parser.py` 的工厂建立，严格解析：`allow_abbrev=False`，不用 `parse_known_args`，未知参数退出码 2；`-h` 与参数错误不建目录、不写 `run.log`。公共选项（`--no-log -q -v`）位置无关。没有位置参数 `taxon`，输入由参数组给出：

```
organise-sra inventory (--taxon T [--taxid N] [--query Q] | --runinfo-file F | --runs F [--column C] [--sheet S] / -r RUN... / -p PRJ...) [--name N] [-o DIR] [--report-dir DIR] [--email E] [--api-key K] [筛选选项]
organise-sra fetch  <输入源> [--out FILE|-] [--format tsv|csv] [--state-dir DIR]
organise-sra runinfo|annotate|taxonomy|table|select|brief|dist|result|worms|clean [DIR] [--name N | -o DIR] [...]   # DIR = 项目目录位置参数
organise-sra lineage TABLE [--column C] [--sheet S] [-o DIR] [--with-metadata]
organise-sra genome [DIR | table.tsv | <输入源>] [--refresh] [...]
organise-sra download [DIR | --taxon T | <输入源: --runs/-r/-p/--runinfo-file>] [--type T --top N --project-policy strict|fill|each --worms --max-gb G] [--long-read both|hifi|ont --max-project-gb 20 ...] [--source --downloader --max-rate --backend ...] [kingfisher 选项]
organise-sra doctor [--no-probe --reprobe --json] [--benchmark [--apply --run SRR --mb N --timeout S]] (别名 tools) | clean
```

**慢速熔断（0.7.4）**：配置键 `download.min_speed`（如 `200K`、`1M`，默认空 = 关）与 `download.min_speed_time`（默认 30 秒），命令行 `--min-speed` / `--min-speed-time` 临时覆盖。`core/speed.parse` 先把它解析成整数字节/秒再交给传输层：aria2c 用 `--lowest-speed-limit`（按连接数均分；aria2c 没有时间窗参数，所以 `min_speed_time` 对它不生效）、curl 用 `--speed-limit` + `--speed-time`、urllib 在读循环里用滑动窗口（窗口走满才判，整个窗口没数据也算慢）。**wget 与 axel 没有原生支持，不传任何慢速参数，熔断对它们不起作用**；kingfisher / sra-tools 同样忽略并在 stderr 提示。熔断后 `classify_failure` 归为 `slow_speed`（先于 network 匹配），`fetch_file` 跳过原地重试，直接换回退链下一个源。批内降级（`acquire/sourcestate.py`）：同一个源连续 2 个不同 Run 慢速熔断或超时，就在本次运行内把它挪到回退链队尾（注意：这是字面队尾，与 benchmark 推荐里 sra-tools 垫底的规则不同），stderr 说明；只在内存，从不改写 config.json，下次运行仍按配置顺序。同一 Run 被 `--retries` 重试只算一次，成功一次即清零。

**doctor --benchmark（acquire/benchmark.py，只读，download 从不自动调用）**：默认测试 Run `SRR390728`（ENA 有 fastq.gz，NCBI SDL 有免费 S3 .sra；`--run` 可换）。每个 HTTP 源取该 Run 的真实文件，用 `Range: bytes=0-N-1` 经 urllib（遵循当前进程代理策略）读前 `--mb`（默认 8）MiB 到内存后丢弃，报 TTFB、MB/s、格式（fastq.gz / .sra 需转换）、状态 ok/timeout/blocked/unavailable。aria2c 经 `core/tool_env.find_tool` 查找（不安装），找到则在最快的源上各跑 5 s 对比单连接与 8 连接（落盘量按 st_blocks 计，临时目录用后清理，经 `core/procs`），增益 ≥ 1.3x 推荐 aria2，否则 curl；找不到就跳过并说明。排序规则：按实测有效速率降序，fastq.gz 源速率除以命名常量 `FASTQ_PREFERENCE = 0.70` 再比（不低于 .sra 源的 70% 即排前），不可用的排后，sra-tools 固定垫底。不加 `--apply` 配置不变；加 `--apply` 写 config.json 的 `native.sources`（回退链）、`kingfisher.methods`、`native.transport`（仅当多连接对比实测过）、`native.benchmark_at`，原来固定单源（`native.source` 非 auto）则重置为 auto 并提示。优先级：`native.source == auto` 时按 `native.sources`（未配置沿用默认 SOURCE_CHAIN），命令行 `--source X` 覆盖配置。不探测 ascp。

**网络调试**：`--network-debug`（别名 `--debug`）把诊断写到 stderr，可用于 `doctor --benchmark` 和 `download`。记录 HTTP 方法、URL、代理选路、状态和建连耗时，以及 NCBI 重试等待时间和异常栈。下载还记录数据源顺序、慢速阈值、后端尝试耗时及回退原因。URL 中的代理凭据、NCBI 身份及常见签名参数在诊断中脱敏。代理策略来自 `--proxy` / `--no-proxy`、兼容参数 `--ncbi-proxy`、`network.proxy` 或默认 `auto`，按此顺序取值。


输入源三类互斥：{`--taxon/--taxid/--query`}、{`--runinfo-file`}、{`--runs/-r/-p`，可叠加}；单独给 `--query` 退出码 2。同名异义已改名：`annotate --annotations`（原 `--kingfisher`）、`download/tools --kingfisher-bin`、`runinfo --runinfo-file`（原 `--runinfo`）、`lineage --with-metadata`（原 `--full`）。`all` 已删除（`organise-sra all Foo` 退出码 2，不建目录）。

身份优先级（邮箱与 key 各自判定，`ncbi/eutils.py:identity_sources`）：命令行 > 环境变量 `NCBI_EMAIL`/`NCBI_API_KEY` > `config.json` 的 `ncbi` 段（含旧顶层键）> 旧 `~/.config/organise_sra/ncbi.json`（固定路径兜底）。key 不打印、不写入输出；show / get / doctor 脱敏（≥20 位留前后各 4 位，否则 `****`）。

### 6.0 统一筛选引擎与 download 表模式

`selection.py` 是 `select` 与 `download` 共用的筛选引擎：`params(a)` → `select_units(table, cols, p, worms)`。`--type` 一套词表，不分大小写、`-` 与 `_` 等价。物种键默认 TaxID；`--worms` 时复用 `taxonomy/wormsmap.py` 的合并键（种及种下按 valid_AphiaID）。`--project-policy`：`strict`（默认，每物种锁定最优 BioProject，不跨项目补）、`fill`（不足 N 时由次优项目补，标 `fill_from_other_project`）、`each`（每物种×每项目各取 N；给了 `--group-by` 即此策略）。最优项目得分 `(min(候选数,N), 总Gb, 发布日期, BioProject)`。无 BioSample 的记录保留，`sample_key_kind=run_fallback`；`--require-biosample` 排除。`--sample-runs all|best`，输出列 `runs_in_sample`。显式 `select` 不给 `--tag` 时自动命名（如 `hifi_top3`）；inventory 的清单仍是 `default`。

`download` 表模式（`fetch/tablemode.py`）：没有 `-r/-p/--runs/--runinfo-file/--long-read`，已知项目目录（位置参数、`-o`、`--name`、`--taxon`），且给了 `--taxon/--taxid` 或任一筛选条件时触发。无 `table.tsv` 且给了 `--taxon` 先自动跑 `inventory`（透传 `--worms` 与 NCBI 身份），终端标「盘点 → 筛选 → 下载」；`--dry-run` 只打印 物种 | BioProject | 类型 | 样本 | Run | Gb 预览；没有筛选条件时读 `lists/run_list_default.txt` 并提示。确认总量沿用 `--confirm-gb` 与 `--yes`（非交互须 `--yes`，否则退出码 3）。表模式里 `--max-gb` 是单样本上限；`--max-project-gb`、`--long-read`、`--max-run-gb`、`--over-limit`、`--include-unknown`、`--runinfo-file` 与之互斥（退出码 2）。

### 6.1 长读长限量下载：`download --long-read`

`--long-read {both,hifi,ont}` 才启用本模式（不给则 download 行为不变）。参数：`--max-project-gb`（旧名 `--max-gb`，仍可用但打印弃用提示；默认不限量（0.7.2 起；旧默认 20），GiB，每个输入 BioProject 单独的上限，按 RunInfo `size_MB` 计，`cap_MiB = int(max_gb×1024)`，≤0 退出码 2，只与 `--long-read` 合用）、`--over-limit {skip,smallest}`（默认 skip）、`--include-unknown`（`PacBio_unknown` 当 HiFi 候选）、`--confirm-gb`（默认 200）、`--yes`、`--max-runs`（默认 5000）。只能与 `-p`、带项目号的 `--runs`、`--runinfo-file` 合用（后者取 RunInfo 的 BioProject 列作 input_bioproject）；与 `--taxon` 互斥。

**候选与排除**（计划里每个 run 都有一行和一个 reason）：`type`（long_type_derived 不在所选类型：both={HiFi,ONT}，hifi={HiFi}，ont={ONT}；CLR、短读长、other_strategy 一律排除）、`size_zero`（size_MB≤0，如 ERGA 的 pod5 占位 run）、`selected`、`over_limit_smallest`、`run_over_limit`（单个 run 就超过上限）、`cap_full`（单个不超限但放不进剩余容量）。

**选择算法**（每个 input_bioproject 独立；HiFi 与 ONT 共用一个上限）：0/1 背包，物品为候选 run，重量与价值都是 `int(size_MB)`，容量 `cap_MiB`，目标选中总量最大且 ≤ cap；平手先比 run 数（少者优先），再比排序后的 run 号元组（字典序小者优先）；字典 DP，复杂度 ≤ O(n×cap)。**不用降序贪心**：实测 PRJEB57261 贪心 12.2 GiB、最优 16.3 GiB，PRJEB73889 贪心 11.3、最优 19.8。一个都放不进时：skip 选 0 个；smallest 选最小的 1 个（同大小取 run 号小者）并标"超限"。

**输出**（`lists/`）：`longread_plan.tsv`（`input_bioproject Run long_type_derived size_MB selected reason`，按 (项目, Run) 排序）、`longread_summary.tsv`（`input_bioproject candidates candidate_MiB selected selected_MiB cap_MiB`，每个输入项目一行，空项目全 0）、`run_list_longread.txt`（选中的 run；没选中则不写）、`projects_empty.txt`。终端每项目一行：`PRJEB64071  候选 2 run 20.6 GiB → 选 1 run 11.4 GiB (上限 20 GiB)`；选 0 个时另起一行警告。

**确认**：`--dry-run` 写完文件即退出（退出码 0，不查找、不要求 kingfisher）；否则有 `--yes` 直接下载（计划总量超过 `--confirm-gb` 时仍须终端确认）；否则 stdin 是终端时询问 y/N；否则退出码 3 并提示加 `--yes`。下载交给现有 kingfisher 调度，输入为 `run_list_longread.txt`。

**完成标准**（`tests/fixtures/longread/` 四个 BioProject 的真实夹具）：`download -p PRJEB64071 --long-read both --max-project-gb 20 --dry-run` 列出 ERR11673232（HiFi，9406 MiB，cap_full）、ERR11673233（HiFi，11657 MiB，selected）、ERR11679386（Hi-C，other_strategy）；两个 HiFi 合计 20.57 GiB 超过 20 GiB，只选 1 个，是正确结果。

### 6.2 输出目录分层

数据 TSV 留在项目根目录（数据契约不变），其余按类分层：

| 0.6.0 路径（项目根） | 0.7.0 路径 |
|---|---|
| runinfo annotate taxonomy table samples species_summary brief dist 的 .tsv | 不变（根） |
| `<name>_SRA_<date>.xlsx` `<name>_brief_<date>.xlsx` `<name>_dist_<date>.xlsx` | `reports/` 同名 |
| `run_list_<tag>.txt` `selected_<tag>.tsv` `runs_not_found.txt` `annotate_missing.txt` `taxonomy_missing.txt` | `lists/` 同名（**为空时不写**） |
| `manifest.json` `sra_uids.txt` `update_history.tsv` `runs_new.txt` `runs_changed.txt` `table.stamp.json` `download_history.tsv` | `state/` 同名 |
| `run.log`、`worms.tsv`、`worms_unmatched.txt` | 根 |
| （新增）`longread_plan.tsv` `longread_summary.tsv` `run_list_longread.txt` `projects_empty.txt` | `lists/` |

`layout.py` 统一计算路径：`at()` 只算路径（读），`out()` 建好子目录再给路径（写）。**项目自动识别**（`project.py`）：没给 `-o`/`--name` 时，当前目录有 `runinfo.tsv` 用当前目录；否则取唯一的 `*_sra` 子目录；有多个退出码 2 并列出。**`state/runs_changed.txt`**：runinfo 每次把新增与修改的 run 并入（取并集），annotate 成功后才清空，失败则保留。0.6 的扁平目录不迁移，须重跑。

## 7. 可靠性与性能

| 风险 | 处理 |
|---|---|
| 分页漏条 | history server 分页；唯一 Experiment = esearch Count，不符 → `ok=false`、退出码 1 |
| NCBI 错误页 / `<ERROR>` / JSON error / 截断响应 | 判为失败，指数退避重试 5 次；页内 run 数校验 |
| 检索式过长（HTTP 414） | 自动改 POST |
| 限速 | 有 key 0.11 s/次，无 key 0.35 s/次 |
| XML 实体攻击 | 含 `<!ENTITY` 的响应直接拒绝（标准库 ElementTree 不加载外部实体） |
| 合并错位 | 按 Run / TaxID 合并，断言行数不变（旧脚本按行号拼表曾错位） |
| 大类群 | Excel 流式写入；Annelida 14,641 run × 369 列：全流程约 8 分钟、峰值 0.7 GB |

测试：全部离线（假 HTTP 传输），`tests/golden/` 为 0.6.0 基线逐文件比对；联网回归 `tests/check_polynoidae.py`。

### 7.1 0.7.0 缺陷修复清单

| 编号 | 修复 |
|---|---|
| F05 | 单独给 `--query` 退出码 2 |
| F06 | `io/intable.py` 识别项目号 |
| F10 | 布局按 run 精确比较（`classify._keep`） |
| F11 | result 补 `norm_taxid`，dist 与 result 共用 `ncbi.parse.norm_taxid` |
| F12 | worms 跨门回退时写 `phylum_mismatch`；下游 `--worms` 视其为未匹配，保留 NCBI 分类（`name_source=ncbi_phylum_mismatch`，`tests/test_wormsmap.py`） |
| F13 | `runs_changed` 累积，annotate 成功后才清空 |
| F14 | download 记录日志起始 offset，只解析本次尝试新增的部分 |
| 其他 | table 指纹补全；annotate 补取失败写日志；空清单不写；非 run 号条目非零退出；lineage 补公共参数；`--dry-run` 不要求 kingfisher；`lineage` 的 `--ncbi-proxy`；genome 不再用 argparse 旧入口 |

### 7.2 模块结构（0.7.3 重构进行中: P1–P2 已落地）

```
src/organise_sra/            层级: 只允许 import 更低层 (tests/test_architecture.py 强制 L0–L4)
  core/      L0  args config exceptions io/(tsv xlsx intable sheets) layout paths procs progress project runlog tool_env
  ncbi/      L1  eutils (唯一的 NCBI 出口) parse options
  taxonomy/  L2  cache dump lineage options names worms wormsmap
  catalog/   L3  runinfo annotate taxonomy_step table classify typedict source runinfo_file categories rules.json typedict.json
  curate/    L4  pipeline (run_step / run_inventory) select selection contract exportruns clean reports/(brief dist result genome lineage) taxa/(command inputs table_mode)
  fetch/     L5  download backends downloaders sources config kingfisher longread tablemode (P3/P4 再拆)
  cli/       L6  main.py (入口、退出码) parser.py (子命令工厂, 严格解析); configcmd.py
  旧路径垫片 (steps/ reports/ taxa/ 及顶层旧文件) 仅供测试过渡, P6 删除
```

## 8. 路线图

按对用户的价值排序；每项先写失败测试再实现。

| 版本 | 项 | 理由 / 依据 |
|---|---|---|
| 0.2 | `geo_loc_name_derived`、`lat_lon_derived`：把 ENA 系属性（`geographic location (country and/or sea)`、`(region and locality)`、`(latitude)`、`(longitude)`）归一到同一列 | 实测 Polynoidae 85 个 ERR run 的 `geo_loc_name` 全空，地名在另一套属性名里；所有工具都没做 |
| 0.2 | `organise-sra download --name <name> [--tag] [-j]`：生成 `download_<tag>.sh`（kingfisher get 命令、方法回退顺序、输出目录、断点续跑）；`--execute` 在 PATH 有 kingfisher 时直接执行 | 用户分工：下载用 kingfisher；本软件只把命令写全、写对 |
| 0.2 | `--runs` 直接接受 `runs_not_found.txt` / `annotate_missing.txt` 重试 | 借鉴 q2-fondue 失败项回灌 |
| ~~0.3~~ 0.5 ✓ | 增量更新：UID 比对新增/删除 + `[MDAT]` 修改日期找修改；annotate 只重取变化 run；table 输入不变跳过 | 需求 12；Annelida 再跑 2.7 分钟 → 7 秒，结果与全量一致 |
| 0.3 | 覆盖度估算：按同种/同属基因组大小（GoaT API）把 Gb 换成 ×，浅层/深度按覆盖度判 | 需求 13；数据量阈值对基因组大小差异大的类群不准 |
| 0.3 | 可选列：机构地址、read 长度均值/标准差（XML `Statistics`） | 实测 kingfisher 有、我们没有 |
| 0.4 | 下载清单附 ENA md5 与文件大小（ENA filereport，只对已知 run，不作入口） | 借鉴 ffq；ENA 不作类群入口（实测召回 48%） |
| 0.4 | 多类群批量：`organise-sra inventory --taxon Polynoidae --taxon Nereididae ...`（未实现，设想），汇总一张跨类群 Summary | 用户常同时盘点多个科 |

不做：ENA 作为检索入口（实测召回不全）；自己实现下载；`sra-db-be` 等非官方接口（iSeq issue #67 记录其元数据不完整、重复）。

## 9. 与 yzz 分类工作流的关系

yzz 的 `python3 yzz.py sra ...` 曾调用本包的 `all`；0.7.0 删除 `all`，yzz 须改调 `inventory` 与输入源参数（未做）。yzz 将改为调用本包（同 gb2taxonomy 的做法：`vendor/organise_sra`，`pip install -e`），输出目录用 `--outdir projects/<Taxon>/02_原始数据/sra --report-dir projects/<Taxon>/04_处理数据/sra`，保持现有路径不变。本包本身不知道 yzz 的目录约定。

## 10. 竞品对比

详见 [benchmark.md](benchmark.md)。要点：

- **实测**（Polynoidae 525 run，同机同网络）：kingfisher、pysradb、EDirect 与我们取回的数据**逐 run 一致**（EDirect RunInfo 47 列逐格相同），说明数据源与解析正确。差别在于：只有 organise_sra 能按类群取全、带分类阶元和数据类型、出 Excel；依赖 0 个（其他工具 33–154 个 conda 包）；kingfisher/pysradb 有 48–49 个 run 文本乱码；pysradb metadata 一次超过约 270 个 run 即崩溃（HTTP 414）；ffq 不含 LibraryStrategy 与样本属性，且对 DRR 全部失败；EDirect 取 RunInfo 要 6–7 分钟。
- **调研**（24 个工具）：没有工具同时做到"类群入口 + 条数核对 + 样本全部属性 + 门–种阶元 + 数据类型 + Excel/下载清单 + 零依赖"。最接近的是 kingfisher（元数据最全，但无类群入口与阶元）和 EDirect（积木，需要自己拼）。
- **我们的不足**（已按实测修复两项）：BioProject 不回填 → 已修复；`SAMPLE/DESCRIPTION` 漏取 → 已修复；缺机构地址、read 长度等列，ERR 样本地名未归一 → 路线图。

## 11. 版本与兼容

0.7.2（默认不限量与 kingfisher 配置，数据契约不变）：`download` 所有模式默认不限量（`--long-read` 不再默认 20 GiB；只有显式 `--top N`（目录 / `--taxon` 模式；Run / 项目清单模式给 `--top` 报错）、`--max-project-gb`、`--max-run-gb`、`--max-gb` 才限量），`--confirm-gb`（默认 200）保留；`select` 默认仍 `--top 3`，新增 `--all`（= `--top 0`，tag 为 `<类型>_all`，与非 0 的 `--top` 同用报错）；新增 `--kingfisher`（= `--backend kingfisher`，与显式 `--backend` 其它值 / `--source` / `--downloader` 冲突报错，找不到 kingfisher 报错并提示 `config set conda_env` / `config set tools.kingfisher`，不静默回退）；`config set kingfisher_env`（= `conda_env`）；conda 环境按名字找不到时回退 `conda info --base`（`tool_env.conda_info_base`，20 s 超时，失败安全）；`doctor` 打印默认后端（default / config）与 conda_env → 环境目录 → `bin/kingfisher` → 可执行状态；终端与文档统一称 Run（不再用“登录号 / 条目”指 SRR/ERR/DRR）。

0.7.1（命令行与下载整理，数据契约不变）：`download` 的运行期拆成 `fetch/runner.py`（并发池、单 run 下载）和 `fetch/status.py`（状态表、失败清单、合并、退出码），`download.py` 只是门面；失败清单只有 `failed_runs.txt`（`runs_failed.txt` 已删）；`select` 与 `download` 新增 `--export-runs <路径|->`（纯清单，`-` 时日志转 stderr，可接管道），`download -` 读标准输入，`--dry-run` 写 `lists/run_list_plan.txt`；`doctor` 有任一下载手段即退出 0（`tools` 别名保持旧规则）；`--max-gb` = 单样本 Gb，`--max-project-gb` / `--confirm-gb` = 压缩 GiB，表里没有 `size_MB` 时提示“按碱基估算”；顶层 `-h` 分四组。

0.7.0 不兼容 0.6.x：无 `all`、无位置参数 taxon、无别名与 shim、无目录迁移。0.6 的扁平输出目录须重跑。数据契约不变：`runinfo.tsv` / `table.tsv` 的列、`_derived` 后缀、增量结果与全量逐列一致（`tests/golden/` 的 0.6.0 基线逐文件比对保证）。

## 附录：需求表（沿用 yzz sra 模块）

| # | 需求 | 来源 | 状态 |
|---|---|---|---|
| 1 | 自动获取类群的 SRA RunInfo，不再手动从网页下载 | 用户 2026-10-27 | ✅ |
| 2 | 也可输入 SRR 号列表或网页下载的 RunInfo | 用户 | ✅ |
| 3 | 补 metadata（参考 kingfisher annotate） | 用户 | ✅ |
| 4 | 自动补分类信息（门–种），整合成系统总表 | 用户 | ✅ |
| 5 | 区分浅层 WGS / 全基因组 / 转录组等 | 用户 | ✅（阈值可改） |
| 6 | 减少打开文件、手动整理 Excel | 用户 | ✅ |
| 7 | 筛选后得到下载清单 | 用户旧脚本 | ✅ |
| 8 | 不自己实现下载，用 kingfisher | 用户 | ✅ |
| 9 | 不按 BioProject 绕路、不用自由文本检索 | 实测 | ✅ |
| 10 | 不硬编码 API key / 邮箱 | 旧脚本问题 | ✅ |
| 11 | 失败不静默 | 旧脚本问题 + 实测 | ✅ |
| 12 | 增量更新 | 设计 | ⏳ |
| 13 | 用基因组大小估算覆盖度 | 设计 | ⏳ |
| 14 | WGS+PCR 不排除，只在 QC 提示 | 实测 | ✅ |
| 15 | 1.5 万 run 规模可在合理时间/内存内出 Excel | 实测 | ✅ |
| 16 | 安装方便：只用 Python 标准库 | 用户 | ✅ |
| 17 | 做成通用软件，上传 GitHub `organise_sra` | 用户 2026-10-27 | ✅ 0.1.0 |
| 18 | 整合本地 kingfisher 批量下载脚本，方便以后下载（并行、md5、续传、BioProject、检查） | 用户 2026-10-28 | ✅ 0.2.0 `download` |
| 19 | 给 SRR 清单或表格某列，自动取分类阶元并写回原表 | 用户 2026-10-28 | ✅ 0.3.0 `lineage`；`--runs` 支持 `--column`/xlsx |
| 20 | 下载时可指定 kingfisher 的 conda 环境或路径，自动激活，默认自动检查可用软件 | 用户 2026-10-28 | ✅ 0.4.0 `--conda-env`/`--kingfisher`、`tools` |
| 21 | ascp 装好并测通 | 用户 2026-10-28 | ⚠️ 已装、找到可用密钥；本机网络 SSH 握手被干扰，需代理 TUN 模式（见 kingfisher.md §6.4）；自动检测，通了才用 |
| 22 | 自动整理某科/门/种的全基因组组装数据，免去手动筛选 | 用户 2026-10-28 | ✅ 0.4.0 `genome` |
| 23 | 分类阶元与元数据获取要高效 | 用户 2026-10-28 | ✅ 0.4.0 直连+并行+缓存，Polynoidae 45 s → 12 s |
| 24 | 一次获取后只检查变化部分，更新要快 | 用户 2026-10-28 | ✅ 0.5.0 增量更新（UID 比对 + MDAT），Annelida 再跑 2.7 分钟 → 7 秒 |
| 25 | 精简登录号表（科/属/种/数据类型/登录号）与科级分布表 | 用户 2026-12-04 | ✅ 0.6.0 `brief` / `dist` |
| 26 | dist 属级 Summary 页（样本数块 + Gb 块，含合计行）；长读长按 `long_type_derived` 拆 HiFi/CLR/ONT，长读长转录组记 long_RNA；`table` 新增 `long_type_derived` / `long_type_rule_derived` 列；PacBio 无其他信号时 Sequel II→HiFi、Sequel→CLR，文本/文件名明确写 CLR/subreads 先于型号 | 用户 2026-12-05 | ✅ 分支 feat/dist-summary（未升版） |
| 26 | WGA 归入 WGS 阈值；mt 可拼性；只到属记录的 id_level | 用户 2026-12-04 | ✅ 0.6.0 `mt_assembly_derived` `id_level_derived` |
| 27 | 按学名核对 WoRMS；中间文件可清理 | 用户 2026-12-04 | ✅ 0.6.0 `worms` `clean`；按 WoRMS 体系出表、heatmap 移植、改名 ogs 待做 |
| 28 | 元数据可用本工具或 kingfisher annotate | 用户 2026-10-27 | ✅ `annotate --annotations`（§5；0.6 为 `--kingfisher`） |
| 29 | 一次性大重构，升 0.7.0；不兼容 0.6，不写兼容层与迁移 | 用户 2026-12-04 | ✅ 0.7.0 |
| 30 | download 默认不限量（保留 `--confirm-gb`）；`select --all`；`--kingfisher`；`config set conda_env / backend`；doctor 显示默认后端与环境解析；统一称 Run | 用户 2026-12-06 | ✅ 0.7.2 |
| 30 | 按 BioProject 取 HiFi/ONT 长读长并限量（默认每项目 20 GB，按 SRA 大小） | 用户 2026-12-04 | ✅ 0.7.0 `download --long-read`（§6.1） |

## 0.7.3 重构（2026-12-06，不改数据契约）

分层（`tests/test_architecture.py` 强制，只许向下 import）：L0 `core` < L1 `ncbi` < L2 `taxonomy` < L3 `catalog` < L4 `curate` < L5 `acquire` < L6 `cli`。旧路径垫片（`steps/` `reports/` `io/` `taxa/` 及顶层 `classify.py` 等）已全部删除，规则 12 禁止再出现。

命令由静态注册表（`cli/registry.py`）登记，共 11 条：inventory select report stats download fetch taxa worms config doctor clean。旧名（runinfo annotate taxonomy table brief dist result genome lineage tools）退出码 2 并打印迁移写法。

| 0.7.2 | 0.7.3 |
|---|---|
| runinfo / annotate / taxonomy / table | `inventory --only STEP`、`--from STEP` |
| brief / dist / result / genome | `report brief\|dist\|result\|genome` |
| lineage | `taxa --table` |
| tools | `doctor` |

下载：`DownloaderBackend` 注册表，Source × Transport 拆分，`acquire/choose.py` 选后端；`--backend` 长期公开，`--native/--kingfisher/--iseq` 互斥快捷；原生 ascp 只预留接口（doctor 显示“未启用”）；sracat-rs 已移除。`-q` 下失败行与连续失败预警写 stderr。

配置 v2：磁盘分段 version / ncbi / download / native / kingfisher / iseq / tools；无 `version` 的 v1 文件内存迁移，读取不写盘；`config migrate/set/unset/init --force/reset` 写回 v2，先备份 `config.json.bak`，权限 0600，临时文件 + `os.replace`，不写 `ncbi.json`。`download.threads` 在 download 段。

0.7.3 未实现（计划项）：`ncbi.proxy` 与另外 10 个新配置键、`kingfisher.args`、`iseq.args`、`iseq.conda_env`、`--iseq-bin`、tools 段的 axel/curl/wget/fastq_dump/pigz/conda_base 键。

## stats 命令（类群数据类型分布）

`curate/stats.py`，只读统计，不建项目目录。来源：类群名（现取 RunInfo，临时目录用完即删，`--keep [PATH]` 才保存）、RunInfo 文件、项目目录或 table.tsv。
- 口径：RunInfo 来源默认 coarse，`classify.coarse_type()`：RNA-Seq 按 LibrarySource 分 `scRNA` / `RNA-Seq_unsplit`，long_read_RNA 为 `long_RNA`，其余沿用 `category_derived`；table.tsv 默认 fine，用 `dist_type()`（默认行为不变，`coarse=True` 为新增可选参数）。
- 列：[rank], data_type, [n_taxids], n_samples, n_runs, total_Gb, download_GB（`size_MB*1048576/1e9`，与 classify.py 一致）；口径说明在页脚 / xlsx Notes 表，导出 tsv/csv 保持干净。
- `n_samples` 去重（0.7.4）：按 `sample_key_derived`，其次 `BioSample.strip()`，再其次 `Run` 去重；`--mode raw` 与 coarse 的总计一致。
- `--field COL:PATTERN`：不区分大小写正则，多个 `--field` 取交集。`instrument` 别名同时检索 `Platform` 与 `Model`，任一列命中即保留；输入缺其中一列时按剩余列过滤，脚注显示 `Platform|Model~/…/i`（`curate/fieldfilter.py`）。
- coarse 按 `LibraryStrategy` 归并，不依赖 annotate（`catalog/classify.py` 的 `COARSE_MERGE`）：`RAD-seq` = RAD-Seq + GBS；`methylation` = Bisulfite-Seq + MeDIP-Seq + MBD-Seq + MRE-Seq；`other_RNA` = EST + FL-cDNA + miRNA-Seq + ssRNA-seq。`--mode raw` 不归并。`curate/definitions.py` 的定义表（`.definitions.tsv` 的 `raw_strategies` 列）同步。
- 位置参数防误判：像路径但不存在 → 退出码 1「找不到文件」。
- 测试：tests/test_stats.py（离线）。
