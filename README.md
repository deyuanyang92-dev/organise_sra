# organise-sra

盘点某个类群在 NCBI SRA 的原始测序资源（谁测了什么、多少数据），出 Excel 总表和 run 清单，并可批量下载。纯 Python 标准库，无第三方依赖。

三层彼此解耦，每层都能单独使用：

| 层 | 命令 | 做什么 |
|---|---|---|
| ① 获取与建表 | `fetch` `taxa` `worms` `inventory` | 取 NCBI RunInfo 与样本属性，补门–种阶元，判别数据类型，出 `table.tsv` 和 Excel。默认用 NCBI 分类，`--worms` 换成 WoRMS 有效名 |
| ② 表处理与筛选 | `brief` `dist` `result` `select` | 只读 `table.tsv`：按 `--type`、`--top 3`、`--project-policy`、`--sample-runs` 挑样本；导出纯 SRA 清单，或用 `>` `|` 交给 kingfisher / iseq / prefetch |
| ③ 纯下载 | `download` | 输入可以是清单、管道、项目目录、BioProject 或 `--taxon`，`--type` 词汇与 ② 相同；断点续传，失败写清单 |

## 1. 安装、更新与永久配置

```bash
pip install git+https://github.com/deyuanyang92-dev/organise_sra.git       # 安装 (Python >= 3.8)
pip install -U git+https://github.com/deyuanyang92-dev/organise_sra.git    # 更新 (开发副本: git pull && pip install -e .)
```

外部工具只在下载时用到，盘点不需要；全不装也能下（回退 urllib）。

| 工具 | 类别 | 用途 |
|---|---|---|
| aria2c（或 axel） | 可选加速 | 多连接下载，优先 aria2c |
| curl / wget | 兜底 | 下载 |
| pigz / gzip | 核心 | gzip 完整性检查与合并 |
| prefetch + fasterq-dump（sra-tools） | 回退 | ENA 没有该 run 的 fastq 时取 .sra 并转换 |
| kingfisher、iseq、ascp、sracat-rs | 可选 | 备选后端 / Aspera 传输 / 合并加速，见 [docs/kingfisher.md](docs/kingfisher.md) |

一次性永久配置（`~/.config/organise_sra/config.json`；命令行参数优先）：

```bash
organise-sra config set ncbi.email you@example.com   # NCBI 邮箱 (建议必填)
organise-sra config set ncbi.api_key YOUR_KEY        # 可选, 有 key 快约 3 倍; 文件权限 0600, 显示时脱敏
organise-sra config init --detect-tools              # 生成配置, 写入自动找到的下载工具路径
organise-sra config set conda_env kingfisher   # 指定 kingfisher 所在 Conda 环境名或路径 (别名 kingfisher_env)
organise-sra config set backend kingfisher     # 设为默认后端，后续 download 无需再加 --kingfisher
organise-sra config set tools.kingfisher /path/to/kingfisher   # 或直接指定可执行文件
organise-sra config set jobs 8                       # 同时下载的 run 数
organise-sra config show                             # 核对: 每项标 default / config 来源
organise-sra doctor                                  # 体检: 工具路径 / 版本 / 可用性, 默认后端 (default/config) 与 conda_env → bin/kingfisher 解析; 有任一下载手段即退出码 0
```

`organise-sra -h` 按四组列出全部命令；`<命令> -h` 看常用选项，`download --full-help` 看全部参数。配置键与邮箱 / key 优先级见 [docs/reference.md](docs/reference.md)。

## 2. ① 获取与建表

```bash
organise-sra inventory Annelida            # 首次全量: runinfo→annotate→taxonomy→table→select→brief→dist, 输出 ./Annelida_sra/
organise-sra inventory Annelida --worms    # 同上, taxonomy 后用 WoRMS 校正 (异名归并、补目 / 科)
organise-sra inventory Annelida            # 隔一段时间再跑: 增量, 只取新增 / 修改 / 删除的记录
organise-sra inventory Annelida --full     # 强制全量 (距上次全量超过 30 天也自动全量)
organise-sra fetch --taxon Annelida --out annelida.runinfo.tsv      # 只取 RunInfo 一个文件, 不建项目目录
organise-sra taxa -r SRR123 -p PRJEB64071 --out t.tsv                # Run / 项目 / TaxID -> 完整阶元
organise-sra worms Annelida_sra            # 单独跑 WoRMS 核对 -> worms.tsv
```

关键文件（在 `Annelida_sra/` 下）：`table.tsv`（②③ 的唯一输入）、`reports/*_SRA_<date>.xlsx`（总表）、`lists/run_list_default.txt`、`state/runs_new.txt`（本次新增 run）。NCBI 原列名和原值不改，推断列带 `_derived` 后缀并写明命中的规则。底层分步 `runinfo annotate taxonomy table` 可单独重跑。

## 3. ② 表处理与筛选

```bash
organise-sra brief Annelida_sra            # 科 属 种 数据类型 Run
organise-sra dist Annelida_sra             # 科×属×种×数据类型 分布
organise-sra result Annelida_sra --worms --report-dir result    # 一张交付表: family genus species category_derived Run Gb
organise-sra select Annelida_sra --type hifi --top 3             # 每物种 × 类型取最大的 3 个样本
organise-sra select Annelida_sra --type RNA --top 1 --project-policy fill   # 最优项目不足时由次优项目补齐
organise-sra select Annelida_sra --type shallow-wgs --sample-runs best --require-biosample
```

`--type` 不分大小写，`-` 与 `_` 等价（`hifi` `ont` `shallow-wgs` `bulk-rna` …），别名 `RNA` `WGS` `long-read` 展开为多个类型；`organise-sra download --list-types` 列全部。输出在 `lists/selected_<tag>.tsv` 和 `lists/run_list_<tag>.txt`，tag 自动取自条件（如 `hifi_top3`）。

导出纯 SRA 清单（一行一个 run，无表头，去重保序）：

```bash
organise-sra select Annelida_sra --type hifi --top 3 --export-runs hifi.txt     # 写文件
organise-sra select Annelida_sra --type hifi --top 3 --export-runs - > hifi.txt # 只有 run 号进 stdout, 日志全在 stderr
organise-sra select Annelida_sra --type hifi --top 3 --export-runs - | xargs kingfisher get -m ena-ascp ena-ftp -r
prefetch --option-file hifi.txt            # 或 iseq -i hifi.txt
organise-sra select Annelida_sra --type hifi --top 3 --export-runs - | organise-sra download -   # 接本工具的下载
```

## 4. ③ 纯下载

```bash
organise-sra download 1.txt --type hifi             # 最简: 输出到当前目录 (-o 默认 .), 默认不限量; 一次性用 kingfisher 加 --kingfisher, 换目录加 -o xxx
organise-sra download ids.txt                       # Run 清单 (一行一个 Run: SRR/ERR/DRR, 项目号可混写)
organise-sra download -r SRR123 SRR456              # 直接给号
organise-sra download PRJNA621514                   # BioProject: 展开成全部 run
organise-sra download Annelida_sra                  # 项目目录: 用 lists/run_list_default.txt
organise-sra download Annelida_sra --type hifi --top 3   # 现场筛选再下, 词汇与 select 相同 (download 不给 --top 就不限量; select 默认 --top 3, 不限量用 --all)
organise-sra download --taxon Polynoidae --type hifi --top 3 --dry-run   # 无目录先盘点, 只预览
organise-sra download PRJEB64071 --type hifi --max-project-gb 50         # 项目内限量 (0/1 背包)
organise-sra download - < ids.txt                   # 从标准输入读清单
```

- **默认不限量**：`download` 在所有模式下都不限量，只有显式给 `--top N`（仅目录 / `--taxon` 模式）或 `--max-project-gb` / `--max-run-gb` 才限量；`--long-read`、`--type` 也一样（旧版默认每项目 20 GiB 已取消）。总量超过 `--confirm-gb`（默认 200 GiB）仍要确认。
- **只预览**：`--dry-run` 不下载，并写一份纯清单 `lists/run_list_plan.txt`；`--export-runs` 可指定路径或 `-`。
- **续传与失败**：重跑同一命令即续传；未完成的 run 写入 `failed_runs.txt`，可直接当清单重跑。
- **容量口径**：`--max-gb` = 单个样本的 Gb（碱基数 /1e9）；`--max-project-gb`、`--confirm-gb` = 压缩体积 GiB。表里有 `size_MB` 时按它确认，没有则提示“按碱基估算”。
- **写盘范围**：给清单 / 项目号 / 管道时写在当前目录（`lists/` `state/` `fastq/` `download_status.tsv` `failed_runs.txt`），不建 `*_sra` 半截项目；`-o` 指定别处。
- 限速 `--max-rate`、部分下载 `--head-gb`、合并 `--merge`、后端 `--backend` 见 `--full-help`。

## 5. 项目目录与退出码

```text
Annelida_sra/
├── table.tsv, runinfo.tsv, taxonomy.tsv, dist.tsv, brief.tsv   # 数据表 (table.tsv 是 ②③ 的契约输入)
├── reports/      # Excel 总表、brief / dist / result 报告
├── lists/        # run_list_<tag>.txt (纯清单)、selected_<tag>.tsv、run_list_plan.txt
├── state/        # runs_new.txt、update_history.tsv、download_plan.json、download_history.tsv
└── fastq/        # 下载结果; fastq/.done/<run>.json 是断点标记, fastq/logs/ 是每个 run 的日志
```

| 退出码 | 含义 |
|---|---|
| 0 | 成功（`doctor`：至少有一种可用下载手段） |
| 1 | 有 run 失败 / 取回条数与 esearch Count 不符 / 找不到输入 |
| 2 | 参数用法错误（不建任何文件） |
| 3 | 需要确认但不在终端：加 `--yes`；总量超 `--confirm-gb` 时须在终端确认或调高阈值 |
| 4 | 连续失败熔断（`--max-consecutive-failures`） |
| 130 | Ctrl-C 中断，重跑同一命令续传 |

## 6. 一条完整流程

```bash
organise-sra config set ncbi.email you@example.com          # 一次性
organise-sra inventory Polynoidae --worms                    # ① 盘点并用 WoRMS 校正
organise-sra dist Polynoidae_sra                             # ② 看各属各类型有多少数据
organise-sra select Polynoidae_sra --type hifi --top 3 --export-runs hifi.txt
organise-sra download hifi.txt --dry-run                     # ③ 先看计划与体积
organise-sra download hifi.txt --yes                         # 正式下载; 失败的在 failed_runs.txt
organise-sra download failed_runs.txt --yes                  # 只重跑失败的
```

下载只用到清单，不依赖 ① ②：手里已有 SRR 列表时，从第 ③ 步直接开始即可。

## 文档

[docs/reference.md](docs/reference.md)（命令与输出清单）· [docs/design.md](docs/design.md)（设计与数据契约）· [类型字典](docs/typedict.md) · [kingfisher](docs/kingfisher.md) · [性能对比](docs/benchmark.md)

## License

MIT
