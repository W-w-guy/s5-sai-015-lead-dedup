# 数据来源与可复核性（#2553 线索查重）

本交付包**不含任何真实企业信息或个人信息**。全部线索、企业名、信用代码均为虚构，且可完整重放。

## 数据清单

| 数据 | 规模 | 生成方式 | 位置 |
| --- | --- | --- | --- |
| 企业名测试对 | 50 对（同名变体 20 / 不同 15 / 近名 10 / 完全相同 5） | `tools/gen_data.py` 按模板组合生成 | `data/name_pairs.jsonl` |
| 压测线索 | 10,000 条 | `tools/gen_data.py` 生成 | `data/leads_10000.jsonl` |
| 压测用会员企业 / 已签约客户 | 501 / 401 条（**运行时派生，不进数据文件**） | `tools/bench_pg.py::build_other_subjects()` 按线索派生（每 20 条线索 1 条会员企业、每 25 条 1 条客户，另有 2 条同信用代码的跨类型 exact） | 不落盘，`bench_pg.py --fresh` 时写入 `dedup_subject` |
| 召回样例 | 3 条 | 手写字面量（用于精确/模糊/删除三类判定） | `data/cases.jsonl` |

## 生成与重跑

| 项 | 值 |
| --- | --- |
| 生成脚本 | `tools/gen_data.py` |
| 生成脚本 sha256 | `061ebb5c053857b5f43231b9b8ef0b16aa682938614faffe270d6b03c1fa10df` |
| 归一化实现 | `dedup/normalize.py` |
| 归一化 sha256 | `3e2a16e3b7ca3d881f9a7ff2594e17f12d73b37bf649d282691fd4af0509b517` |
| 压测脚本 | `tools/bench_pg.py`（PG 端）与 `tools/bench.py`（内存端） |
| 召回存储 sha256 | `dedup/store.py` `30a2cdca4946a6a9054604bd7d4421f6e1e4340911e1878ce6222dba7c143e54` ｜ `dedup/recall.py` `6a8fe041e43c0fce7edf88c6c3a29c78804e8aa586773538ef2f5d16b02fdccb` |
| 迁移文件 | `migrations/001_dedup_index.sql` sha256 `b230016835b7c082f403713158b24b027a3018274b4046b6dee6c2bc1d2abb36` |
| 压测脚本 sha256 | `c9ae860011aa70d5a34630acb14c68a27bb486817a37e1b7eb6d103b10628b5c`（2026-12-19 返工后：压的是 `find_duplicate_candidates(lead_id, PgStore)`） |
| 种子 | `seed=2553`（`tools/gen_data.py` 的 `build_leads(n=10000, seed=2553)`） |
| 随机性 | 固定种子，同一脚本重跑产出逐字节相同的数据文件 |
| 重跑命令 | `python tools/gen_data.py` |
| 产出规模 | 50 对名称 / 10,000 条线索 / 3 条样例；压测 200 样本 |

## 虚构声明

- 企业名统一用「示例」前缀（示例科技、示例星河、示例云栈等），不含真实企业名称。
- 统一社会信用代码为虚构值，形态为 `91 + 6 位行政区 + MA + 7 位序号 + 1 位校验`，共 18 位，**中间夹字母**（如 `91999999MA00000022`）——
  最长连续数字段 8 位（< 16），既符合真实形态，也不会被 PII 正则误判为身份证号或银行卡号。
- 联系人信息只存 HMAC 哈希（`contact_phone_hash` / `contact_email_hash`），**不读原文**，
  这是工单【本单范围】明确要求的：CRM 侧存哈希，本单只比对哈希。

## PII 扫描

`python verify.py` 的「保密」段对整包做四类正则扫描（手机号 / 邮箱 / 身份证 / 银行卡），
断言 `scanned > 0` 且 `hits == 0`，并配一条反证（真邮箱必须命中、`@pytest.mark` 装饰器串必须不被误判）。
当前读数：`scanned=31 hits=0`（两个平台一致）。扫描范围与打包规则共用同一套 `SKIP_DIRS`，覆盖包内全部源码/文档/数据文件（`.py .md .csv .txt .json .jsonl .yml .yaml .ini .html .sql`）；`logs/*.log` 与 `SHA256SUMS.txt` 不在扫描范围（前者是本项目自己输出的断言行，不含业务数据；后者是纯十六进制哈希，扫它只会产生假阳性）。

> 记录两次真实修正：① 初版 verify 没有 PII 断言，而本文要写「命中 0」——那是没有断言支撑的声明；
> ② 补上断言后又抓出 20000 处命中：`data/leads_10000.jsonl` 的信用代码原用 `91%06d%010d` 生成，
> 是 18 位**纯数字**，被身份证与银行卡正则各命中一次。改成中间夹字母的 18 位形态后归零。
> 这两条与 #2835 的邮箱误判同源：**规则太宽会把正常业务文本判成 PII，而只有断言能发现它**。

## 客户名称

交付件内不出现客户名称，统一称「会员空间平台」。
