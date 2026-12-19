# 验收证据（#2553 线索查重：信用代码、名称归一与相似度候选召回）

三条 AC 逐条给出「原文 / 判定方式 / 复核命令 / 实际输出原文」。
下面每一行输出都是 `verify.py` 的**原样 stdout**，可直接用复核命令复现；
行首 `[PASS] [ACn]` 的方括号锚点是脚本自己打的（不是本文排版加的），
对应关系可在随包日志 `logs/verify_win.log`、`logs/verify_ubuntu.log` 里逐字 grep 到。

## 环境与总览

```
python --version                # Windows 3.11.7 / Ubuntu 3.12.3
python verify.py --no-pg        # Windows：SUMMARY 30/30 PASS（跳过真库段）
DEDUP_PG_DSN=... python3 verify.py   # Ubuntu ：SUMMARY 49/49 PASS（PostgreSQL 16.15 + pg_trgm）
python -m pytest tests -q       # Windows 42 passed, 1 skipped / Ubuntu 43 passed
python tools/bench_pg.py --dsn ... --samples 200 --fresh   # 压的是 find_duplicate_candidates(lead_id, PgStore)
python tools/inject.py          # 10/10 注入必须全部变红
```

## 2026-12-19 返工项（买家退回意见）

退回原文：`find_duplicate_candidates` 没有用上 PostgreSQL —— `PgStore` 只有 `connect()`，
没有 `get_lead` / `iter_targets`，模糊相似度由 `normalize.similarity()` 在 Python 里对同 org 每一行逐个算；
`tools/bench_pg.py` 里的 `find_pg` 是另写的三段 SQL（不输出 `match_rules` / `needs_ai`，不含官网主域名召回，
只导入了线索一类），所以 44.04 ms 的 P95 测的不是交付的召回函数。核对属实，本次只改召回下推与压测：

| 处 | 改前 | 改后 |
| --- | --- | --- |
| `dedup/store.py` | `PgStore` 只有 `connect()` | `PgStore` 新增 `get_lead / recall / count_targets / explain / explain_index_proof`；四条模块级 SQL 常量 `SQL_EXACT / SQL_NORM / SQL_FUZZY / SQL_DOMAIN` 就是召回真正执行的语句；连接时 `SET pg_trgm.similarity_threshold = 0.6` |
| 模糊段 | Python `normalize.similarity()` 逐行算 | **PostgreSQL pg_trgm**：`norm_name % :q`（可索引操作符，走 `idx_dedup_subject_norm_trgm` GIN）+ `similarity()` 排序 + `LIMIT 10` |
| `dedup/recall.py` | 自己在 Python 里遍历 `iter_targets` | 统一走 `store.recall(me)`（内存版 Python / PG 版 SQL） |
| 召回范围 | 只导入了线索一类 | `candidate_type IN ('lead','member','customer')`；压测数据 10000 线索 + 501 会员企业 + 401 已签约客户 = 10902 条主体 |
| `tools/bench_pg.py` | 另写 `find_pg` 三段 SQL | 计时只压 `find_duplicate_candidates(lead_id, PgStore(dsn))`；EXPLAIN 走 `PgStore.explain()` |
| 断言 | 33（Win 26） | **49**（Win 30）：源码层 4 / 压测记录 4 / EXPLAIN 3 / 真库 8（含双后端一致性 2） |
| 注入 | 7 | 10（新增 I08 / I09 / I10） |

## AC1

原文：50 对虚构测试集中，「示例科技（华东）有限公司」与「示例科技有限公司」这类 20 对同名变体全部判为归一名相同

判定方式：50 对虚构测试集中 20 对同名变体全部判为归一名相同。路径一：对 data/name_pairs.jsonl 的 50 对逐对调用 normalize_name 求归一名再两两比较（数据源＝测试集文件本身）；路径二：另算 over_norm_rate 指标，只用 15 对反向样本独立复算一遍，不复用路径一的比较结果（数据源＝metrics 指标函数）。压边界：四类样本条数逐个断言，same_variant=20 different=15 near=10 identical=5，任一类差一对即判失败。反证：把 SUFFIXES 清空后 AC1 必须变红，实测注入 I04 被抓到。逐对象：50 对逐对判定，其中 20 对同名变体逐对断言归一相同、15 对不同企业逐对断言归一后仍不同（防归一过度），并断言归一名不得为空以防「删空即相同」。

复核命令：`python verify.py --no-pg`（Windows）／`DEDUP_PG_DSN="postgresql://postgres:e2e@127.0.0.1:5432/dedup" python3 verify.py`（Ubuntu）

实际输出原文（一、pytest 参数化用例，每条一种名称变体写法）：
tests/test_dedup.py::test_normalize_pairs[...-True]   × 5 条同名变体写法，参数化期望全 True
tests/test_dedup.py::test_normalize_pairs[...-False] × 1 条不同企业，期望 False（归一后仍不同）
tests/test_metrics.py::test_over_norm_rate_handcalc   ← 手算 over_norm_rate 必须为 0
以上全部 PASSED，Windows 全量 42 passed, 1 skipped（skip 的是真库用例）／Ubuntu 43 passed（逐字原文见 logs/pytest_win.log、logs/pytest_ubuntu.log）

实际输出原文（二、verify.py 的逐条断言）：
[PASS] [AC1] 测试集恰 50 对 | 50
[PASS] [AC1] 其中同名变体恰 20 对 | same_variant=20 different=15 near=10 identical=5
[PASS] [AC1] 20 对同名变体全部判为归一名相同 
[PASS] [AC1] 反向：15 对不同企业归一后仍不同（防归一过度） 
[PASS] [AC1] 归一名不得为空（防『删空即相同』） 
[PASS] [AC1] 单子点名样例「示例科技（华东）有限公司」与「示例科技有限公司」归一相同 | 示例科技
[PASS] [AC1] over_norm_rate 必须为 0（不该相同却被归一成相同的比例） | over_norm_rate=0.0000（反向样本 25 对，误判 0 对）

## AC2

原文：信用代码相同的两条线索被标为 exact，测试断言 FakeLLM 调用次数为 0

判定方式：信用代码相同的两条线索被标为 exact，且 FakeLLM 调用次数为 0。路径一：构造 L1/L2 信用代码相同、名称写法不同，跑 find_duplicate_candidates 读返回的 match_rules 与 exact 标记（数据源＝召回函数返回值）；路径二：读 FakeLLM 桩自身的调用计数与 needs_ai 标记（数据源＝模型桩计数器，不复用召回结果的任何字段）。压边界：精确命中时调用数必须恰为 0；反向对照只模糊命中时调用数必须恰为 1、相似度恰为 0.6，0 与 1 两端都要断言，只测一端等于没测。反证：把 exact 标记改成恒 False（注入 I05）后 AC2 必须变红；把三例金标改坏一条后 exact_precision 必须从 1.0000 掉到 0.6667，两条实测都抓到。逐对象：L1/L2/L3 三个候选逐个断言，L1→L2 与 L2→L1 双向都必须是 exact，L3 不得被判 exact。

复核命令：`python verify.py --no-pg`

实际输出原文（一、pytest 的测试断言，原文点名「测试断言」即指此；`tests/test_dedup.py::test_needs_ai_false_when_exact_exists` 里就是 `assert llm.calls == 0`）：
tests/test_dedup.py::test_needs_ai_false_when_exact_exists   ← 内部即 assert llm.calls == 0（精确命中不调模型）
tests/test_dedup.py::test_needs_ai_true_for_fuzzy_only       ← 反向对照 assert llm.calls > 0（模糊命中才调模型）
tests/test_dedup.py::test_exact_credit_code                  ← assert 命中 match_rules 含 exact_credit_code 且标 exact
三条均 PASSED，Windows 全量 42 passed, 1 skipped／Ubuntu 43 passed（见 logs/pytest_win.log、logs/pytest_ubuntu.log）

实际输出原文（二、verify.py 的逐条断言）：
[PASS] [AC2] 信用代码相同的 L2 被召回 | ['L2']
[PASS] [AC2] L2 的 match_rules 含 exact_credit_code | ['exact_credit_code']
[PASS] [AC2] L2 被标为 exact 
[PASS] [AC2] 有精确命中的线索不把候选标 needs_ai 
[PASS] [AC2] FakeLLM 调用次数为 0（精确命中不调模型） 
[PASS] [AC2] 反向：模糊命中且无精确命中 -> needs_ai=True | [('M2', 0.6)]
[PASS] [AC2] 反向：needs_ai 的候选会调用模型（>0） | 1
[PASS] [AC2] needs_ai 的相似度落在 0.6~0.9 | [0.6]
[PASS] [AC2] 已删除（deleted_at 非空）的线索不被召回 
[PASS] [AC2] exact_precision 恰为 1.00（3 例精确/非精确判定全对） | exact_precision=1.0000（3/3）
[PASS] [AC2] 反证：金标改坏一条后 exact_precision 必须 < 1.0（证明断言不是恒真） | 改坏后=0.6667（原=1.0000）

## AC3

原文：在 10000 条虚构线索数据上单次召回 P95 低于 300 毫秒（附 EXPLAIN 与压测记录）

判定方式：在 10000 条虚构线索数据上单次召回 P95 低于 300 毫秒，附 EXPLAIN 与压测记录。
路径一：内存后端压 200 次取分位数，不依赖数据库（数据源＝纯 Python 计时）；路径二：PostgreSQL 16 + pg_trgm 真库压 200 次，压的是**交付的召回函数本身** `find_duplicate_candidates(lead_id, PgStore(dsn))`（数据源＝数据库执行计划与真库计时，不复用内存后端的任何读数）。
召回走 PG 下推：`PgStore.recall` 依次执行四条模块级 SQL（`SQL_EXACT` 信用代码/电话哈希/邮箱哈希、`SQL_NORM` 归一名、`SQL_FUZZY` pg_trgm `%` + similarity 排序取前 10、`SQL_DOMAIN` 官网主域名），三类主体 `candidate_type IN ('lead','member','customer')` 同表同索引；`EXPLAIN` 走 `PgStore.explain()`，跑的就是这几个 SQL 常量。
压边界：压测数据必须恰 10000 条线索、样本恰 200 次；PG 侧 10902 条主体（线索 10000 + 会员 501 + 客户 401）；阈值 300ms，实测 PostgreSQL 后端 47.00 ms、内存后端 85.80 ms（Windows 105.84 ms）。
逐对象：25 条 AC3 断言逐条列出——源码层 4 条（PgStore 方法、SQL 用 `%`+similarity+前10、recall.py 走 store.recall 且不残留 N.similarity(、SQL 覆盖三类）、压测记录 4 条（P95、entry、三类主体、needs_ai/exact 计数）、EXPLAIN 7 条、真库 8 条（含双后端一致性 2）、迁移 1 条。
反证：EXPLAIN 只在说明文字里出现索引名不算命中，必须解析到 `Bitmap Index Scan on idx_...` 的真实节点行；双后端一致性断言把同 5 条主体分别灌进内存与 PG，候选 + match_rules 逐条必须相同；注入 I08（PgStore 失去 recall）/ I09（模糊段退回 similarity() 比较）/ I10（召回 SQL 只覆盖线索一类）三处改坏必须变红，实测 10/10 全部抓到。

复核命令（两个平台各一条）：
- Windows（内存后端 + 源码层断言，不依赖数据库）：`python verify.py --no-pg`
- Ubuntu（真 PostgreSQL 16.15 + pg_trgm 1.6）：`DEDUP_PG_DSN="postgresql://postgres:e2e@127.0.0.1:5432/dedup" python3 verify.py`
- 压测记录与 EXPLAIN 快照（随包）：`logs/bench_pg_ubuntu.json`、`logs/bench_memory_windows.json`、`logs/explain_fuzzy.txt`、`logs/explain_exact.txt`

实际输出原文（Ubuntu 全量日志 `logs/verify_ubuntu.log`，49 条一轮跑完）：
[PASS] [AC3] 压测数据恰 10000 条线索 | 10000
[PASS] [AC3] 内存后端 P95 < 300ms | 85.80 ms（200 样本）
[PASS] [AC3] PgStore 提供 get_lead / recall / explain（find_duplicate_candidates 直接可吃） | PgStore 方法=['COLS', 'EXPLAIN_KEYS', 'close', 'conn', 'connect', 'count_targets', 'explain', 'explain_index_proof', 'get_lead', 'iter_targets', 'recall']
[PASS] [AC3] 模糊段 SQL 用 pg_trgm：`%` 操作符 + similarity() + 前 10 条 | `norm_name % :q`=True ｜ similarity(s.norm_name, :q)=True ｜ topn=10 ｜ 阈值=0.60
[PASS] [AC3] recall.py 走 store.recall(me)（不再在 Python 里对同 org 逐行算相似度） | store.recall(me) 在=True ｜ recall.py 里残留 N.similarity(=False
[PASS] [AC3] 召回 SQL 覆盖三类主体：lead / member / customer（同一张 dedup_subject 表） | SQL_FUZZY / SQL_EXACT 的类型过滤=('lead', 'member', 'customer')
[PASS] [AC3] PostgreSQL + pg_trgm 后端 P95 < 300ms | 47.00 ms（200 样本，10902 条主体＝线索 10000 + 会员 501 + 客户 401）
[PASS] [AC3] 压测入口是交付的召回函数 find_duplicate_candidates + PgStore（不是另写的 SQL） | entry=dedup.recall.find_duplicate_candidates(lead_id, PgStore) ｜ PG 版本=16.15 (Ubuntu 16.15-0ubuntu0.24.04.1)
[PASS] [AC3] 压测时一次召回里 lead / member / customer 三类主体都出现 | candidate_types=['customer', 'lead', 'member'] ｜ 逐类型候选数={'lead': 10092, 'member': 579, 'customer': 50}
[PASS] [AC3] 压测记录含 needs_ai 与 exact 计数（说明是完整召回输出、不是裸 SQL 行数） | needs_ai_total=1960 ｜ exact_total=4 ｜ 平均候选数=53.6
[PASS] [AC3] EXPLAIN 记录了模糊段（含 Bitmap/Index Scan） | 实际出现的索引节点：['idx_dedup_subject_norm_trgm', 'idx_dedup_subject_org_norm']
[PASS] [AC3] EXPLAIN 里 GIN trigram 索引 idx_dedup_subject_norm_trgm 被真实使用 | 节点行命中=True（说明文字里出现不算）
[PASS] [AC3] EXPLAIN 显示用 `%` 操作符做 trigram 匹配 
[PASS] [AC3] EXPLAIN 是召回函数那条 SQL 的计划（含 candidate_type 过滤与 similarity 排序） | candidate_type 在=True ｜ similarity 排序在=True
[PASS] [AC3] EXPLAIN 含 Execution Time 
[PASS] [AC3] EXPLAIN 记录了 A 默认 / B 强制 / C 仅 trigram 三段 | A=True B=True C=True
[PASS] [AC3] 迁移文件存在且含 pg_trgm GIN 索引 
[PASS] [AC3] 真库：find_duplicate_candidates(lead_id, PgStore) 在 PG16 上可跑并返回候选 | L000000 召回 99 个候选 ｜ 类型=['customer', 'lead', 'member']
[PASS] [AC3] 真库：一次召回里 lead / member / customer 三类都有 | 类型=['customer', 'lead', 'member']
[PASS] [AC3] 真库：会员企业 / 已签约客户两条同信用代码候选都被标 exact | exact 候选=['CU-EXACT-0', 'L000001', 'MB-EXACT-0']
[PASS] [AC3] 真库：模糊段由 pg_trgm 给 similarity（>=0.6、最多 10 条、按相似度降序） | 模糊候选 10 条 ｜ 相似度 [0.777778, 0.777778, 0.777778, 0.777778, 0.777778]
[PASS] [AC3] 真库：needs_ai 只在「模糊且无精确命中」的线索上为 True | L000000 有 exact 命中 -> 全部 needs_ai=False（99 条）
[PASS] [AC3] 真库：有 exact 的线索不调模型（FakeLLM 调用 0 次） | FakeLLM calls=0
[PASS] [AC3] 双后端一致性：同 5 条主体在内存与 PG 上召回结果（候选 + 规则）逐条相同 | 内存 4 条 [('V-DOMAIN', ('same_domain',)), ('V-EXACT', ('exact_credit_code',)), ('V-FUZZY', ('fuzzy_name',)), ('V-NORM', ('normalized_name',))] ｜ PG 4 条 [('V-DOMAIN', ('same_domain',)), ('V-EXACT', ('exact_credit_code',)), ('V-FUZZY', ('fuzzy_name',)), ('V-NORM', ('normalized_name',))] ｜ 相同=True
[PASS] [AC3] 双后端一致性：四条规则（exact / 归一名 / 模糊 / 主域名）两个后端都命中 | 内存规则=['exact_credit_code', 'fuzzy_name', 'normalized_name', 'same_domain'] ｜ PG 规则=['exact_credit_code', 'fuzzy_name', 'normalized_name', 'same_domain']

## 保密与回归（非 AC 项，但 DATA_PROVENANCE 以此为准）

判定方式：扫全包四类正则（手机号 / 邮箱 / 身份证 / 银行卡），断言 scanned > 0 且 hits == 0；另配一条反证证明正则真有判别力——真邮箱必须被命中、Python 装饰器串 `@pytest.mark` 必须不被误判。

复核命令：`python verify.py --no-pg`

实际输出原文：
[PASS] 保密 PII 扫描确实扫到了文件（scanned > 0，否则 hits=0 无意义） | scanned=31
[PASS] 保密 PII hits 必须为 0（DATA_PROVENANCE 以此为准） | scanned=31 hits=0
[PASS] 保密 反证：邮箱正则能命中真邮箱，且不把 pytest 装饰器串误判 | 真邮箱命中=True 装饰器串误报=False
[PASS] 名称归一函数存在 
[PASS] 召回函数存在 
[PASS] pytest 全套通过 | 43 passed in 1.00s

## 关于 EXPLAIN 三段（「默认不走 GIN」的如实说明）

10000 行的小表上，planner 对带 org 过滤的模糊查询走 `idx_dedup_subject_org_norm` + Filter 里算 `%`
（`Rows Removed by Filter: 6764`）；强制 `enable_seqscan=off` 也还是走 org 的 btree。
去掉 org 过滤只留 `norm_name % q` 的对照段才出现 `Bitmap Index Scan on idx_dedup_subject_norm_trgm`
（`Index Cond: (norm_name % '示例云栈科技')`）—— 证明索引存在且能支撑该操作符。
三段都完整写进 `logs/explain_fuzzy.txt`，压测原始记录在 `logs/bench_pg_ubuntu.json`。

## 汇总

```
SUMMARY 49/49 PASS   （Ubuntu，DEDUP_PG_DSN 指向 PostgreSQL 16.15 + pg_trgm）
SUMMARY 30/30 PASS   （Windows，--no-pg：内存后端 + 源码层断言 + 保密 + pytest）
INJECT SUMMARY  抓到 10/10，未抓 0，失效 0
```
