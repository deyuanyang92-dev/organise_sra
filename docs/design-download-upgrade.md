# `organise-sra download` 提速与可观测性改造方案

状态：设计稿，Phase 1 已定稿待实施（2026-12-05；第 8 节三项与新增三项痛点均已由用户拍板）。本轮只写文档：不改业务代码、不新增第三方依赖、不 commit/push、不触碰未跟踪文件，`docs/design.md` 不改。
证据标注：【已确证】读过源码；【未定】需实测；【推测】尚无证据。

## 0. 结论摘要

1. 仓库已有 `Reporter`（fetch/reporter.py:43）、`StepProgress`（progress.py）、`tools` 子命令（fetch/kingfisher.py）、`config` 子命令、`-q`、ENA/SDL 两类数据源。本方案是**扩展**这些件，不是另起炉灶。
2. 真正缺的：统一环境体检缓存 `env_probe.json`、`doctor` 与 `--check-env`、每次 `download` 的生效配置回显、逐 run 实时面板与 ETA、元数据阶段耗时、原生 ascp 后端、sracat-rs 解包。
3. 本机当前实测（2026-12-05 `command -v`）：curl、wget、pigz 在；ascp、aria2c、axel、prefetch、fasterq-dump、sracat-rs、kingfisher、iseq 均不在 PATH。因此能力摘要在本机会显示大量缺失项，这正是体检要解决的静默问题。
4. 分两期：Phase 1 做体检、配置回显、实时进度，以及计划快照、失败透传与熔断、两级 Ctrl+C（共 9 步）；Phase 2 做对标 kingfisher/iSeq 后的协议、参数、解包、容错改动（动下载核心，需实测）。

## 1. 现状 vs 需求缺口

| 项 | 现状（证据） | 缺口 |
|---|---|---|
| 工具发现 | `backends.discover`（backends.py:121）、`TOOLS`（backends.py:50）：aria2c axel curl wget prefetch fasterq-dump pigz gzip iseq | 无统一缓存；无 sracat-rs、ascp、kingfisher 条目；无版本、无 ready 判定 |
| ascp 探测 | `probe_ascp`（kingfisher.py:118）真实下载 4 MB，2 次，缓存 `ascp_probe.json`，`PROBE_HOURS=6`（kingfisher.py:111） | 只在 `tools` 子命令里；与其他工具探测分离 |
| 数据源链 | ena-fastq → aws-http → ena-sra → sra-tools（download.py 参数组约 376–485 行） | 无原生 ena-ascp 源；回显不解释为何跳过某源 |
| 实时进度 | `Reporter` 有单行 live status；`StepProgress` 有 `[cur/total]` | 无逐 run 面板、无 ETA、元数据阶段无耗时 |
| 配置回显 | `config` 子命令可显示；`run()`（download.py:768）起手无摘要 | 每次 download 无生效配置回显 |
| 静音 | `-q` / `paths.set_quiet` 已有 | 新输出必须遵守 |
| 解包 | `finish_sra`（backends.py:459）：fasterq-dump + pigz | 无 sracat-rs 路径 |
| 重试 | `FILE_TRIES=4`（backends.py:48）；`fallbacks` 换后端 | md5 失败后是否换**数据源**需核实（见 Phase 2） |
| 重启成本 | 每次重跑都重新展开 BioProject、查 ENA、刷项目列表、再答 `[y/N]`（download.py:594、842–857） | 无计划快照、无 URL 缓存、无 `confirmed` 记忆（见 3.3b） |
| 失败原因 | 失败行只有 `[n/N] run failed`（run_pool 无 Reporter 分支，download.py:696 附近）；`note` 有 `summarize_error` 但终端不显示 | 无退出码/分类/日志路径；无连续失败熔断（见 3.3c） |
| Ctrl+C | `run_pool` 捕获 `KeyboardInterrupt` 后 `shutdown(wait=False)`（download.py:696–701） | 退出阶段 `_python_exit` 仍 join worker，二次 Ctrl+C 打 traceback；子进程无进程组管理；无续传命令（见 3.3d） |

## 2. 源码对标：kingfisher / iSeq / 本仓库

参考仓库浅克隆在 `/tmp/sra_ref/`（不在本仓库内）。行号以克隆时版本为准。

| 维度 | kingfisher（wwood） | iSeq（BioOmics） | 本仓库 |
|---|---|---|---|
| 来源/语言 | Python 包，`kingfisher/__init__.py` 主流程 | 单个 bash 脚本 `bin/iseq` | Python 零依赖 |
| 方法集 | ena-ascp、ena-ftp、aws-http、prefetch、ngdc-ascp 等（__init__.py:403-426） | 内置 ascp、axel、wget、sra-tools | ena-fastq、aws-http、ena-sra、sra-tools；kingfisher 作为外部后端 |
| 默认顺序 | aws-http, prefetch, ena-ftp, ena-ascp（本仓库 AUTO_ORDER 与之一致，kingfisher.py:32） | 先 ENA 元数据，再按 `-a` 选 ascp 或 axel | 配置链 + 后端顺序 aria2, axel, curl, wget, kingfisher, iseq, sra-tools, urllib |
| ascp 私钥 | `ascp_ssh_key` 参数，默认 `DEFAULT_ASPERA_SSH_KEY`（__init__.py:97） | 找 `ascp` 旁 `../etc/aspera/aspera_bypass_rsa.pem` 或 `aspera_tokenauth_id_rsa`，找不到则报错（iseq:250-257、367-374） | `ascp_key`、`ASCP_KEYS`（kingfisher.py） |
| ascp 命令 | `ascp_args` 可调（__init__.py:98）；`ena.py:99 download_with_aspera`，中断后清理残缺文件（ena.py:93） | `ascp -P 33001 -i KEY -QT -l ${speed}M -k1 -d LINK .`（iseq:398-400）；`-k1` 续传 | 无原生 ascp 下载，只靠 kingfisher 间接 |
| HTTP 多连接 | aws-http 用 `aria2c -x N`（__init__.py:242）；ena-ftp 用 curl（ena.py:151） | `axel -n 并行 -a -c -s 限速`（iseq:353-355） | aria2c 固定参数（downloaders.py）、axel、curl、wget |
| md5 | 可选 `check_md5sums`（__init__.py:103）；AWS 猜路径时不校验（:111） | 对 ENA 元数据 md5 校验，失败删文件重试，次数用尽写 fail.log（iseq:580-618） | 有 md5/gzip 检查与失败清单 |
| .sra 解包 | sracat-rs，`--accept-singles`，经 FIFO 接 pigz（__init__.py:569-578、685） | sra-tools fastq-dump/fasterq-dump + pigz | fasterq-dump + pigz |
| 元数据 | ENA filereport 取 fastq_ftp/aspera | wget ENA filereport 全字段（iseq:442） | ENA 批量（`ENA_CHUNK=50`）+ SDL |
| 进度输出 | 日志到 stderr | 彩色 echo | Reporter |

对标结论：
- 【已确证】ascp 私钥路径约定、`-P 33001 -QT -k1 -l` 参数、sracat-rs + pigz 管线、md5 失败重试循环，三者均有源码依据，可直接借鉴。
- 【已确证】iSeq 的重试是**同源重试**（删文件重下），不换源；kingfisher 按方法顺序切换。换源策略应参照 kingfisher。
- 【未定】aria2c/axel 最优连接数、ascp 限速值：需用本机网络实测，不照搬默认。
- 【推测】sracat-rs 比 fasterq-dump 快多少：README 声称更快，本机无工具，未实测。

## 3. Phase 1 设计：体检、配置回显、实时进度

### 3.1 环境体检与 `env_probe.json`

位置：缓存目录（`~/.cache/organise_sra/`，`ORGANISE_SRA_CACHE` 覆盖，沿用现有逻辑）。

```json
{
  "schema": 1,
  "time": 1764900000,
  "ttl_hours": 6,
  "fingerprint": {"path_hash": "sha1(PATH)", "conda_prefix": "/home/u/miniconda3/envs/sra"},
  "tools": {
    "ascp":         {"path": "/opt/aspera/bin/ascp", "version": "4.4.1", "ready": true,  "key": "/opt/aspera/etc/aspera_tokenauth_id_rsa", "hint": ""},
    "aria2c":       {"path": null, "version": null, "ready": false, "hint": "mamba install -c bioconda -c conda-forge aria2"},
    "axel":         {"path": null, "version": null, "ready": false, "hint": "mamba install -c conda-forge axel"},
    "curl":         {"path": "/usr/bin/curl", "version": "8.5.0", "ready": true, "hint": ""},
    "wget":         {"path": "/usr/bin/wget", "version": "1.21.4", "ready": true, "hint": ""},
    "prefetch":     {"path": null, "ready": false, "hint": "mamba install -c bioconda sra-tools"},
    "fasterq-dump": {"path": null, "ready": false, "hint": "mamba install -c bioconda sra-tools"},
    "sracat-rs":    {"path": null, "ready": false, "hint": "mamba install -c bioconda sracat-rs"},
    "pigz":         {"path": "/usr/bin/pigz", "version": "2.8", "ready": true, "hint": ""},
    "kingfisher":   {"path": null, "ready": false, "hint": "mamba install -c bioconda kingfisher"}
  },
  "ascp_probe": {"ok": true, "time": 1764900000, "key": "/opt/aspera/etc/aspera_tokenauth_id_rsa", "mbps": 38.2}
}
```

规则：
- **触发**：仅 `download` 与 `doctor`。缓存不存在、`fingerprint` 变化、或超过 `ttl_hours` 时重测；其余子命令不碰。
- **ready 判定**：路径存在且可执行；`--version` 能在 5 秒内返回。ascp 另需私钥文件存在；真实下载探测（现有 `probe_ascp`，4 MB × 2 次）只在 ascp 存在且用户启用时做，结果写入 `ascp_probe` 段。
- **查找顺序**：先 `PATH`，再 `--conda-env` 指定或自动查到的 conda 环境（复用 `backends.find_tool`/`discover`），kingfisher、sracat-rs 同理。
- **与现有 ascp 缓存合并**：`ascp_probe.json` 的 `time`、`key`、结果迁入 `env_probe.json.ascp_probe`；读取时若发现旧 `ascp_probe.json` 且新文件无该段，则迁移一次后保留旧文件不删（避免回退版本时丢数据）。`PROBE_HOURS=6` 保持。
- **不阻塞**：每个工具探测并行、各自 5 秒超时；超时记 `ready=false` 与原因，不抛异常。
- **hint**：一行 conda/mamba（bioconda）命令；多个缺失工具时在摘要末尾合并成一行。

能力摘要样例（首次或指纹变化时打印，≤6 行）：

```text
环境体检 (缓存 ~/.cache/organise_sra/env_probe.json, 6h)
  可用: curl 8.5.0 | wget 1.21.4 | pigz 2.8
  缺失: ascp aria2c axel prefetch fasterq-dump sracat-rs kingfisher
  影响: 无多连接加速, 无 ascp, 无 .sra 解包 -> 仅 ena-fastq(curl) 可用
  安装: mamba install -c bioconda -c conda-forge aria2 axel sra-tools sracat-rs kingfisher
```

`organise-sra doctor`（及 `download --check-env`）：强制刷新缓存，打印每个工具一行（路径、版本、ready、hint）、全局默认配置（来自 `config`）、ascp 探测结果；退出码 0。

### 3.2 每次 download 的生效配置摘要

在 `download.run()`（download.py:768）解析完参数、动手拉数据前打印 3–6 行，列对齐；`-q` 不打印；非 TTY 输出同样的纯文本（无 ANSI）。

```text
目标   : 12 BioProject / 348 run  -> /mnt/p/data/Polynoidae_sra/fastq
筛选   : --type wgs  --max-gb 50  --max-run-gb 20  (命中 301, 跳过 47)
数据源 : ena-fastq > aws-http > ena-sra > sra-tools   (跳过: sra-tools 无 prefetch)
后端   : aria2c(x8) > curl                            (跳过: axel 未安装)
并发   : -j 4  线程 8  限速 无  重试 4  磁盘余量 >=50 GiB
网络   : 代理 未配置  NCBI API key 已配置
```

- 数据来源：命令行 > config.json > DEFAULTS（现有优先级），摘要显示**最终生效值**，不显示来源。
- 跳过原因来自 `env_probe.json`（工具缺失）或参数（用户排除）。
- API key 只显示 已配置/未配置，绝不输出值。

### 3.3 实时进度（标准库）

- **TTY**：ANSI 光标上移 + 整块重绘，刷新间隔 ≥0.5 秒；**非 TTY**：每 30 秒打印一行汇总，状态变化（开始、完成、失败、换源）即时打印。
- **元数据阶段**：在 `StepProgress` 行加耗时：

```text
[ 5/12] PRJNA123456  RunInfo 取回 2,140 行  已用 00:42
```

- **下载阶段（-j N）**：Reporter 常驻面板，每个活跃 run 一行 + 总行。速率由文件大小增量 / 时间窗（5 秒滑动）算；预计总大小来自 ENA/SDL 元数据；ETA = 剩余字节 / 当前速率。

```text
下载 done 37/301  活跃 4  合计 86.4 MB/s  已用 00:41:12  ETA 03:25:40
  SRR1234567  ena-fastq/aria2c  3.2/8.1 GiB  24.1 MB/s  ETA 03:30
  SRR1234568  aws-http/aria2c   0.9/2.4 GiB  18.0 MB/s  ETA 01:21
  SRR1234569  ena-fastq/curl    5.0/5.6 GiB  22.5 MB/s  ETA 00:27
  SRR1234570  ena-sra/prefetch  1.1/4.0 GiB  21.8 MB/s  ETA 02:13
```

- **异常即时输出**（在面板上方滚动打印，不被重绘覆盖）：

```text
[!] SRR1234568 md5 不符 -> 换源 aws-http -> ena-sra (第 2/4 次)
    stderr: aria2c: ... checksum error
    日志: fastq/logs/SRR1234568.log
```

  复用 `progress.summarize_error`（取 stderr 关键行）；完整日志仍写 `fastq/logs/<run>.log`。
- **ETA 不可得**（大小未知）时显示 `--`，不编造。

### 3.3a 面板开关与 `doctor` 回显（用户拍板）

- 默认：TTY 开实时面板；非 TTY（重定向、后台）自动退化为按时间间隔打印纯文本摘要行（见 3.3），无 ANSI。
- `--no-live`：关闭实时刷新（退化为纯文本摘要行）；`-q/--quiet`：静音。`TERM=dumb` 同非 TTY。
- `doctor` 默认只回显：`config.json` 路径、**非默认（已显式覆写）的键**、关键脱敏状态（如 `api_key: 已配置/未配置`，绝不输出值）。`doctor --all-config` 展开全部默认键。

```text
配置   : /root/.config/organise_sra/config.json  (覆写 3 项)
  jobs = 6   proxy = http://127.0.0.1:7890   ascp_limit = 300m
  api_key: 已配置
(其余 14 项为默认值; 用 doctor --all-config 查看)
```

### 3.3b 计划快照与秒级重启：`<outdir>/state/download_plan.json`

**痛点（2026-12-05 真实 150-run 批量下载）**：每次中断后重跑都要重新展开 BioProject、查 ENA、刷项目列表、再答一次 `[y/N]`，重启成本是分钟级。

**文件位置与写入时机**

- 路径 `<outdir>/state/download_plan.json`（`state/` 已存在，放 `download_history.tsv`）。可读清单 `lists/run_list_typed.txt` 照旧输出，快照不替代它。
- 在「BioProject 展开 → 类型/限量筛选 → ENA/AWS URL 批量查询」全部完成后、确认弹窗**之前**写入，这样用户在弹窗处 Ctrl+C 也不丢计划。用户答 `y` 后原地更新 `confirmed` 字段。
- 写入一律「临时文件 + `os.replace`」原子替换，强退（见 3.3d）不会留下半截 JSON。
- `--dry-run`/`--check-only` 也写快照（只影响 `state/`），但永不写 `confirmed: true`。
- 同一 `-o` 目录同时跑两个 download 不受支持（与现状一致）；快照以最后写入者为准。

**数据结构**

```json
{
  "schema": 1,
  "created": "2026-12-05T10:20:11+08:00",
  "urls_probed_at": "2026-12-05T10:21:40+08:00",
  "fingerprint": "sha256:9c1f…",
  "fingerprint_inputs": {
    "inputs": [{"kind": "project", "value": "PRJNA123456"},
               {"kind": "file", "value": "my_runs.txt", "sha256": "ab12…"}],
    "type": "wgs", "platform": "ILLUMINA", "max_gb": 500.0, "max_run_gb": 30.0,
    "include_unknown": false, "partial": null, "type_dict_sha256": "77de…"
  },
  "confirmed": true,
  "confirmed_total_gb": 842.3,
  "confirmed_at": "2026-12-05T10:22:03+08:00",
  "total_gb": 842.3,
  "projects": {"PRJNA123456": 150},
  "runinfo_expanded": "runinfo_expanded.tsv",
  "runs": [
    {"run": "ERR12760788", "bioproject": "PRJNA123456", "size_bytes": 5400000000,
     "files": [{"name": "ERR12760788_1.fastq.gz", "bytes": 2700000000, "md5": "…",
                "ena_ftp": "ftp.sra.ebi.ac.uk/…", "ena_aspera": "fasp.sra.ebi.ac.uk:/…", "aws": "https://…"}],
     "urls_probed_at": "2026-12-05T10:21:40+08:00"}
  ]
}
```

- `runs` 是筛选后的**有序**列表，顺序即下载顺序。
- `files[]` 就是现在 `a.ena_cache[run]` 与 `sizes[run]`（download.py 约 850 行以后）的持久化形式；复用时直接回填这两个对象。
- `runinfo_expanded` 只记文件名：`merge.collect_meta` 要用 `runinfo_expanded.tsv` 的 BioSample 等列。该文件缺失时视为快照不完整，重建。

**指纹（fingerprint）**

- 纳入：输入项（项目号、run 号原样；输入文件用内容 sha256，而不是路径）、`--type`、`--platform`、`--max-gb`、`--max-run-gb`、`--include-unknown`、部分下载规格（`--head-gb`/`--max-spots` 等，它们改变大小）、type 词典内容哈希。顺序敏感（顺序即下载顺序）。
- 不纳入（不改变计划内容）：`--confirm-gb`（已拍板）、`-j`、`--yes`、`-q`、`--no-live`、`--refresh-plan`、后端/数据源/代理等执行参数、`-o` 本身、`--exclude`（复用后再扣除，开销可忽略）。
- 指纹明文参数存在 `fingerprint_inputs`，指纹不符时据此打印是哪一项变了。

**复用判定（`plan.decide`）**

| 情形 | 行为 | 提示行 |
|---|---|---|
| 无快照 | 全流程联网，写快照 | 无 |
| JSON 损坏、`schema` 不识别、`runinfo_expanded.tsv` 缺失 | 改名 `download_plan.json.bak`，全流程重建 | `下载计划不可用 (原因), 已重建` |
| 指纹不一致 | 全流程重建；`confirmed` 作废 | `下载计划与当前参数不符 (max_gb: 500 -> 800), 重新生成` |
| `--refresh-plan` | 全流程重建；`confirmed` 清除 | `--refresh-plan: 重新联网生成下载计划` |
| 指纹一致，`urls_probed_at` ≤ 24 h | **完整复用**：跳过 RunInfo 展开、项目列表打印、ENA 批量查询 | `复用已有下载计划 (150 runs, 已完成 0, 剩余 150)，如需重查请加 --refresh-plan` |
| 指纹一致，`urls_probed_at` > 24 h | 保留 `runs` 与 `confirmed`，**只重新批量查 URL**并刷新 `urls_probed_at` | `下载计划 URL 已过 24h, 仅重新查询 URL (150 runs)` |

- 「已完成」= `<fastq>/.done/<run>.json` 的数量，沿用现有 `--force` 语义（download.py:912）；「剩余」= 计划内 run 减已完成、再减 `--exclude`。
- 24 小时 TTL 做成常量 `PLAN_URL_TTL_H = 24`，不新增参数；用户要立即重查就用 `--refresh-plan`。
- TTL 过期重查 URL 时，若某 run 的大小或 MD5 变了（ENA 重新处理过），以新值为准并在 `note` 里记一笔；若 `total_gb` 因此大于 `confirmed_total_gb`，走下面的「重新确认」。

**`confirmed` 语义**

- 只在「用户在终端对 `[y/N]` 答 `y`」后写入：`confirmed: true`、`confirmed_total_gb = 当时的计划总量 GiB`、`confirmed_at`。`--yes` 放行的小计划、非 TTY 抛出 `NotConfirmed` 的情形都**不写**。
- 复用时：`confirmed` 为真且 `total_gb ≤ confirmed_total_gb`（以 1 MiB 容差比较）→ **跳过 `[y/N]`**，也不再打印项目列表与「待下载 run 共 N GiB」行（这两处在 download.py 约 842–857 行）。
- `total_gb > confirmed_total_gb`（例如 TTL 重查后变大）→ 重新走一次 `[y/N]`，答 `y` 后更新 `confirmed_total_gb`。
- 用户降低 `--confirm-gb` 不使 `confirmed` 失效：他已经批准过这个总量。
- 指纹变化或 `--refresh-plan` → `confirmed` 随快照一起作废。

**接入点**：在 `run()` 里 `confirm_long_read`（download.py:594）与项目展开之前，先 `plan.decide(a, outdir)`；返回「完整复用 / 仅刷新 URL / 重建」三种之一，下游代码拿到的 `runs`、`proj_rows`、`a.ena_cache`、`sizes` 形状不变，因此不改下载与合并逻辑。

### 3.3c 失败死因透传与连续失败熔断

**痛点**：40 个 run 连续失败，终端只有 `[40/150] ERR12760788 failed`（download.py:696 附近的无 Reporter 分支，以及 Reporter 的完成行），看不出原因。

**失败分类（`progress.classify_failure(returncode, text)`，纯函数，标准库 `re`）**

| 分类 | 判据（优先级自上而下） |
|---|---|
| `disk-full` | `No space left`、`ENOSPC`、`Disk quota` |
| `tool-missing` | 退出码 127、`not found`、`No such file`（命令名） |
| `md5` | `md5`/`checksum` 且 `mismatch`/`error`/`不符` |
| `http-4xx` / `http-5xx` | `HTTP/d s*(4dd|5dd)`、`error 404`、`503` 等 |
| `network` | `timed out`、`Timeout`、`Connection (reset|refused)`、`Could not resolve`、`curl: (6|7|28|56)` |
| `no-source` | 所有数据源均无 URL / ENA 查无此 run |
| `interrupted` | 用户 Ctrl+C |
| `unknown` | 其余；仍附 stderr 尾行 |

- stderr 尾行复用现有 `progress.summarize_error`（progress.py:90）。分类表是**新增**，规则数量与措辞实施时按真实日志（`fastq/logs/*.log`）校准，上表为初稿【推测，需对 150-run 失败日志核对】。
- 分类结果写进 `note` 前缀（`[network] exit=1 aria2c: …`）；**不新增 `download_status.tsv` 列**，以守住现有「不改 status/history/.done 格式」的约定（progress.py:1 的约束）。

**终端输出**（Reporter 在面板上方滚动打印，非 TTY 同样一行一条）：

```text
[41/150] ERR12760788 failed  exit=1 [network] aria2c: errorCode=2 Timeout.  日志: fastq/logs/ERR12760788.log
```

- `-q` 下失败行和熔断汇总**仍输出**到 stderr（静音只针对进度与摘要；失败是用户必须知道的信息）。`Reporter` 现行对 `-q` 的处理在实施时核对，【未确证】。

**连续失败熔断**

- 参数 `--max-consecutive-failures N`，默认 10，0 关闭，负数报 `UsageError`（与 `--confirm-gb` 的校验风格一致，download.py:549）。
- 计数在 `run_pool` 的**完成顺序**上做：`failed`、`incomplete` 计 +1；`done`、`skipped` 清零；`missing`（run 本身没有数据，如已撤回）既不计数也不清零，因为它是单 run 问题，不代表共性故障。
- 触发时：停止派发（取消尚未开始的 future）；已在运行的至多 `jobs-1` 个 run **跑完**，其结果照常记录，但不再触发二次熔断；未开始的 run 记为 `not_started`，进 `runs_failed.txt`，便于直接重跑。
- 汇总（stderr，3–6 行）：

```text
[!] 连续 10 个 run 失败, 已停止派发 (未开始 110 个). 失败原因分布: network 8, http-503 2
    最近一次: ERR12760797 exit=1 [network] aria2c: errorCode=2 Timeout.
    请检查: 网络/代理 (--proxy), 工具 (organise-sra doctor), 日志 fastq/logs/
    续传: <同 3.3d 的可复制命令>
```

- 退出码：用一个现行未占用的非零值（实施时对照 `cli` 现有 1/3 等约定选定，暂记 4）。
- 边界：`N=1` 合法（首个失败即停）；`N` 大于待下载数等于不熔断；`-j 1` 时「至多 jobs-1 个在途」为 0；熔断与 Ctrl+C 同时发生时以 Ctrl+C 为准。

### 3.3d 优雅处理 Ctrl+C（SIGINT）

**根因（读码所得）**：`run_pool`（download.py:672）用 `ThreadPoolExecutor`，捕获 `KeyboardInterrupt` 后 `ex.shutdown(wait=False)`（download.py:696–699）。但标准库在解释器退出时由 `concurrent.futures.thread._python_exit` 对所有 worker 线程 `join`；worker 还在等子进程时，退出阶段被阻塞，用户再按 Ctrl+C 就在 `_python_exit` 里抛出 `KeyboardInterrupt`，打印 traceback。`run_pool` 这一半【已确证，读过源码】；`_python_exit` 的 join 行为是 CPython 标准库已知行为，【实施 1.9 第一步用最小复现脚本在目标 Python 版本上确认】。

**设计**

1. **自管线程池**：`run_pool` 保留签名 `(todo, work, jobs, rep=None)`，内部改为 `jobs` 个 **daemon 线程** 从队列取任务。daemon 线程不被 `_python_exit` 管理，主线程返回后解释器可立即退出；既有测试不改调用方式。
2. **子进程收口（`fetch/procs.py`）**：所有下载相关子进程经 `procs.spawn()` 启动，使用 `start_new_session=True`（自成进程组）并登记 `pid/pgid`。这样终端的 SIGINT 不再直接打到子进程，由我们统一决定怎么停。需把 `backends.py` 与 `partial.py:90`（`Popen([pigz …])`）等所有 `subprocess` 入口收口，实施时 `grep subprocess` 逐个核对。`spawn` 在登记后检查 `STOP`，已停止则立即杀掉新进程，堵住「扫描后才启动」的竞态。
3. **第一次 SIGINT（或 SIGTERM）**：自装 `signal` 处理器（只在主线程且仅在池运行期间安装，结束后还原）。处理器只做：置位 `STOP`；取消未开始任务；`killpg(SIGTERM)` 所有登记的进程组；向 stderr 打一行 `[!] 收到 Ctrl+C: 已停止派发, 正在终止 N 个活跃下载 (再按一次强退)`。主循环用 `wait(timeout=0.5)` 轮询，最多宽限 5 秒让 aria2c 落盘 `.aria2` 控制文件【aria2 收到 SIGTERM 会优雅停止并保存控制文件，官方文档说明；未实测】，超时后对仍存活的进程组 `SIGKILL`。worker 的重试/换源循环（`FILE_TRIES`、`fallbacks`）每轮先检查 `STOP`，已停止则不再重试，直接返回 `interrupted`。
4. **残留保留**：`.aria2`、`.sra`、`*.part` 等断点文件一律不删；`.done/<run>.json` 只在成功后写（原子写），所以中断不会产生「假完成」。
5. **有序收尾**：先 `Reporter` 收起面板并恢复终端（光标、ANSI 状态），再写 `download_status.tsv`、`runs_failed.txt`、history，最后打印汇总并以退出码 130 正常返回，不抛异常、不打印 traceback。
6. **第二次 SIGINT（`STOP` 已置位）= 强退**：处理器直接对所有登记进程组 `SIGKILL`（优先进程组，防止 `aria2c`、`fasterq-dump` 的孙进程变孤儿），向 stderr 打一行 `[!] 强退: 已 SIGKILL N 个进程组, 断点残留保留; 重跑同一命令即可续传`，然后 `os._exit(130)`。强退不写 status/history（已成功的 run 由 `.done` 标记保证，计划由快照保证）。
7. **非 POSIX**：`os.killpg` 不可用时退化为逐进程 `terminate()`/`kill()`；本项目目标环境是 Linux/WSL，不额外投入。
8. **非主线程**（测试里常见）不装信号处理器，仅靠 `STOP` 事件停止，避免 `signal.signal` 抛 `ValueError`。

**中断汇总与续传命令**

```text
[!] 已中断: 完成 37/150, 未完成 113 (其中 4 个中断中); 断点残留已保留
    续传 (复制即可; 已完成项自动跳过, 并复用下载计划):
      organise-sra download PRJNA123456 -o /mnt/p/data/prj -j 4 --type wgs --max-gb 500
    只重跑失败项:
      organise-sra download /mnt/p/data/prj/runs_failed.txt -o /mnt/p/data/prj -j 4
```

- 续传命令由 `shlex.join` 对原始 argv 重建（`a.argv_raw`），自动去掉 `--refresh-plan`（否则续传又全量重查）、`--yes` 保持原样；路径含空格时正确加引号。程序名按实际调用方式给出（`organise-sra` 或 `python3 -m organise_sra`）。
- 「只重跑失败项」沿用现有 `runs_failed.txt`（download.py:934，注释写明可直接作输入）；筛选类参数（`--type`、`--platform`、`--max-*`）不带，避免对已固化的 run 列表再套一遍筛选。`runs_failed.txt` 作输入时是否还会套筛选，实施时核对，【未确证】。
- 因有 3.3b 的快照，「续传」命令即时开始，不再联网展开或询问。
- 熔断退出（3.3c）打印同一组命令。

### 3.4 涉及模块（Phase 1）

| 模块 | 改动 |
|---|---|
| 新 `fetch/envprobe.py` | 探测、指纹、读写 `env_probe.json`、旧 ascp 缓存迁移、能力摘要文本、`doctor` 的完整输出 |
| `fetch/kingfisher.py` | `probe_ascp` 的缓存读写改走 `envprobe`；`tools` 子命令保留 |
| `fetch/backends.py` | `TOOLS` 加 sracat-rs、ascp、kingfisher；`discover` 结果可被 envprobe 复用 |
| `fetch/download.py` | `run()` 开头调用体检与配置摘要；新增 `--check-env`；`run_pool`（download.py:672）把 per-run 进度回传 Reporter |
| `fetch/reporter.py` | 多行面板、速率窗口、ETA、异常行插入、`--no-live` |
| 新 `fetch/plan.py` | `download_plan.json` 指纹、原子读写、`decide()`（复用/仅刷 URL/重建）、`confirmed` 判定（3.3b） |
| 新 `fetch/procs.py` | `spawn()` 子进程登记（独立进程组）、`STOP` 事件、SIGINT/SIGTERM 处理器、`kill_all`（3.3d） |
| `progress.py`（追加） | 新增 `classify_failure`，复用 `summarize_error`（3.3c） |
| `fetch/download.py`（追加） | `run()` 起手 `plan.decide`；`run_pool` 改 daemon 线程池 + 熔断计数 + `STOP`；新参数 `--refresh-plan`、`--max-consecutive-failures`、`--no-live`；保存 `argv_raw`；中断/熔断汇总与续传命令 |
| `fetch/backends.py`、`fetch/partial.py`（追加） | 子进程改走 `procs.spawn`；重试/换源循环检查 `STOP` |
| `progress.py` | `StepProgress` 加耗时；`fmt_time` 已有（秒 → mm:ss / h:mm:ss），复用 |
| `cli/parser.py` | 注册 `doctor`（EXTRA，不进 `all`） |
| `paths.py` | 沿用 `_QUIET`；不改 |
| README、docs/design.md | **实施阶段**再更新；本轮不改 |

## 4. Phase 2 设计：对标后的下载核心改动

只在 Phase 1 落地、验收通过后开始；每项先实测再合并。

| 步骤 | 内容 | 依据 |
|---|---|---|
| 2.1 原生 ena-ascp 源 | 从 ENA filereport 的 `fastq_aspera` 取地址，`ascp -P 33001 -QT -k1 -l <限速> -i <key>`；私钥按 iSeq 的相对路径约定 + 现有 `ASCP_KEYS` 查找；仅当 `env_probe.ascp_probe.ok` 时进入源链，位置在 ena-fastq 之前 | iseq:398-400、kingfisher ena.py:99 |
| 2.2 下载器调参 | aria2c/axel 连接数、分片、超时做成 config 项；默认值用本机实测（8/16/32 连接各测一个 1 GiB 文件）决定，不照搬 | 【未定】需实测 |
| 2.3 URL 探测复用 | ENA `fastq_ftp`/`fastq_aspera` 与 SDL 结果在一次元数据阶段拿全，下载阶段不重复查询 | sources.py |
| 2.4 sracat-rs 解包 | `env_probe` 判定 sracat-rs ready 时，`finish_sra` 走 `sracat-rs --accept-singles X.sra | pigz -p N`（双端用 FIFO），否则回退 fasterq-dump + pigz；输出必须与原路径逐 read 一致 | kingfisher __init__.py:569-578、685 |
| 2.5 容错换源 | md5 失败或断流：同源重试 1 次，再按源链下一个；每次换源在面板上方打印原因；全部失败写入现有失败清单，并记录每个源的失败原因 | kingfisher 方法顺序；iseq:606-618 的同源重试仅作参考 |

## 5. 测试与 mock 隔离方案

沿用 `tests/conftest.py`（`_isolated_cache` autouse，52–61 行）已把缓存目录指向临时目录。新增：

| 隔离对象 | 做法 |
|---|---|
| 缓存目录 | autouse fixture 已覆盖；`env_probe.json` 的路径从同一 `ORGANISE_SRA_CACHE` 取，不另加路径常量 |
| 工具发现 | `monkeypatch.setattr(shutil, "which", fake_which)`，`fake_which` 按测试给的字典返回路径；同时 patch `backends.find_tool` 用到的 conda 目录扫描为空 |
| 子进程 | `monkeypatch.setattr(subprocess, "run", fake_run)` 返回预设 `--version` 输出；超时用例抛 `subprocess.TimeoutExpired` |
| ascp 真实下载 | 沿用现有 `probe_ascp` 的注入点（tests/test_download.py:174-190 的写法），不连网 |
| 时间 | `monkeypatch.setattr(time, "time", ...)` 测 TTL 与速率窗口 |
| TTY/非 TTY | 注入假 `stream`（`isatty()` 可控）测 ANSI 与纯文本输出 |
| 网络 | 沿用 `fake_eutils`；碰到未匹配 URL 即断言失败 |

必加用例（新增三块，细化）：全部离线；子进程用真实短命令（`sleep`、`sh -c`）而非 mock，因为要验证进程组与信号的真实行为；时间、输入、网络用 `monkeypatch`。

| 块 | 用例 |
|---|---|
| 计划快照 | 指纹：`-j`/`--confirm-gb`/`-q`/`--refresh-plan` 不改指纹；`--type`/`--max-gb`/`--max-run-gb`/`--include-unknown`/输入文件内容/输入顺序改了指纹变 |
| | 往返：写 → 读 → 回填 `a.ena_cache`/`sizes` 与首次联网结果逐项相等 |
| | 复用：假传输（`fake_eutils` 与 ENA）一旦被调用即断言失败，验证 0 次联网；输出含提示行；`.done` 已有 N 个时「已完成 N, 剩余」正确 |
| | TTL：`monkeypatch time` 推进 25 h → 仅 URL 查询被调用 1 次，`runs`/`confirmed` 保留，提示行出现，不弹确认 |
| | `confirmed`：答 `y` 后写入；重跑时 `input` 被 patch 为抛错也不弹；`total_gb` 变大 → 再弹一次并更新；`--refresh-plan`/指纹变化 → 清除；非 TTY `NotConfirmed` 与 `--yes` 小计划不写 `confirmed`；调低 `--confirm-gb` 不使其失效 |
| | 坏文件：截断 JSON、未知 `schema`、`runinfo_expanded.tsv` 缺失 → 重建并留 `.bak`；遗留 `.tmp` 不影响读取 |
| 失败透传与熔断 | `classify_failure` 表驱动：每类至少 2 条真实日志样本（取自 150-run 失败日志，脱敏后放 `tests/fixtures/`） |
| | 失败行含退出码、分类、日志路径；`-q` 下仍到 stderr；非 TTY 无 ANSI |
| | 熔断：假 `work` 连续失败 10 次 → 停止派发，实际调用次数 ≤ 10 + jobs-1，未开始者为 `not_started` 且进 `runs_failed.txt`；第 9 个失败后来 1 个成功 → 不触发；`missing` 夹在中间不清零也不计数；`--max-consecutive-failures 0` 不熔断；负数 `UsageError`；汇总含原因分布 |
| 优雅中断 | 池内跑 `sleep 30`，计时器线程 `os.kill(os.getpid(), SIGINT)`：`run_pool` 在 10 s 内返回 `interrupted=True`，子进程已不存在（`os.kill(pid, 0)` 抛 `ProcessLookupError`），预置的 `.aria2` 残留仍在 |
| | 子进程级端到端：`python3 -I` 起小脚本调用 `run_pool`，发 SIGINT → 退出码 130，stderr 不含 `Traceback`、`_python_exit`，stdout 含续传命令 |
| | 二次 SIGINT：worker 为 `sh -c 'trap "" TERM; sleep 60 & wait'`（忽略 SIGTERM 且有孙进程）；连发两次 SIGINT → 宽限期内强退，退出码 130，孙进程也被杀（验证按进程组 `SIGKILL`），stderr 有强退提示一行、无 traceback |
| | 续传命令：`--refresh-plan` 被剔除；含空格路径正确加引号；程序名两种调用方式 |
| | 非主线程调用 `run_pool` 不装信号处理器、不抛 `ValueError`；`STOP` 已置位时 `spawn` 立即杀掉新进程（竞态） |

必加用例（其余）：快照指纹一致复用且不调用 RunInfo/ENA/确认；`--no-live` 与非 TTY 无 ANSI；`doctor` 默认仅显式覆写键、`--all-config` 展开、api_key 脱敏。

必加用例（原）：指纹变化重测；TTL 内不重测；旧 `ascp_probe.json` 迁移；探测超时不崩；`-q` 无输出；API key 不出现在任何输出；非 TTY 无转义字符；ETA 在大小未知时为 `--`；`doctor` 退出码 0。

## 6. 分步实施与验收命令

通用验收（每步都跑）：`python3 -m pytest -q && ruff check src tests && mypy src`

### Phase 1

| 步 | 内容 | 验收 |
|---|---|---|
| 1.1 | `envprobe.py` 探测 + 缓存读写 + 指纹 + 旧缓存迁移 | `python3 -m pytest -q tests/test_envprobe.py` |
| 1.2 | `doctor` 子命令（默认仅非默认键 + 脱敏状态，`--all-config` 展开）、`download --check-env` | `PYTHONPATH=src python3 -m organise_sra doctor; echo $?` 输出每工具一行且退出码 0；pytest 断言键回显规则 |
| 1.3 | 能力摘要接入 `download` 首次/指纹变化路径 | 删缓存后 `PYTHONPATH=src python3 -m organise_sra download --dry-run ...` 见摘要；再跑一次不再打印 |
| 1.4 | 生效配置摘要 | `download ... -q` 无摘要；`download ... | cat` 无 ANSI；pytest 断言 API key 不出现 |
| 1.5 | 元数据阶段耗时 | `tests/test_progress.py` 断言行含 `已用`；联网回归：`PYTHONPATH=src python3 -m organise_sra all Polynoidae` |
| 1.6 | 逐 run 面板、速率、ETA、异常即时行；TTY 默认开，非 TTY 定时摘要行，`--no-live` | 假后端测试（伪造 3 个并发 run，其一 md5 失败）断言面板文本与异常行；非 TTY/`--no-live` 无 ANSI；真机小样：2 个小 run、`-j 2` 目测 |
| 1.7 | 计划快照 `state/download_plan.json`：指纹、24h URL TTL、`confirmed`+`confirmed_total_gb`、`--refresh-plan`、原子写、坏文件回退 | `pytest -q tests/test_plan.py`；同命令重跑不调用 RunInfo/ENA/确认（mock 断言），扣除 `.done/`；真机：同一命令跑两次，第二次 5 秒内进入下载并见 `复用已有下载计划 …` 提示，无 `[y/N]`、无项目列表 |
| 1.8 | `classify_failure` + 失败行（退出码、分类、日志路径）+ `--max-consecutive-failures`（默认 10，0 关闭）+ 错误分布汇总 | `pytest -q tests/test_failfast.py`：假后端连续失败触发熔断，成功清零；用 150-run 失败日志样本核对分类，`unknown` 占比应很低 |
| 1.9 | `procs.py` + `run_pool` 改 daemon 线程池：两级 Ctrl+C、保留断点、无 traceback、末行续传命令；二次进程组 SIGKILL + `os._exit(130)`。第一步先用最小脚本复现 `_python_exit` traceback | `pytest -q tests/test_interrupt.py`（向自身发 SIGINT，真实 `sleep` 子进程）；真机：`download` 中按 Ctrl+C 一次/两次，`pgrep -f aria2c` 无残留（只检查，不用 `pkill -f`） |

### Phase 2

| 步 | 内容 | 验收 |
|---|---|---|
| 2.1 | 原生 ena-ascp | 装好 ascp 的机器上 `download --source ena-ascp` 取 1 个小 run，md5 通过；未装时源链跳过并有原因 |
| 2.2 | 调参 | 基准表（连接数 × 速度）写入 docs；默认值取表中最优 |
| 2.3 | URL 复用 | 测试断言同一批 run 只发一次 ENA 请求 |
| 2.4 | sracat-rs 解包 | 同一 .sra 两条路径输出 fastq.gz 解压后逐行 diff 为空 |
| 2.5 | 容错换源 | 假后端：源 A 返回错误 md5，断言切到源 B 并成功；全败时失败清单含各源原因 |

## 7. 风险与未定项

| 风险 | 处理 |
|---|---|
| 面板重绘在非标准终端（WSL、tmux、CI）错乱 | 非 TTY 一律退化；`TERM=dumb` 也退化；提供 `--no-live` 手动关闭（已拍板） |
| 速率窗口抖动导致 ETA 乱跳 | 5 秒滑动平均，ETA 变化加平滑；大小未知显示 `--` |
| 探测拖慢启动 | 并行 + 5 秒超时 + 6 小时缓存 |
| ascp 真实下载探测消耗流量/时间 | 仍限 4 MB × 2；仅 ascp ready 时做 |
| 旧版本回退读不到新缓存 | 旧 `ascp_probe.json` 迁移后不删除 |
| sracat-rs 输出与 fasterq-dump 的 read 顺序/拆分不同 | 验收 2.4 逐行 diff；不一致则默认仍用 fasterq-dump，sracat-rs 设为可选 |
| 本机缺 ascp、aria2c、sracat-rs，无法在本机验收 Phase 2 | 已定：下载机新建独立环境 `sra-bench` 实测，不污染 base；Phase 1 仅靠 mock 验收 |
| 快照数据过期：ENA 重处理后 MD5/大小变化 | URL TTL 24 h 到期强制重查；总量变大则重新确认；`--refresh-plan` 兜底 |
| 熔断误杀：共性故障之外的偶发连续失败 | 默认 10 偏保守；`missing` 不计数；可设 0 关闭；汇总给原因分布供判断 |
| 子进程改自成进程组后，终端 Ctrl+C 不再直达子进程 | 由 `procs` 处理器统一 `killpg`；漏收口的 `subprocess` 入口会变成杀不掉，故 1.9 要求 `grep subprocess` 全量核对 |
| `os._exit(130)` 强退不写 status/history | 成功项靠 `.done` 原子标记，计划靠快照；重跑同一命令即恢复 |

## 8. 已拍板（用户 2026-12-05）与实施期待核实

| # | 事项 | 结论 |
|---|---|---|
| 1 | 实时面板 | TTY 默认开；非 TTY 退化为定时纯文本摘要行；`--no-live` 关闭刷新；`-q` 静音（3.3a） |
| 2 | Phase 2 实测 | 下载机新建独立 conda/mamba 环境（如 `sra-bench`）装 aria2、axel、sra-tools、aspera-cli、sracat-rs、kingfisher、iseq，不污染 base；环境目录放 P 盘；Phase 1 开发与验收全部依赖 mock 单测 |
| 3 | `doctor` 回显 | 默认仅 config 路径 + 非默认键 + 脱敏状态；`--all-config` 展开全部（3.3a） |
| 4 | 指纹与确认 | 指纹不含 `--confirm-gb`；快照存 `confirmed` 与 `confirmed_total_gb`；总量未超过则跳过 `[y/N]`，变大则重新确认（3.3b） |
| 5 | 二次 Ctrl+C | 第一次优雅停止；第二次优先按进程组 `SIGKILL` 后 `os._exit(130)`，stderr 一行强退提示，均无 traceback（3.3d） |
| 6 | URL 缓存超 24 h | 保留 run 列表与 `confirmed`，只重查 URL，打印一行提示，不重新确认（3.3b） |
| 7 | 范围 | 快照、失败透传与熔断、Ctrl+C 三项全进 Phase 1（共 9 步） |

**实施期待核实（当前【未确证】）**

1. `_python_exit` 在目标 Python 版本上的 join 行为：用最小复现脚本确认（1.9 第一步）。
2. aria2c 收到 SIGTERM 后是否落盘 `.aria2` 控制文件：实测。
3. `classify_failure` 规则：按 150-run 失败日志校准。
4. 熔断退出码取值：对照 `cli` 现有约定（现有 1、3）。
5. `-q` 下失败行的现行行为；`runs_failed.txt` 作输入时是否再套筛选；`BAD_STATUS` 是否需加入 `not_started`。
6. bioconda 各包名称与可用性（Phase 2 建环境前）。
