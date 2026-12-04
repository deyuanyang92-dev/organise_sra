# SRA 元数据模型（本软件的理解）

两侧词汇：**提交侧**（NCBI SRA 上传模板 *SRA_data*、*Library and Platform Terms*）与**检索侧**（RunInfo / EXPERIMENT_PACKAGE XML）。同一概念在两边列名和大小写不同，比较时一律不区分大小写。

| 概念 | 提交模板 | RunInfo 列 | 备注 |
|---|---|---|---|
| 策略 | library_strategy（35 个词，如 WGS、RNA-Seq、Hi-C、ATAC-seq、AMPLICON） | LibraryStrategy | 词表见 typedict.json `vocab` |
| 来源 | library_source（9 个：GENOMIC、TRANSCRIPTOMIC、METAGENOMIC、…、TRANSCRIPTOMIC SINGLE CELL） | LibrarySource | 单细胞是来源，不是策略 |
| 选择 | library_selection（33 个） | LibrarySelection | cDNA、PCR、RANDOM… |
| 布局 | library_layout: single / paired（小写） | LibraryLayout: SINGLE / PAIRED | 大小写不同 |
| 平台 / 型号 | platform + instrument_model | Platform + Model | 模板较旧，无 Revio 等新型号 |

层级：BioProject → BioSample → Experiment（策略/来源/选择/平台/布局）→ Run。BioProject 在 RunInfo 里可能为空（用 SRA XML 的 STUDY 补，`BioProject_derived`）。

软件内的边界：原始值不改；推断列带 `_derived` 后缀；取值不在 `vocab` 里的 `--type` 词直接报错。模板只用于学习词表，本软件不生成上传模板。
