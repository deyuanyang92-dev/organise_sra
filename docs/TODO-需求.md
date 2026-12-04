# 需求清单（待开发）

用户 2026-12-04 提出，后续一并开发。

## 1. 类群 WGS / RNA 登录号精简输出
- 默认输出列只要：科、属、种、数据类型、登录号（SRR）。
- 其他信息（BioProject、Gb、平台、采集地、凭证号……）用参数追加，不默认输出。
- 现状：Excel 总表列很多；`select --type` 能出 run 清单，但没有这份精简表。

## 2. 某科 SRA 数据分布
- 维度同上：科 × 属 × 种 × 数据类型，给计数（样本数 / run 数）和登录号。
- 现状：有 `species_summary.tsv`（每个 TaxID 下各类型的样本数和 Gb）；本仓库没有 heatmap。heatmap 只在 vendor 0.1.0 副本 `/mnt/p/yzz-分类工作流/vendor/organise_sra` 中，是否移植待定。

## 3. 命令行重新设计
- 包名和命令从 `organise_sra` / `organise-sra` 改为 `ogs`。
- 去掉 `all` 子命令：不好记，也不好理解。替代方案待议（例如 `ogs <类群>` 直接跑全流程，或用有语义的子命令名）。
- 整体参数设计用户觉得别扭，需要重新梳理。
- 注意：yzz 工作流和 vendor 副本可能调用了旧命令名，改名前要先查清所有调用方。

## 补充决定（用户 2026-12-04 第二轮）
- 新增推断列 `mt_assembly_derived`（能否拼 mt）：判别用策略、平台、每样本碱基总量；**以 2 Gb 为界**（≥2 Gb 可拼，其余按档），阈值写进 `rules.json`，用户可用参数改。原 shallow/deep 分档保留。真实判据是全基因组大小与测序量的关系，难精确，先用经验阈值，标明未确证。
- 每步中间文件默认保留；另给用户最终结果文件；中间结果可用参数选择保留或删除。
- WoRMS（用户 2026-12-04 已定）：按学名查（不按 taxid）。零依赖是"最好"而非硬约束；可直接调 WoRMS 网页 REST 的名称匹配（AphiaRecordsByMatchNames，urllib 即可），也可借鉴 oworms 的 `WoRMS.match_names`（/root/github/oworms/src/oworms/api.py:276）。新增可选步骤 `worms`（放 EXTRA）。匹配不上的名称单独列出，不静默丢弃。此条覆盖此前"WoRMS 功能一律写进 oworms"在本项目中的适用。
- 只到属/科的记录（已定）：种列留空，另加 `id_level_derived`（科/属/种；标出 sp./cf./aff.），NCBI 原名另存一列。取代此前 "Genus sp." 占位决定。
- `--clean` 清理中间文件时，保留增量更新要读的 runinfo.tsv、sra_uids.txt、manifest.json。

## 进度（2026-12-04，0.6.0 已实现）
- 已做：需求 1（`brief`）、2（`dist`，heatmap 未移植）、WGA、`mt_assembly_derived`、`id_level_derived`、`clean`/`all --clean`、`worms`（独立步骤）。agy 审查（/mnt/p/organise_sra_runs/review/agy2.md）的边界已按保守方案定。
- 未做：需求 3（改名 ogs / 去 all，待查调用方）、按 WoRMS 体系出表（`table` 暂不读 worms.tsv）、heatmap 移植、`geo_loc_name_derived` 归一列（brief --add 只能追加现有列）。

## 待议（用户 2026-12-04：后续再改，先记下）
- 改名 `ogs` / 去掉 `all` 会不会影响 yzz 工作流与 vendor 副本的旧命令调用：改名前必须先查清所有调用方。

## 试跑记录
- Opheliidae（2026-12-04）：46 run、5 属、12 种，用时约 18 秒，manifest ok=true。结果在 /mnt/p/organise_sra_runs/Opheliidae_sra/（dist_summary.tsv、accessions_brief.tsv 由临时脚本生成，以后应改由软件命令生成）。
  - 发现 1：LibraryStrategy=WGA（全基因组扩增，5 run）没有归入 WGS 系列，单列为 WGA，需要决定怎么归类。
    - **已定（用户 2026-12-04）**：WGA 按样本数据量，与短读长 WGS 用同一套阈值，归入 shallow / deep_WGS (low_data 已于 0.7.2 删除)；在 category_rule_derived 注明来源是 WGA。
  - 发现 2：只鉴定到属的 TaxID（如 Ophelina，2 run）species 列为空，精简表里需要显示占位。
    - ~~**已定**：种名写成 "<属名> sp."，例如 "Ophelina sp."。~~ 已作废，见上方"补充决定"。
  - 发现 3：NCBI Taxonomy 把 Travisia 放在 Opheliidae 下，WoRMS 是另立 Travisiidae。是否按 WoRMS 校正、是否标注差异，待定。
    - **方向（用户 2026-12-04，后续开发）**：分类体系可以选 NCBI（默认）或 WoRMS，用参数切换；也可以两套并列输出，并标注不一致的地方。
    - WoRMS 查询调用用户的 oworms 软件；WoRMS 相关的新功能写进 oworms，不在本仓库重新实现。
