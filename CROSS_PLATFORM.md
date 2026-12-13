# 跨平台实跑记录（#2553 线索查重）

## 传输与一致性

交付包在 Windows 侧打成 `dedup2553.zip`，用 scp 传到 Ubuntu 虚拟机（192.168.112.128），
`unzip` 到**全新空目录**后解压，两侧 zip 的 sha256 逐位相同。

> 本文件自身在包内，所以这里**不写** zip 的 sha256 与字节数——加进本文后 zip 就变了，
> 写死必然自相矛盾。真实 sha256 由 `SHA256SUMS.txt` 复核，具体值写在交付说明里（包外）。

## 环境

| 项 | Windows 11 | Ubuntu 24.04 |
| --- | --- | --- |
| Python | 3.11.7 | 3.12.3 |
| PostgreSQL | 16.2（pgserver 内嵌） | 16.15（系统 postgresql-16 + contrib） |
| pg_trgm | **不可用**（见下） | 1.6 可用 |
| pg8000 | 1.31.6 | 1.31.6 |

## 结果对照

| 检查项 | Windows | Ubuntu |
| --- | --- | --- |
| 文本文件含 CR | 0 个 | 0 个 |
| `sha256sum -c SHA256SUMS.txt` | **33/33 OK** | **33/33 OK** |
| `verify.py --no-pg`（全新解压目录，缺 reports/ 自动补齐） | **26/26 PASS** | 26/26 PASS |
| `verify.py`（全量，含 PG 段） | 不适用（无 pg_trgm，见下） | **33/33 PASS** |
| `pytest` 全套 | 26 passed | 33 passed |
| 内存后端 P95 | **106.68 ms** | **86.54 ms（200 样本）** |
| PG + pg_trgm 后端 P95 | 不适用 | **44.04 ms**（200 样本 / 10000 条） |
| GIN 索引可用于 `norm_name % q` | 不适用 | True（强制对照 B 段节点行命中） |
| PII 扫描 | scanned=31 hits=0 | scanned=31 hits=0 |

两个平台跑完后 `sha256sum -c` 都是 33/33 OK，说明跑测试**不会改动**任何被校验和覆盖的文件
（`reports/` 是运行产物，按打包规则不进 zip、也不进校验和）。

## 关于 Windows 侧没有 pg_trgm

pgserver 内嵌的 PostgreSQL 只带核心扩展，**不含 contrib 里的 pg_trgm**
（`share/postgresql/extension` 下没有 `pg_trgm.control`）。实测在本机起库后执行
`CREATE EXTENSION pg_trgm` 直接报：

```
ERROR: extension "pg_trgm" is not available
DETAIL: Could not open extension control file .../share/extension/pg_trgm.control
```

因此：

- Windows 侧跑 `tools/bench.py`（内存后端压测）与 `verify.py --no-pg`（跳过 PG 段），
  这 26 条全部真跑通过；
- PG 相关的 7 条（PG 后端 P95、EXPLAIN 四段、索引节点、迁移文件）在 Ubuntu 的
  系统 PostgreSQL 16.15 + pg_trgm 1.6 上真跑通过，日志见 `logs/verify_ubuntu.log`；
- `logs/bench_pg_ubuntu.json` 与 `logs/explain_fuzzy.txt` 是 **Ubuntu 侧真跑产物**，
  原样带回，未作任何修改（`reports/` 是每次重写的产物目录，不进包；`logs/` 是它的固化快照）。

这不是「没做」，是「该平台缺这个扩展」——如实写明，不声称 Windows 侧也验过真库。

## Ubuntu 侧多跑的一步：全新目录 + 自动补齐

把 zip 解压到全新的空目录后直接跑 `verify.py`：`reports/` 按打包规则不进包
（每次跑都会变，进了校验和买家一跑就 mismatch），所以第一次会缺 `reports/bench.json`
与 `reports/bench_pg.json`。

`verify.py` 里对此的处理是**先真跑一遍压测补齐**再断言，而不是判失败。实测输出：

```
（缺 reports/bench.json（内存后端压测），先真跑一遍压测补齐）
（缺 reports/bench_pg.json，用 DEDUP_PG_DSN 真跑一遍）
SUMMARY 33/33 PASS
```

这一步证明「买家拿到包，按 README 第一条命令跑就能过」，不依赖我预先跑过什么。

## 本机闸门抓到的真问题

### 1) 打包前 CRLF 检查拦下 21 个文件

`tools/make_zip.py` 在写 zip 之前逐个检查文本文件是否含 `\r\n`，第一次跑直接
`rc=3` 并列出 21 个文件（`pytest.ini`、`dedup/*.py`、`tests/*.py`、`tools/*.py` 等）。
全部转 LF 后才允许打包 —— 否则 Linux clone 后 `sha256sum -c` 会大范围 FAILED。

### 2) `data/*.jsonl` 是 CRLF（`CR` 被写进了数据）

`tools/gen_data.py` 的两处 `open(..., "w", encoding="utf-8")` 漏了 `newline="\n"`，
Windows 默认写出 CRLF。三个数据文件因此各多出「行数」个字节
（leads 3,098,210 → 3,088,210，正好少 10,000；name_pairs 7,875 → 7,825，正好少 50）。

修法：生成器加 `newline="\n"` 后重跑（固定种子 `seed=2553`，内容不变，只少 `\r`），
`data/cases.jsonl` 是手写字面量，单独做 CRLF→LF 转换。
这条与第 1 条不同：第 1 条是源码文件，这条是**交付数据本身**，买家 clone 后同样会 mismatch。

### 3) `credit_code` 是 18 位纯数字，被 PII 正则命中 20000 处

补上 PII 断言后立刻报：

```
[FAIL] 保密 PII hits 必须为 0 | scanned=25 hits=20000
     命中=[('data/leads_10000.jsonl', '身份证', '9199***'), ('data/leads_10000.jsonl', '银行卡', '9199***'), ...]
```

根因：信用代码原用 `"91%06d%010d"` 生成，是 18 位**纯数字**，身份证正则（17 位数字+X）
与银行卡正则（16~19 位数字）各命中一次，10000 行 × 2 = 20000。

修法：改成 `91 + 6 位行政区 + MA + 7 位序号 + 1 位校验`，共 18 位、中间夹字母，
最长连续数字段 8 位（< 16），形态仍真实、唯一性不变，命中归零。

这条是 PII 断言存在的直接价值：没有它，本文会写着「命中 0」而实际是 20000。

### 4) PII 扫描范围与打包规则不一致（scanned=33/43 ≠ 包内文件数）

原先 `verify.py` 的扫描用自己的一份 `SKIP_DIRS`（没排除 `prop/`、`reports/`），
且不扫 `.jsonl`，于是 `scanned` 既大于包内文件数（含私有件与运行产物），
又漏掉了最该扫的 `data/*.jsonl`。修法是扫描与打包共用同一套排除规则
（下划线前缀排除 + `SKIP_DIRS` + `KEEP_NAMES`），并把 `.jsonl` 纳入扩展名白名单。
现在 `scanned=25` 恰好等于包内可扫描文件数。

## 日志

- Windows：`logs/verify_win.log`（26/26 PASS）、`reports/bench.json`
- Ubuntu：`logs/verify_ubuntu.log`（33/33 PASS）、`reports/bench_pg.json`、`reports/explain_fuzzy.txt`

## 读数会随机器负载波动

P95 是计时类指标，同一份代码连跑两次也会有几十毫秒的差（本次 Ubuntu 两轮：内存 86.54 / 80.73 ms，PG 44.04 / 38.74 ms）。判定阈值固定为 300 ms，两份日志 `logs/verify_ubuntu.log`、`logs/verify_win.log` 均为该次真跑原样输出，未修饰。
