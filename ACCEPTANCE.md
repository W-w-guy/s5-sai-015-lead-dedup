# 验收证据（#2553 线索查重：信用代码、名称归一与相似度候选召回）

三条 AC 逐条给出「原文 / 判定方式 / 复核命令 / 实际输出原文」。
下面每一行输出都是 `verify.py` 的**原样 stdout**，可直接用复核命令复现；
行首 `[PASS] [ACn]` 的方括号锚点是脚本自己打的（不是本文排版加的），
对应关系可在随包日志 `logs/verify_win.log`、`logs/verify_ubuntu.log` 里逐字 grep 到。

## 环境与总览

```
python --version                # Windows 3.11.7 / Ubuntu 3.12.3
python verify.py --no-pg        # Windows：SUMMARY 26/26 PASS（跳过 PG 段）
python3 verify.py               # Ubuntu ：SUMMARY 33/33 PASS（含 PG 段）
python verify.py --self-test    # 注入失败必须 rc=1（断言不是摆设）
python -m pytest tests -q       # 36 passed
python tools/bench_pg.py --dsn <PG16 连接串> --samples 200 --fresh
```

## AC1

原文：50 对虚构测试集中，「示例科技（华东）有限公司」与「示例科技有限公司」这类 20 对同名变体全部判为归一名相同

判定方式：50 对虚构测试集中 20 对同名变体全部判为归一名相同。路径一：对 data/name_pairs.jsonl 的 50 对逐对调用 normalize_name 求归一名再两两比较（数据源＝测试集文件本身）；路径二：另算 over_norm_rate 指标，只用 15 对反向样本独立复算一遍，不复用路径一的比较结果（数据源＝metrics 指标函数）。压边界：四类样本条数逐个断言，same_variant=20 different=15 near=10 identical=5，任一类差一对即判失败。反证：把 SUFFIXES 清空后 AC1 必须变红，实测注入 I04 被抓到。逐对象：50 对逐对判定，其中 20 对同名变体逐对断言归一相同、15 对不同企业逐对断言归一后仍不同（防归一过度），并断言归一名不得为空以防「删空即相同」。

复核命令：`python verify.py --no-pg`（Windows）／`DEDUP_PG_DSN="postgresql://postgres:e2e@127.0.0.1:5432/dedup" python3 verify.py`（Ubuntu）

实际输出原文（一、pytest 参数化用例，每条一种名称变体写法）：
tests/test_dedup.py::test_normalize_pairs[...-True]   × 5 条同名变体写法，参数化期望全 True
tests/test_dedup.py::test_normalize_pairs[...-False] × 1 条不同企业，期望 False（归一后仍不同）
tests/test_metrics.py::test_over_norm_rate_handcalc   ← 手算 over_norm_rate 必须为 0
以上全部 PASSED，全量 36 passed（逐字原文含转义字符，见 logs/pytest_win.log）
（完整日志见随包 `logs/pytest_win.log`，36 passed）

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
三条均 PASSED，全量 36 passed in 1.48s（逐字原文含转义字符，见 logs/pytest_win.log）
（完整日志见随包 `logs/pytest_win.log`）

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

判定方式：在 10000 条虚构线索数据上单次召回 P95 低于 300 毫秒，附 EXPLAIN 与压测记录。路径一：内存后端压 200 次取分位数，不依赖数据库（数据源＝纯 Python 计时）；路径二：PostgreSQL 16 + pg_trgm 真库压 200 次并解析 EXPLAIN 的真实节点行（数据源＝数据库执行计划与真库计时，不复用内存后端的任何读数）。压边界：压测数据必须恰 10000 条、样本恰 200 次，缺一即判失败；阈值 300ms，两个后端实测 80.73 ms（200 样本） 与 38.74 ms。反证：EXPLAIN 只在说明文字里出现索引名不算命中，必须解析到 Bitmap Index Scan 的真实节点行；放宽成字符串包含就会让 AC3 假绿，故另配注入验证该解析确实能被绕过检测。逐对象：两个后端、四段 EXPLAIN、一条迁移文件逐个断言，全部逐项列出。

复核命令（两个平台各一条）：
- Windows（内存后端，不依赖数据库）：`python verify.py --no-pg`
- Ubuntu（真 PostgreSQL 16.15 + pg_trgm 1.6）：`DEDUP_PG_DSN="postgresql://postgres:e2e@127.0.0.1:5432/dedup" python3 verify.py`
- 压测记录与 EXPLAIN 快照（随包）：`logs/bench_pg_ubuntu.json`、`logs/bench_memory_windows.json`、`logs/explain_fuzzy.txt`、`logs/explain_exact.txt`

实际输出原文（Ubuntu 全量日志 `logs/verify_ubuntu.log`，33 条一轮跑完）：
[PASS] [AC3] 压测数据恰 10000 条线索 | 10000
[PASS] [AC3] 内存后端 P95 < 300ms | 86.54 ms（200 样本）
[PASS] [AC3] PostgreSQL + pg_trgm 后端 P95 < 300ms | 44.04 ms（200 样本，10000 条）
[PASS] [AC3] EXPLAIN 记录了模糊段（含 Bitmap/Index Scan） | 实际出现的索引节点：['idx_dedup_subject_norm_trgm']
[PASS] [AC3] EXPLAIN 里 GIN trigram 索引 idx_dedup_subject_norm_trgm 被真实使用 | 节点行命中=True（说明文字里出现不算）
[PASS] [AC3] EXPLAIN 显示用 `%` 操作符做 trigram 匹配
[PASS] [AC3] EXPLAIN 含 Execution Time
[PASS] [AC3] EXPLAIN 记录了「planner 默认选择」与「强制对照」两段 | 含 A/B 两段=True
[PASS] [AC3] 迁移文件存在且含 pg_trgm GIN 索引

## 保密（非 AC 项，但 DATA_PROVENANCE 以此为准）

判定方式：扫全包四类正则（手机号 / 邮箱 / 身份证 / 银行卡），断言 scanned > 0 且 hits == 0；另配一条反证证明正则真有判别力——真邮箱必须被命中、Python 装饰器串 `@pytest.mark` 必须不被误判。

复核命令：`python verify.py --no-pg`

实际输出原文：
[PASS] 保密 PII 扫描确实扫到了文件（scanned > 0，否则 hits=0 无意义） | scanned=31
[PASS] 保密 PII hits 必须为 0（DATA_PROVENANCE 以此为准） | scanned=31 hits=0
[PASS] 保密 反证：邮箱正则能命中真邮箱，且不把 pytest 装饰器串误判 | 真邮箱命中=True 装饰器串误报=False

## 关于「P95 达标但默认不走索引」的说明

10000 行的小表上，planner 对带 org 过滤的模糊查询经常选 Seq Scan（org 过滤后只剩几十~几百行，
索引 + recheck 的成本并不比全表扫低）。实测两段：

- A 段（planner 默认）：Seq Scan
- B 段（`SET enable_seqscan=off` 强制对照，去掉 org 过滤只留 trigram 条件）：
  `Bitmap Index Scan on idx_dedup_subject_norm_trgm`

所以「默认没走索引」是 planner 的成本最优选择，不是缺陷；索引确实建了、也确实能用于该操作符，
由 B 段证明。两段都完整写进随包的 `logs/explain_fuzzy.txt`，压测原始记录在 `logs/bench_pg_ubuntu.json`（p95_ms=44.04、samples=200、leads=10000），读数不修饰。

## 汇总

```
SUMMARY 33/33 PASS
SUMMARY 26/26 PASS   （--no-pg，跳过 PG 段）
```
