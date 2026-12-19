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

## 结果对照（2026-12-19 返工后重新实跑）

| 检查项 | Windows | Ubuntu |
| --- | --- | --- |
| 文本文件含 CR | 0 个 | 0 个 |
| `sha256sum -c SHA256SUMS.txt` | 全部 OK | 全部 OK |
| `verify.py --no-pg` | **30/30 PASS** | 30/30 PASS（另有真库段） |
| `verify.py`（全量，含真库段） | 不适用（无 pg_trgm，见下） | **49/49 PASS** |
| `pytest` 全套 | **42 passed, 1 skipped**（skip 真库用例） | **43 passed**（带 DEDUP_PG_DSN） |
| 注入 `tools/inject.py` | **10/10 抓到**（MISSED 0 / INVALID 0） | 同（代码相同，注入全在 Windows 侧跑） |
| 内存后端 P95（200 样本） | **105.84 ms** | **85.80 ms** |
| PG + pg_trgm 后端 P95（召回函数 `find_duplicate_candidates`，200 样本 / 10902 条主体） | 不适用 | **47.00 ms** |
| GIN 索引可用于 `norm_name % q` | 不适用 | True（C 段「仅 trigram 条件」节点行命中 `idx_dedup_subject_norm_trgm`） |
| PII 扫描 | scanned=31 hits=0 | scanned=31 hits=0 |

两个平台跑完后 `sha256sum -c` 全部 OK，说明跑测试**不会改动**任何被校验和覆盖的文件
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

- Windows 侧跑 `tools/bench.py`（内存后端压测）与 `verify.py --no-pg`，这 30 条全部真跑通过
  （含 4 条源码层断言：PgStore 有 recall 等方法、模糊 SQL 用 `%`+similarity+前 10、recall.py 走 store.recall、
  SQL 覆盖三类主体 —— 这 4 条不需要数据库，两个平台都跑）；
- 真库相关断言（压测记录 4、EXPLAIN 7、真库 8、迁移 1）在 Ubuntu 的
  系统 PostgreSQL 16.15 + pg_trgm 1.6 上真跑通过，日志见 `logs/verify_ubuntu.log`；
- `logs/bench_pg_ubuntu.json`、`logs/explain_fuzzy.txt`、`logs/explain_exact.txt` 是 **Ubuntu 侧真跑产物**，
  原样带回，未作任何修改（`reports/` 是每次重写的产物目录，不进包；`logs/` 是它的固化快照）。

这不是「没做」，是「该平台缺这个扩展」——如实写明，不声称 Windows 侧也验过真库。

## Ubuntu 侧多跑的一步：全新目录 + 自动补齐

把 zip 解压到全新的空目录后直接跑 `verify.py`：`reports/` 按打包规则不进包
（每次跑都会变，进了校验和买家一跑就 mismatch），所以第一次会缺 `reports/bench.json`
与 `reports/bench_pg.json`。

`verify.py` 里对此的处理是**先真跑一遍压测补齐**再断言，而不是判失败。
买家拿到包后：`DEDUP_PG_DSN=... python3 verify.py` 会先跑 `tools/bench_pg.py --fresh` 灌库再断言。

## 返工前本机闸门抓到的真问题（保留记录）

### 1) 打包前 CRLF 检查拦下 21 个文件
`tools/make_zip.py` 在写 zip 之前逐个检查文本文件是否含 `\r\n`，第一次跑直接 `rc=3` 并列出 21 个文件。
全部转 LF 后才允许打包 —— 否则 Linux clone 后 `sha256sum -c` 会大范围 FAILED。

### 2) `data/*.jsonl` 是 CRLF
`tools/gen_data.py` 的两处 `open(..., "w", encoding="utf-8")` 漏了 `newline="\n"`，Windows 默认写出 CRLF。
修法：加 `newline="\n"` 后重跑（固定种子 `seed=2553`，内容不变，只少 `\r`）。

### 3) `credit_code` 是 18 位纯数字，被 PII 正则命中 20000 处
改成 `91 + 6 位行政区 + MA + 7 位序号 + 1 位校验`，中间夹字母，最长连续数字段 8 位（< 16），命中归零。

### 4) PII 扫描范围与打包规则不一致
修法是扫描与打包共用同一套排除规则，并把 `.jsonl` 纳入扩展名白名单。

## 日志

- Windows：`logs/verify_win.log`（30/30 PASS）、`logs/bench_memory_windows.json`、`logs/pytest_win.log`
- Ubuntu：`logs/verify_ubuntu.log`（49/49 PASS）、`logs/bench_pg_ubuntu.json`、`logs/explain_fuzzy.txt`、`logs/explain_exact.txt`、`logs/pytest_ubuntu.log`

## 读数会随机器负载波动

P95 是计时类指标，同一份代码连跑两次会有几毫秒差（本次 Ubuntu 多轮：PG 47.00 / 42.50 ms，内存 85.80 / 80.73 ms）。
判定阈值固定为 300 ms，两份日志 `logs/verify_ubuntu.log`、`logs/verify_win.log` 均为该次真跑原样输出，未修饰。
