# organise-sra

盘点某个类群在 NCBI SRA 的原始测序资源（谁测了什么、多少数据），出 Excel 总表和 run 清单，并可批量下载。纯 Python 标准库，无第三方依赖。

## 1. 四阶段流程

```text
Catalog (inventory/fetch/taxa/worms) -> Curate (select/report) -> Export (--export-runs) -> Acquire (download)
```

每个阶段只读上一阶段写出的文件，可单独使用、单独重跑；手里已有 SRR 列表时，从 Acquire 直接开始。

| 阶段 | 命令 | 做什么 |
|---|---|---|
| Catalog 获取与建表 | `inventory` `fetch` `taxa` `worms` | 取 NCBI RunInfo 与样本属性，补门–种阶元，判别数据类型，出 `table.tsv` 和 Excel；`--worms` 换成 WoRMS 有效名 |
| Curate 筛选与报告 | `select` `report` | 只读 `table.tsv`：按 `--type`、`--top`、`--project-policy` 挑样本；`report brief\|dist\|result\|genome` 出报告 |
| Export 导出 | `select --export-runs` | 导出纯 SRA 清单，交给本工具或 kingfisher / iseq / prefetch |
| Acquire 下载 | `download` | 输入可以是清单、管道、项目目录、BioProject 或 `--taxon`；断点续传，失败写清单 |
| 配置与维护 | `config` `doctor` `clean` | 用户级配置、环境体检、清理可再生的中间文件 |

共 11 个命令：inventory、select、report、stats、download、fetch、taxa、worms、config、doctor、clean。`organise-sra -h` 列出全部，`<命令> -h` 看参数，`download --full-help` 看全部下载参数。

**stats：类群数据类型分布（不建项目目录）**

```bash
organise-sra stats Polynoidae                       # 类群名: 现取 RunInfo, 粗口径
organise-sra stats Polynoidae_sra --rank family     # 项目目录 / table.tsv: 精口径, 按科分列
organise-sra stats Polynoidae --keep --out s.tsv    # --keep 保存 RunInfo (默认不落盘)
organise-sra stats Polynoidae --field instrument:NovaSeq   # instrument 同时查 Platform 和 Model (不区分大小写正则)
```

粗口径只用 RunInfo 列判别，RNA-Seq 不拆 bulk 等类型，记为 `RNA-Seq_unsplit`（单细胞为 `scRNA`）；`--type` 含 sc-rna、bulk-rna、spatial-rna、methylation、rad-seq 时 stderr 警告，需先跑 `inventory`。`--rank` 非 none 时多一列 `n_taxids`。`download_GB = size_MB * 1048576 / 1e9`，页脚注明公式与 size_MB=0 的 run 数。含路径分隔符或 .tsv/.csv/.txt/.xlsx 后缀却不存在的位置参数报「找不到文件」，不当类群名。

0.7.4 口径补充：
- `n_samples` 按 `sample_key_derived` → `BioSample.strip()` → `Run` 的顺序去重。
- `--field instrument:…` 同时检索 `Platform` 和 `Model`，任一列命中即保留；缺其中一列时按剩余列过滤，页脚显示 `Platform|Model~/…/i`。
- coarse 按 `LibraryStrategy` 归并：`RAD-seq` = RAD-Seq + GBS，`methylation` = Bisulfite-Seq + MeDIP-Seq + MBD-Seq + MRE-Seq，`other_RNA` = EST + FL-cDNA + miRNA-Seq + ssRNA-seq；`--mode raw` 不归并。定义表（`.definitions.tsv`）同步。

## 2. 安装与配置

```bash
pip install git+https://github.com/deyuanyang92-dev/organise_sra.git       # Python >= 3.8
pip install -U git+https://github.com/deyuanyang92-dev/organise_sra.git    # 更新 (开发副本: git pull && pip install -e .)
```

外部工具只在下载时用到，盘点不需要；全不装也能下（回退 urllib）。

| 工具 | 类别 | 用途 |
|---|---|---|
| aria2c（或 axel） | 可选加速 | 多连接下载，优先 aria2c |
| curl / wget | 兜底 | 下载 |
| pigz / gzip | 核心 | gzip 完整性检查与合并 |
| prefetch + fasterq-dump（sra-tools） | 回退 | ENA 没有该 run 的 fastq 时取 .sra 并转换 |
| kingfisher、iseq、ascp | 可选 | 备选后端 / Aspera 传输，见 [docs/kingfisher.md](docs/kingfisher.md)；原生 ascp 只预留接口，`doctor` 显示“未启用” |

一次性永久配置（`~/.config/organise_sra/config.json`，命令行参数优先；0.7.3 起为 v2 分段格式，旧版配置自动在内存中迁移，`config migrate` 写回并备份 `config.json.bak`）：

通用（所有后端共用，建议先做）：

```bash
organise-sra config set ncbi.email you@example.com   # NCBI 邮箱 (建议必填)
organise-sra config set ncbi.api_key YOUR_KEY        # 可选, 有 key 快约 3 倍; 文件权限 0600, 显示时脱敏
```

下载后端三选一，三组平权，整段复制即可（`--backend` 也可在命令行一次性指定，命令行优先）：

```bash
# ① native: 纯内置, 零外部下载器 (有 aria2c / curl / wget 会自动用, 没有则用 Python urllib)
organise-sra config set backend native
organise-sra config set source auto                  # 数据源顺序: auto / ena-fastq / aws-http / ena-sra / sra-tools
organise-sra config set downloader aria2             # HTTPS 下载工具: aria2 / axel / curl / wget / urllib
organise-sra config set connections 8                # 单个文件的连接数
organise-sra config set min_speed 200K               # 慢速熔断: 低于 200 KB/s 持续 60 s (min_speed_time) 就换下一个源; 单次用 download --min-speed 1M
organise-sra config set jobs 4                       # 同时下载的 run 数
```

```bash
# ② kingfisher: 指定 conda 环境并设为默认后端 (不指定则自动查找 kingfisher 所在环境)
organise-sra config set conda_env srabench           # 环境名或目录
organise-sra config set backend kingfisher
organise-sra config set methods aws-http,prefetch,ena-ftp   # 可选: 方法顺序
```

```bash
# ③ iseq: 指定 iseq 可执行文件 (conda 环境里的 bin/iseq 或任意路径) 并设为默认后端
organise-sra config set tools.iseq /root/miniconda3/envs/iseq/bin/iseq
organise-sra config set backend iseq
```

```bash
organise-sra config init --detect-tools              # 或: 生成配置, 写入自动找到的下载工具路径
organise-sra config show                             # 每项标 default / config 来源
organise-sra config migrate                          # 旧版 (0.7) 配置写回为 v2, 并备份 config.json.bak
organise-sra doctor                                  # 体检: 三个后端的路径 / 版本 / 配置来源; 有任一下载手段即退出码 0
organise-sra doctor --benchmark [--apply]            # 实测 ena-fastq / aws-http / ena-sra 的真实速率 (走环境代理, 不写盘) + aria2c 单/多连接; --apply 才写 config.json
```

## 3. Catalog：获取与建表

```bash
organise-sra inventory Annelida            # 首次全量, 输出 ./Annelida_sra/
organise-sra inventory Annelida --worms    # 同上, 并用 WoRMS 校正 (异名归并、补目 / 科)
organise-sra inventory Annelida            # 再跑: 增量, 只取新增 / 修改 / 删除的记录
organise-sra inventory Annelida --full     # 强制全量 (距上次全量超过 30 天也自动全量)
organise-sra inventory Annelida --only table,select   # 只重跑指定步骤 (--from STEP 从某步起)
organise-sra fetch --taxon Annelida --out annelida.runinfo.tsv   # 只取 RunInfo, 不建项目目录
organise-sra taxa -r SRR123 -p PRJEB64071 --out t.tsv             # Run / 项目 / TaxID -> 完整阶元
organise-sra taxa --table mylist.xlsx --column Run                # 给表格某列补阶元并写回
organise-sra worms Annelida_sra            # 单独跑 WoRMS 核对 -> worms.tsv
```

关键文件（`Annelida_sra/` 下）：`table.tsv`（后续阶段的唯一输入）、`reports/*_SRA_<date>.xlsx`、`lists/run_list_default.txt`、`state/runs_new.txt`。NCBI 原列名和原值不改，推断列带 `_derived` 后缀并写明命中的规则。

## 4. Curate：筛选与报告

```bash
organise-sra report brief Annelida_sra     # 科 属 种 数据类型 Run
organise-sra report dist Annelida_sra      # 科×属×种×数据类型 分布
organise-sra report result Annelida_sra --worms --report-dir result   # 一张交付表
organise-sra select Annelida_sra --type hifi --top 3                  # 每物种 × 类型取最大的 3 个样本
organise-sra select Annelida_sra --type RNA --top 1 --project-policy fill
organise-sra select Annelida_sra --type shallow-wgs --sample-runs best --require-biosample
```

`--type` 不分大小写，`-` 与 `_` 等价（`hifi` `ont` `shallow-wgs` `bulk-rna` …），别名 `RNA` `WGS` `long-read` 展开为多个类型；`organise-sra download --list-types` 列全部。结果在 `lists/selected_<tag>.tsv` 和 `lists/run_list_<tag>.txt`。`select` 默认 `--top 3`，不限量用 `--all`。

## 5. Export：导出纯清单与 Unix 管道

`--export-runs -` 约定：**只有 run 号进 stdout，所有日志和摘要进 stderr**，因此可直接接管道。

```bash
organise-sra select Annelida_sra --type hifi --top 3 --export-runs hifi.txt       # 写文件
organise-sra select Annelida_sra --type hifi --top 3 --export-runs - > hifi.txt   # stdout 只有 run 号
organise-sra select Annelida_sra --type hifi --top 3 --export-runs - | xargs kingfisher get -m ena-ascp ena-ftp -r
organise-sra select Annelida_sra --type hifi --top 3 --export-runs - | organise-sra download -
prefetch --option-file hifi.txt            # 或 iseq -i hifi.txt
```

## 6. Acquire：下载

```bash
organise-sra download 1.txt --type hifi             # 清单; 输出到当前目录, 默认不限量
organise-sra download -r SRR123 SRR456              # 直接给号
organise-sra download PRJNA621514                   # BioProject: 展开成全部 run
organise-sra download Annelida_sra --type hifi --top 3
organise-sra download --taxon Polynoidae --type hifi --top 3 --dry-run   # 无目录先盘点, 只预览
organise-sra download PRJEB64071 --type hifi --max-project-gb 50         # 项目内限量 (0/1 背包)
organise-sra download - < ids.txt                   # 标准输入
```

- **后端**：`--backend` 长期公开；`--native` / `--kingfisher` / `--iseq` 是互斥的快捷写法。默认零配置：aria2c > curl > urllib，缺 ENA 文件时回退 prefetch + fasterq-dump。
- **默认不限量**：只有显式 `--top N`（目录 / `--taxon` 模式）、`--max-project-gb`、`--max-run-gb` 才限量；总量超过 `--confirm-gb`（默认 200 GiB）仍要确认。
- **续传与失败**：重跑同一命令即续传；未完成的 run 写入 `failed_runs.txt`，可直接当清单重跑。`-q` 下失败行和连续失败预警仍输出到 stderr。
- **写盘范围**：给清单 / 项目号 / 管道时写在当前目录（`lists/` `state/` `fastq/` `download_status.tsv` `failed_runs.txt`）；`-o` 指定别处。

## 7. 项目目录与退出码

```text
Annelida_sra/
├── table.tsv, runinfo.tsv, taxonomy.tsv, dist.tsv, brief.tsv
├── reports/      # Excel 总表与各报告
├── lists/        # run_list_<tag>.txt、selected_<tag>.tsv、run_list_plan.txt
├── state/        # runs_new.txt、update_history.tsv、download_plan.json、download_history.tsv
└── fastq/        # 下载结果; .done/<run>.json 是断点标记, logs/ 是每个 run 的日志
```

| 退出码 | 含义 |
|---|---|
| 0 | 成功（`doctor`：至少有一种可用下载手段） |
| 1 | 有 run 失败 / 取回条数与 esearch Count 不符 / 找不到输入 |
| 2 | 参数用法错误（不建任何文件）；已删除的旧命令名也是 2，并打印迁移提示 |
| 3 | 需要确认但不在终端：加 `--yes` |
| 4 | 连续失败熔断（`--max-consecutive-failures`） |
| 130 | Ctrl-C 中断，重跑同一命令续传 |

## 8. 从 0.7.2 升级到 0.7.3

19 个命令合并为 10 个，旧名不再保留，输入旧名会退出码 2 并打印等价的新写法：

| 0.7.2 | 0.7.3 |
|---|---|
| `runinfo` `annotate` `taxonomy` `table` | `inventory --only STEP` |
| `brief` `dist` `result` `genome` | `report brief\|dist\|result\|genome` |
| `lineage` | `taxa --table` |
| `tools` | `doctor` |

## 文档

[docs/reference.md](docs/reference.md)（命令与输出清单）· [docs/design.md](docs/design.md)（设计与数据契约）· [类型字典](docs/typedict.md) · [kingfisher](docs/kingfisher.md) · [性能对比](docs/benchmark.md)

## License

MIT
