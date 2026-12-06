# 类型字典 typedict.json

长读长怎么定义、`--type` 各预设什么意思、SRA 受控词表，都在一个文件：`src/organise_sra/catalog/typedict.json`（打包）。
判错或 NCBI 出新型号时改字典，不改代码。用户用 `download --type-dict FILE` 覆盖。

## 覆盖规则

- 用户文件 **深合并** 到内置字典：字典按键合并，列表和标量整体替换，值为 `null` 删除该键。只写要改的几条。
- 加载时校验：未知键、未知类型名、无效正则、预设引用不存在的列或类型，一律报错退出（退出码 2），不静默忽略。
- 例（加新型号、删一个预设、加一个预设）：

```json
{"long_read": {"models": {"Revio SPRQ": "HiFi"}},
 "presets": {"hifi-wgs": {"long_type_derived": ["HiFi"], "LibraryStrategy": ["WGS"]}, "amplicon": null}}
```

## 段落

| 段 | 内容 |
|---|---|
| `vocab` | NCBI SRA 受控词表：`library_strategy`、`library_source`、`library_selection`、`platforms`（平台 → 型号）。取自官方提交模板 *Library and Platform Terms*。模板较旧（无 Revio 等新型号），判别以 `long_read.models` 为准。用途：`--type` 的 SRA 策略词兜底、预设校验 |
| `platforms` | RunInfo `Platform`（大写）分类：`long` 长读长平台、`other` 非高通量（毛细管），其余算 short。决定 `platform_type_derived` |
| `metagenomic_sources` | 这些 `LibrarySource` 的 WGS 记为 `WGS_metagenomic`，不进 WGS 类 |
| `long_read` | `long_type_derived` 判别，见下 |
| `presets` | `--type` 的名字，见下 |

## long_read（run 级，classify.long_type）

先过三道门，再按 `order` 逐步判别，取首个命中；命中的规则写入 `long_type_rule_derived`。

1. 门：`LibrarySource` 不在 `sources`、`LibraryStrategy` 不在 `strategies`、`LibrarySelection` 在 `exclude_selections` → `other_strategy`。
2. `Platform` 在 `ont_platforms` → `ONT`；不在 `pacbio_platforms` → `short_read`；`Model` 含 `short_models` 任一子串（如 Onso）→ `short_read`。
3. PacBio 按 `order`（默认 `file, text, model, bytes_per_base`）：
   - `file`：`original_files`（SRA XML）上 `patterns.file` 的 HiFi / CLR 正则，**只命中一边**才算；
   - `model`：`Model`（小写）查 `models`（如 revio / sequel iie / vega / sequel ii → HiFi，pacbio rs / rs ii / sequel → CLR；0.7.1 起 Sequel II 无其他信号一律判 HiFi、Sequel 判 CLR）。文件名与文库文本若明确写 CLR / subreads 则先于 model 判 CLR；
   - `text`：`text_fields` 拼接后查 `patterns.text`，同样只命中一边；
   - `bytes_per_base`：size_MB×2^20/bases，按 `{model, min|max, type}` 条目判（默认 Sequel II ≥ 0.28 → HiFi；Sequel < 0.26 → CLR）。
4. 都没命中 → `PacBio_unknown`。

正则里 `{B}`、`{E}` 展开为单词起止边界（文件名里 `_`、`.` 也算边界，`\b` 不行）。

## single_cell（run 级，classify.rna_type）

`rna_type_derived`（scRNA / long_RNA / bulk_RNA / non_RNA）与命中规则 `rna_type_rule_derived`，`table` 写入 table.tsv，`download --type sc-rna|short-rna` 现场重判（不复用旧列；`--type-dict` 改了规则就按新规则）。
级联取首个命中（`order`，默认 `source, text, attribute`）：

1. `source`：`LibrarySource` 在 `sources`（`TRANSCRIPTOMIC SINGLE CELL`），不受 `strategies` 限制。
2. `text`：`text_fields`（experiment_title / study_title / design_description / study_abstract）命中 `patterns` 任一条（大小写不敏感，带 `\b`）。故意不含 Smart-seq（常用于微量 bulk）；`10x` 只认带上下文的写法（10x genomics / chromium / v1–4 / 3' / 5'），不认 10x coverage；`FINDROP` 不命中 `indrop`。
3. `attribute`：`attribute_columns`（single cell well quality、inferred cell type；不含通用 cell type）任一列有值且不匹配 `ignore_pattern`（空、NA、missing、not applicable、none 等占位符）。列不存在则跳过。

text / attribute 只对 `strategies`（RNA 类策略）内的 run 生效。非 RNA 策略 → non_RNA；非单细胞且平台为长读长 → long_RNA，否则 bulk_RNA。
`download --type` 用到 `rna_type_derived` 的预设（sc-rna、short-rna）会自动补取 SRA XML 的标题、摘要、样本属性（只对 RNA 策略的 run）。
`download --rules FILE` 覆盖 shallow/deep 阈值；`--platform` 的值不在 SRA 平台词表时在 stderr 警告。

## spatial_rna / methylation / rad_seq（run 级，字典驱动）

- `spatial_rna`：`rna_type_derived=spatial_RNA`，判定顺序 spatial_RNA → scRNA → long_RNA → bulk_RNA（互斥，空间先判，防 10x Visium 被单细胞的 10x 规则抢走）。RNA 策略内，`text_fields` 命中 `patterns`（visium、stereo-seq、slide-seq、spatial transcriptomics 等，带 `\b`，大小写不敏感）。预设 `spatial-rna`；`short-rna` / `long-rna` 同时排除 scRNA 与 spatial_RNA。
- `methylation`：`assay_type_derived=methylation`。级联：`strategies`（Bisulfite-Seq、MBD-Seq、MeDIP-Seq、MRE-Seq）；`text`：仅 `LibrarySource=GENOMIC` 且策略为 WGS / WGA / OTHER（排除 RNA-Seq，防 m6A / MeRIP 混入），命中 bisulfite、wgbs、rrbs、em-seq 等。预设 `methylation`。
- `rad_seq`：`assay_type_derived=RAD-seq`，排在 methylation 之后。范围 `LibrarySource=GENOMIC` 且策略不在 `exclude_strategies`（Hi-C、甲基化类、RNA-Seq、ATAC-seq）。级联：`strategies`（RAD-Seq）→ `text`（ddRAD、RAD-seq、2b-RAD、ezRAD、SLAF-seq、GBS 等）→ `selection`（策略为 OTHER / WGS / WGA 且 LibrarySelection 为 Restriction Digest / Reduced Representation；不覆盖 AMPLICON）。预设 `rad-seq`。
- `table` 写入 `assay_type_derived` / `assay_type_rule_derived`，字典进 table 跳过指纹；`dist` 的 data_type 统一为 methylation / RAD-seq / spatial_RNA。`download --type spatial-rna|methylation|rad-seq` 自动补取 XML 注释。
- 沙蚕科实测：RAD-seq 139（PRJNA750868 61 + PRJNA577895 78），methylation 2（PRJNA802599），spatial_RNA 0，Hi-C 4（bases>0）。
- `assay_type_derived` 与 `category_derived` 并存：WGS 策略的 RAD / 甲基化 run 在 `wgs` 预设里仍会被选中，要排除请改用专用预设。

## presets（download --type）

每个预设 = `列: [取值]`；列内 OR，列间 AND；`--type a,b` 是各预设 OR；取值大小写不敏感。可用列：
`category_derived`、`long_type_derived`、`platform_type_derived`、`LibraryStrategy`、`LibrarySource`、`LibrarySelection`、`Platform`、`Model`、`LibraryLayout`。
用到 `long_type_derived` 的预设会自动补取 SRA XML 注释（只对长读长平台的 run）。

`--type` 的取词顺序：预设名 → `category_derived` 名（如 shallow_WGS）→ SRA `LibraryStrategy` 词（如 ATAC-seq）→ 否则报错并列出可用预设。

内置预设（`download --list-types` 打印名称、说明、筛选条件）：`wgs`（二代 WGS/WGA，排除宏基因组；bases=0 的 run 一律不入候选）、`shallow-wgs`（样本汇总 < 10 Gb）、`deep-wgs`（≥10 Gb）、`hifi`、`ont`、`clr`、`pacbio-unknown`、`long-read`（HiFi+CLR+PacBio_unknown+ONT，只要高精度用 `hifi`）、`rna`、`bulk-rna`、`short-rna`（不含单细胞）、`long-rna`、`sc-rna`、`hi-c`、`atac`、`amplicon`。shallow/deep 的阈值只在 `rules.json`（`shallow_max_gb`）一处，`inventory` 与 `download` 共用。预设键写 `not_<列>` 表示排除。`download --platform short|long|ILLUMINA,DNBSEQ,...` 与 `--type` 取交集。

## 限量

`--max-run-gb`：单个 run（SRA 大小，RunInfo `size_MB`）上限，超过的 run 不进候选（plan 里 `reason=over_run_cap`）。
`--max-project-gb`（别名 `--max-gb`）：每个输入 BioProject 的总量上限，0/1 背包挑 run。顺序：先类型，再 size_zero，再 run 上限，最后项目上限。

## 报告格式

`table`、`brief`、`dist`、`result` 加 `--report-format xlsx|tsv|csv|all`（默认 xlsx）。数据 TSV（table.tsv 等）始终写；tsv/csv 多工作表时每表一个文件 `<名>_<工作表>.tsv`。
