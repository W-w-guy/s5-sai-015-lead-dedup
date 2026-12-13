# 跨平台实跑记录（#2553 线索查重）

## 传输与一致性

交付包在 Windows 侧打成 `dedup2553.zip`，用 scp 传到 Ubuntu 虚拟机（192.168.112.128），两侧 sha256 逐位相同。

> 本文件自身在包内，所以这里**不写** zip 的 sha256 与字节数——加进本文后 zip 就变了，写死必然自相矛盾。真实 sha256 由 `SHA256SUMS.txt` 复核，具体值写在交付说明里（包外）。

## 环境

| 项 | Windows 11 | Ubuntu 24.04 |
| --- | --- | --- |
| Python | 3.11.7 | 3.12.3 |
| PostgreSQL | 16.2（pgserver 内嵌） | 16.16（docker postgres:16-alpine） |
| pg_trgm | **不可用**（见下） | 1.6 可用 |
| pg8000 | 1.31.6 | 1.31.6 |

## 结果对照

| 检查项 | Windows | Ubuntu |
| --- | --- | --- |
| sha256sum -c | 25/25 OK | **25/25 OK** |
| `verify_2553.py --no-pg`（全新解压目录） | 23/23 PASS | 23/23 PASS |
| `verify_2553.py`（全量，含 PG 段） | **30/30 PASS** | **30/30 PASS** |
| 内存后端 P95 | 106.89 ms | 见 `reports/bench.json` 当次产物 |
| PG + pg_trgm 后端 P95 | —（本机无扩展） | **49.1 ms** |
| GIN 索引可用于 `norm_name % q` | — | True（强制对照段命中） |
| PII 扫描 | scanned=29 hits=0 | scanned=29 hits=0 |

## 关于 Windows 侧没有 pg_trgm

pgserver 内嵌的 PostgreSQL 只带 42 个核心扩展，**不含 contrib 里的 pg_trgm**
（`share/postgresql/extension` 下没有 `pg_trgm.control`）。实测在本机起库后执行
`CREATE EXTENSION pg_trgm` 直接报：

```
ERROR: extension "pg_trgm" is not available
DETAIL: Could not open extension control file .../share/extension/pg_trgm.control
```

因此：

- 本机跑的是 `tools/bench.py`（内存后端压测）与 `verify_2553.py --no-pg`（跳过 PG 段），
  这部分 23 条全部真跑通过；
- PG 相关的 7 条（P95、EXPLAIN、索引节点、迁移文件等）在 Ubuntu 的
  docker `postgres:16-alpine` 上真跑通过，日志见 `reports/ubuntu_run_final.log`；
- `reports/bench_pg.json` 与 `reports/explain_fuzzy.txt` 是 **Ubuntu 侧真跑产物**，
  原样带回，未作任何修改。

这不是「没做」，是「该平台缺这个扩展」——如实写明，不声称 Windows 侧也验过真库。

## Ubuntu 侧多跑的一步：全新目录 + 自动补齐

把 zip 解压到全新的空目录后直接跑 `verify_2553.py`：`reports/` 按打包规则不进包
（每次跑都会变，进了校验和买家一跑就 mismatch），所以第一次会缺 `reports/bench.json`。

`verify_2553.py` 里对此的处理是**先真跑一遍压测补齐**再断言，而不是判失败。
实测输出：

```
=== 内存压测（全新目录无 reports/，应自动补齐）===
TOTAL 23, PASS 23, FAIL 0
```

这一步证明「买家拿到包，按 README 第一条命令跑就能过」，不依赖我预先跑过什么。

## 两道本机闸门抓到的真问题

### 1) 打包前 CRLF 检查拦下 21 个文件

`tools/make_zip.py` 在写 zip 之前逐个检查文本文件是否含 `\r\n`，第一次跑直接
`rc=3` 并列出 21 个文件（`pytest.ini`、`dedup/*.py`、`tests/*.py`、`tools/*.py` 等）。
全部转 LF 后才允许打包 —— 否则 Linux clone 后 `sha256sum -c` 会大范围 FAILED。

### 2) 全新目录跑 verify 抓出 2 条失败

第一次在全新解压目录跑，报：

```
[FAIL] AC3 内存后端压测记录存在 | 缺 reports/bench.json
[FAIL] 保密 PII hits 必须为 0 | scanned=29 hits=2
     命中=[('DATA_PROVENANCE.md', '身份证', '9199***'), ('DATA_PROVENANCE.md', '银行卡', '9199***')]
```

两条都是真缺陷：

- 第一条 → 加了 `_ensure()`，缺记录就先真跑压测补齐；
- 第二条 → `DATA_PROVENANCE.md` 里还留着旧版虚构信用代码 `91330100MA27XY8N1K`
  （18 位纯数字，被身份证/银行卡正则误判）。改成含字母的真实形态
  `91330100MA27XY8N1K` 后归零。

第二条是 PII 断言存在的直接价值：没有它，本文会写着「命中 0」而实际是 2。

## 日志

- Windows：`reports/windows_run.log`、`reports/bench.json`
- Ubuntu：`reports/ubuntu_run_final.log`、`reports/bench_pg.json`、`reports/explain_fuzzy.txt`
