# 参考：规则与字段

> 0.7.3 起命令为 10 条：`brief/dist/result/genome` 即 `report <种类>`，`lineage` 即 `taxa --table`，`tools` 即 `doctor`，`runinfo/annotate/taxonomy/table` 即 `inventory --only STEP`。下文旧名按此对照阅读（见 README §8）。

README 放不下的长尾规则。命令用法见 README，设计取舍见 [design.md](design.md)。

## 输入源参数

没有位置参数 `taxon`。输入由下列参数给出，分三类，**类与类之间互斥**：

| 类 | 参数 | 说明 |
|---|---|---|
| 类群检索 | `--taxon` 类群名、`--taxid` TaxID、`--query` 追加的 Entrez 子句 | 按 `txid<id>[Organism:exp]` 子树检索；`--query` 须与 `--taxon` 或 `--taxid` 同用，单独给退出码 2 |
| RunInfo 文件 | `--runinfo-file` | 网页 Send to → File → RunInfo 导出的文件，不联网取 RunInfo |
| run / 项目清单 | `--runs`（配 `--column`、`--sheet`）、`-r` 直接给 run 号、`-p` BioProject / SRA Study 号 | 三者可叠加；项目号展开成全部 run（`--max-runs` 限制单项目展开数，默认 5000） |

`--name` 是可选的项目名，只影响输出目录（默认 `./<name>_sra`）与文件名；缺省取 `--taxon`、清单文件名或第一个项目号。`-o` 指定输出目录；清单模式（`--runs/-r/-p`）下默认输出到当前目录。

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
| `select` | → `lists/selected_<tag>.tsv`、`lists/run_list_<tag>.txt`；`--export-runs <路径|->` 另导出纯清单（`-` = 只写 stdout，日志转 stderr） | 读 `table.tsv`（不再读 samples.tsv）。`--type` 用 dist 细分类：`bulk_RNA` `scRNA` `spatial_RNA` `long_RNA` `HiFi` `CLR` `ONT` `PacBio_unknown` `RAD-seq` `methylation` `shallow_WGS` `deep_WGS` `Hi-C` 等；别名 `RNA`=bulk_RNA,scRNA,spatial_RNA,long_RNA，`WGS`=shallow_WGS,deep_WGS；默认 `shallow_WGS,deep_WGS,bulk_RNA`；旧值 `RNA-Seq` 已删，未知类型退出并列出可用类型。`--min-gb/--max-gb` 闭区间，先过滤再分组（`--per sample` 看样本 total_Gb，`--per run` 看 bases/1e9）。`--group-by {species-project,species,project}` 默认 `species-project`（TaxID×BioProject×类型；`species`=TaxID×类型；`project`=BioProject×类型）。`--max-per-project N` 仅配 `--group-by species`，否则退出码 2。`--order {largest,smallest,random,newest,first}` 默认 `largest`（`newest` 按 ReleaseDate 新到旧）；`--seed` 配 `random`，不给则自动生成，并在 summary 和 run.log 打印。`--platform`、`--layout PAIRED|SINGLE|ALL`、`--per sample|run`。summary 打印全部生效条件 |
| `lineage` | SRR 清单或 TSV/CSV/xlsx 的一列 → `<文件名>_lineage.tsv/.xlsx` | = `taxa --table` 的别名（实现见 `curate/taxa/table_mode.py`）；= runinfo + taxonomy 两步，结果按行写回原表；`--column`、`--sheet`、`--with-metadata` |
| `genome` | 输入源 → `genome/` | 位置参数 TARGET 可为项目目录或裸 `table.tsv`；默认只读 `table.tsv`（必需列见 `contract.py`）；`--refresh`，或没有 `table.tsv` 但给了输入源时，才调用 runinfo / annotate / taxonomy / table 四步；既无表也无输入源则报错并提示先 `inventory`；`runinfo.tsv` 比 `table.tsv` 新时提示表可能过期；角色判定与评级规则见 `organise-sra genome -h` |
| `download --min-speed` | `--min-speed 200K` `--min-speed-time 30` | 慢速熔断：低于该速率（字节/秒）持续一个时间窗就放弃当前源，立刻换回退链下一个源；覆盖 config 的 `download.min_speed` / `min_speed_time`（默认 10K、60 秒，`0` 或 `off` 关闭） |
| `--proxy / --no-proxy / --ipv4` | `network.proxy`（默认 `auto`）和 `network.ipv4_only`（默认 `auto`） | CLI 优先于配置。`auto` 使用环境 HTTP(S) 代理。直连须用 `--no-proxy` 或配置 `network.proxy = "direct"`。`download --proxy-fallback-direct` 允许 `auto` 在代理端口均拒绝连接时回退直连。`--ipv4` 强制 IPv4。 |
| `--debug` | `doctor --debug` / `download --debug --dry-run` | 在 stderr 和日志中记录脱敏的代理、数据源回退和子进程诊断。下载写 `run.log`，体检写缓存目录内的 `doctor.log`。 |
| `doctor --benchmark` | `--apply` `--run` `--mb` `--timeout` | 实测 HTTP 数据源速率 + aria2c 多连接增益并打印推荐回退链；`--apply` 写 config.json（见 docs/design.md） |
| `tools` | — | `doctor` 的别名：检查 kingfisher 环境与各下载方法所需程序，ascp 真实试下载（`--no-probe` `--reprobe` `--json`）；旧规则：无 kingfisher 或无可用下载方法时退出码 1；`doctor` 本身只要有任一可用下载手段（aria2c / curl / wget / 内置 urllib）就退出 0，kingfisher 是可选后端 |
| `download` | `lists/run_list_<tag>.txt` / `--runs` / `-r` / `-p` / `-`（stdin，落 `lists/run_list_stdin.txt`）；`--dry-run` 写 `lists/run_list_plan.txt`；`--export-runs` → `fastq/`、`download_status.tsv`、`failed_runs.txt`、`state/download_history.tsv` | 混合清单里的项目号展开为 run 后去重；项目查不到 run 则不开始下载；kingfisher 后端每个 run 一次 `kingfisher get`，其余后端按数据源回退链取文件；只解析本次尝试的日志 |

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

### 按数据类型 / 限量下载：`download --type`、`--max-gb`

BioProject 清单（txt / 表格列 / `-p`）→ 按推断的数据类型（`category_derived`）筛选 → 每个项目单独限量。

```bash
organise-sra download --runs bp.txt --type wgs --max-project-gb 20 --dry-run   # 只要 WGS, 每个项目 <= 20 GiB, 先看计划
organise-sra download --runs bp.txt --type rna --yes                   # 只要转录组, 不限量
organise-sra download --runs bp.txt --max-project-gb 20 --yes                  # 不分类型, 每个项目 <= 20 GiB
```

- `--type`：逗号分隔，不分大小写。**`wgs` 只含二代短读长（`platform_type_derived=short`），不含 HiFi / ONT**；要 HiFi 用 `--type hifi`，全部长读长（HiFi+CLR+PacBio_unknown+ONT）用 `long-read`；`RNA-Seq` 作 `--type` 有歧义会被拒绝，用 `rna` / `bulk_RNA`。`download --list-types` 列出全部预设（`-v` 加筛选条件）。先查**字典预设**（`wgs rna hifi ont long-read hi-c atac amplicon sc-rna`），再查 `category_derived` 名（shallow_WGS 等），再查 SRA `LibraryStrategy` 词（如 ATAC-seq）。预设和长读长判别规则都在 `typedict.json`，用 `--type-dict FILE` 覆盖（深合并，`null` 删键），详见 [docs/typedict.md](docs/typedict.md)。不能与 `--long-read` 同用。
- `--max-run-gb`：单个 run 的上限（SRA 大小），超过的 run 不下载（`over_run_cap`）；`--max-project-gb`：每个项目的总量上限（旧写法 `--max-gb` 在 BioProject 模式下仍等价，会打印弃用提示；在已盘点目录里 `--max-gb` 表示单样本上限）。
- `table`/`brief`/`dist`/`result` 的 `--report-format xlsx|tsv|csv|all`：reports/ 下交付表的格式（默认 xlsx）。
- `--max-project-gb`：不给则不限量；给了按 0/1 背包选 run，单个 run 大于上限时跳过（`run_over_limit`）；大小未知（size_MB 为 0）的 run 在限量时跳过（`size_zero`）。`--over-limit`、`--confirm-gb`、`--yes` 同长读长模式。
- 类型按各 BioProject 展开的全部 run 判别（样本数据量来自 RunInfo 的 bases，与 `inventory` 同一套规则）。计划写 `lists/typed_plan.tsv`、`typed_summary.tsv`、`run_list_typed.txt`。
- 只接受项目号或 `--runinfo-file`，不接受 run 号和 `--taxon`。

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
| `--max-project-gb` | 不限量 | 每个输入 BioProject 的上限，单位 GiB，可为小数；按 RunInfo 的 `size_MB`（SRA 文件大小，不是 fastq 解压后）计算；`--long-read`、`--type` 默认都不限量（0.7.2 起），≤0 退出码 2 |
| `--over-limit {skip,smallest}` | skip | 一个 run 都放不进上限时：skip 选 0 个；smallest 选最小的 1 个并标"超限" |
| `--include-unknown` | 关 | 把判不出 HiFi / CLR 的 `PacBio_unknown` 当作 HiFi 候选 |
| `--confirm-gb` | 200 | 计划总量超过此值（GiB）时，即使给了 `--yes` 也须在终端确认 |
| `--yes` | 关 | 不询问，直接下载 |

只能与 `-p`、带项目号的 `--runs`、或 `--runinfo-file` 合用（后者的项目取 RunInfo 的 BioProject 列），不能与 `--taxon` 合用。

- 类型判别 `long_type_derived`：HiFi / CLR / ONT / PacBio_unknown / short_read / other_strategy；依据优先级为原始上传文件名 > 仪器型号 > 文库文本 > 字节/碱基比。**CLR、短读长、非基因组策略一律不选。** HiFi 与 ONT 共用同一个上限。
- 选择算法：每个项目一个 0/1 背包，让选中总量最大且不超上限；平手时 run 数少者优先，再比 run 号。不用降序贪心（实测 PRJEB57261 贪心 12.2 GiB，最优 16.3 GiB）。
- 先写计划再下载（`lists/` 下）：`longread_plan.tsv`（每个 run 一行，`selected` 与 `reason`）、`longread_summary.tsv`（每个项目一行：候选量、选中量、上限）、`run_list_longread.txt`（选中的 run；一个都没选则不写）。终端每个项目打一行，例如：`PRJEB64071  候选 2 run 20.6 GiB → 选 1 run 11.4 GiB (上限 20 GiB)`。
- `--dry-run`：写完计划即退出（退出码 0），不要求装有 kingfisher。无 `--yes` 且 stdin 不是终端时退出码 3（提示加 `--yes`）。
- 例（加 `--max-project-gb 20`）：PRJEB64071 的两个 HiFi run 合计 20.57 GiB，超过 20 GiB，所以只选 1 个（11.4 GiB），另一个记 `cap_full`；这是正确结果。

## 为什么按 taxid 检索，不按 BioProject 绕路

2026-10-27 实测：Polynoidae / Nereididae 按 taxid 直接检索不缺目标 run；BioProject 绕路补回 0 条，多出的全是非目标物种；且 Polynoidae 有 51 条 run 的 BioProject 为空，绕路反而会漏。

## WoRMS 步骤细节

`worms` 逐名称查 AphiaRecordsByName（批量 MatchNames 接口实测会挂起）。鉴定到种用种名，只到属/科用属名/科名（带 sp. 的按属查）；同名异物按 NCBI 门过滤，仍不唯一的列入 `worms_unmatched.txt`（ambiguous），不静默取第一条；跨门回退取到的记录在 `worms_note` 标 `phylum_mismatch`；异名取有效名的目/科/属；`family_agree` 标出与 NCBI 科不一致处（如 Travisia：NCBI Opheliidae / WoRMS Travisiidae）。`worms.tsv` 列：`TaxID query_name query_level AphiaID worms_status worms_valid_name worms_valid_AphiaID worms_order worms_family worms_genus match_type ncbi_family family_agree worms_note worms_phylum worms_class worms_authority worms_rank worms_environment worms_resolution`。`worms_resolution` 取值：accepted、synonym_resolved（异名且取到有效名记录）、valid_not_found（异名但有效名记录没取到，不拿异名记录冒充）、phylum_mismatch、no_match、ambiguous、no_name。`worms_environment` 由 WoRMS 的 isMarine / isBrackish / isFreshwater / isTerrestrial 标志拼成（`;` 连接）。WoRMS 属级记录的 `genus` 字段即属名（2026-12-05 对真实 API 核实），所以只到属的记录可直接取 `worms_genus`。

**下游消费**（`taxonomy/wormsmap.py`（`--worms` 或 `--worms-file` 读现成的 WoRMS 结果），`brief` / `dist` / `result` 的 `--worms`，`inventory --worms` 在 taxonomy 后先跑 worms）：只有 accepted / synonym_resolved 才覆盖 NCBI 的科 / 属 / 种与 class / order；其余回退 NCBI 原名，`name_source` ∈ `worms worms_synonym ncbi_unmatched ncbi_ambiguous ncbi_valid_not_found ncbi_phylum_mismatch`（phylum_mismatch 绝不覆盖）。新增列 `class order worms_environment name_source ncbi_family ncbi_genus ncbi_species`（`result` 不加 `--worms` 保持 6 列；`brief` / `dist` 默认输出不变）。非海洋只标 `worms_environment`，不过滤。`dist --worms`：仅种及种下（`id_level_derived=species` 且 `worms_rank` 为种或以下）按 `valid_AphiaID` 合并，TaxID 用 `;` 连接；`Genus sp. N` 按各自 TaxID 分行。旧版没有 `worms_resolution` 列的 `worms.tsv` 也能读（由 `worms_note` / `worms_status` 推断）。

## 配置与体检

配置文件 `~/.config/organise_sra/config.json`（`ORGANISE_SRA_CONFIG` 可换路径，只指 config.json）；值写入前校验，不合法退出码 2。`config set` 的键：`ncbi.email`、`ncbi.api_key`、`tools.<名>`、`download.<键>`（`download.` 前缀可省；别名 `jobs` `download_threads` `download_methods` `output_format` `output_directory`）。

- 邮箱、key 各自按优先级取值：命令行 `--email` / `--api-key` > 环境变量 `NCBI_EMAIL` / `NCBI_API_KEY` > config.json 的 `ncbi` 段 > 旧 `~/.config/organise_sra/ncbi.json`（固定路径，仅兼容兜底）。config.json 顶层直接写 `email` / `api_key` 的旧写法仍被读取。
- `config get <键> [--reveal]` 读生效值（含环境变量 / 旧文件来源），未设退出码 1；api_key 默认脱敏。含 key 时文件权限 0600。
- `config show` 的 `[ncbi]` 段与 `doctor` 都显示邮箱、脱敏 key（长 key 留前后各 4 位）及来源；缺邮箱时 `doctor` 提示。
- `config unset <键>` 回到默认；`config reset --yes` 删除整个配置文件。

## 其他

- **run.log**：每次运行在输出目录追加写 `run.log`（英文纯文本）：命令行、版本、各步参数最终值（api key / email 打码）、步骤前后文件（大小、行数、md5）、全部 NCBI / WoRMS 请求与重试、耗时、退出码。`--no-log` 关闭。
- **项目自动识别**：读已有项目的命令没给 `-o` 与 `--name` 时：当前目录有 `runinfo.tsv` 就用当前目录；否则取当前目录下唯一的 `*_sra` 子目录；有多个时退出码 2 并列出。
- **测试**：`python3 -m pytest -q`（离线）；联网回归 `PYTHONPATH=src python3 -m organise_sra inventory --taxon Polynoidae && python3 tests/check_polynoidae.py Polynoidae_sra`。
- 类型字典见 [typedict.md](typedict.md)；kingfisher 后端见 [kingfisher.md](kingfisher.md)；性能对比见 [benchmark.md](benchmark.md)。
