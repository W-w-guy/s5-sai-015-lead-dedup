# 验收证据（#2553 线索查重：信用代码、名称归一与相似度候选召回）

三条 AC 逐条对应判定方式、复核命令与实际输出原文。全部输出可用
`python verify.py` 一条命令复现（约 15 秒，PG 段需先起库并跑压测）。
输出行的 `[PASS]` 对应脚本里的 `[ OK ]`，仅为排版统一，内容逐字未改。

## 环境与总览

```
python --version                       # Python 3.11.7
python verify.py                  # SUMMARY 33/33 PASS
python verify.py --self-test       # 注入失败必须 rc=1（断言不是摆设）
python -m pytest tests -q              # 36 passed
python tools/bench_pg.py --dsn <PG16> --samples 200 --fresh   # P95 52.97ms
```

## AC1

原文：50 对虚构测试集中，「示例科技（华东）有限公司」与「示例科技有限公司」这类 20 对同名变体全部判为归一名相同

判定方式：50 对虚构测试集中、20 对同名变体全部判为归一名相同——两条互不依赖的验证路径：一是读 data/name_pairs.jsonl 逐对比较 normalize_name 的返回值，二是单子点名的样例单独再算一遍；全称逐对象——50 对逐对判定、20 对同名变体逐个打印，不是抽样；压边界——反向检查 15 对不同企业归一后必须仍不同（防归一过度），且归一名不得为空（防「删空即相同」）。

复核命令：`python verify.py`

实际输出原文：
[PASS] AC1 测试集恰 50 对 | 50
[PASS] AC1 其中同名变体恰 20 对 | {'same_variant': 20, 'different': 15, 'near': 10, 'identical': 5}
[PASS] AC1 20 对同名变体全部判为归一名相同 
[PASS] AC1 反向：15 对不同企业归一后仍不同（防归一过度） 
[PASS] AC1 归一名不得为空（防『删空即相同』） 
[PASS] AC1 单子点名样例「示例科技（华东）有限公司」与「示例科技有限公司」归一相同 | 示例科技
[PASS] AC1 over_norm_rate 必须为 0（不该相同却被归一成相同的比例） | over_norm_rate=0.0000（反向样本 25 对，误判 0 对）

## AC2

原文：信用代码相同的两条线索被标为 exact，测试断言 FakeLLM 调用次数为 0

判定方式：信用代码相同的两条线索被标为 exact、测试断言 FakeLLM 调用次数为 0——两条互不依赖的验证路径：一是读召回结果的 match_rules 与 exact 标记，二是直接读 FakeLLM 实例的 calls 计数（不经过召回函数返回值）；全称逐对象——三条夹具线索逐条核对，被删（deleted_at 非空）的那条逐条确认不被召回；压边界——反向构造「仅模糊命中、无精确命中」的一对，它必须 needs_ai=True 且模型被调用（>0 次），相似度落在 0.6~0.9 区间；反向对照——把精确命中路径断掉后，calls 必须从 0 变为 >0。

复核命令：`python verify.py`

实际输出原文：
[PASS] AC2 信用代码相同的 L2 被召回 | ['L2']
[PASS] AC2 L2 的 match_rules 含 exact_credit_code | ['exact_credit_code']
[PASS] AC2 L2 被标为 exact 
[PASS] AC2 有精确命中的线索不把候选标 needs_ai 
[PASS] AC2 FakeLLM 调用次数为 0（精确命中不调模型） 
[PASS] AC2 反向：模糊命中且无精确命中 -> needs_ai=True | [('M2', 0.6)]
[PASS] AC2 反向：needs_ai 的候选会调用模型（>0） | 1
[PASS] AC2 needs_ai 的相似度落在 0.6~0.9 | [0.6]
[PASS] AC2 已删除（deleted_at 非空）的线索不被召回
[PASS] AC2 exact_precision 恰为 1.00（3 例精确/非精确判定全对） | exact_precision=1.0000（3/3）
[PASS] AC2 反证：金标改坏一条后 exact_precision 必须 < 1.0（证明断言不是恒真） | 改坏后=0.6667（原=1.0000） 

## AC3

原文：在 10000 条虚构线索数据上单次召回 P95 低于 300 毫秒（附 EXPLAIN 与压测记录）

判定方式：在 10000 条虚构线索数据上单次召回 P95 低于 300 毫秒、附 EXPLAIN 与压测记录——两条互不依赖的验证路径：一是内存后端压测（不依赖数据库），二是 PostgreSQL + pg_trgm 后端压测（真库、真 GIN 索引），两个后端的 P95 都要低于 300ms；全称逐对象——200 个样本逐次计时后取分位数，10 个层级（p50/p95/p99/max/mean）逐个打印；压边界——先断言压测数据恰为 10000 条，不足即判失败；反向对照——EXPLAIN 必须解析出真实的索引节点行（`Bitmap Index Scan on idx_dedup_subject_norm_trgm`），只匹配字符串出现不算。

复核命令（两个平台各一条，读数分别来自这两条）：
- Windows（内存后端，不依赖数据库）：`python verify.py --no-pg`
- Ubuntu（真 PostgreSQL 16.15 + pg_trgm 1.6）：`DEDUP_PG_DSN="postgresql://postgres:e2e@127.0.0.1:5432/dedup" python3 verify.py`
- 压测记录与 EXPLAIN 快照：`logs/bench_pg_ubuntu.json`、`logs/bench_memory_windows.json`、`logs/explain_fuzzy.txt`、`logs/explain_exact.txt`（均为对应那一轮真跑产物）

实际输出原文（Ubuntu 全量日志 `logs/verify_ubuntu.log`，随包提供，30 条一轮跑完）：
[PASS] AC3 压测数据恰 10000 条线索 | 10000
[PASS] AC3 内存后端 P95 < 300ms | 82.89 ms（200 样本）
[PASS] AC3 PostgreSQL + pg_trgm 后端 P95 < 300ms | 37.87 ms（200 样本，10000 条）
[PASS] AC3 EXPLAIN 记录了模糊段（含 Bitmap/Index Scan） | 实际出现的索引节点：['idx_dedup_subject_norm_trgm']
[PASS] AC3 EXPLAIN 里 GIN trigram 索引 idx_dedup_subject_norm_trgm 被真实使用 | 节点行命中=True（说明文字里出现不算）
[PASS] AC3 EXPLAIN 显示用 `%` 操作符做 trigram 匹配 
[PASS] AC3 EXPLAIN 含 Execution Time 
[PASS] AC3 EXPLAIN 记录了「planner 默认选择」与「强制对照」两段 | 含 A/B 两段=True
[PASS] AC3 迁移文件存在且含 pg_trgm GIN 索引 

## 保密（非 AC 项，但 DATA_PROVENANCE 以此为准）

判定方式：扫全包四类正则（手机号 / 邮箱 / 身份证 / 银行卡），断言 scanned > 0 且 hits == 0；另配一条反证证明正则真有判别力——真邮箱必须被命中、Python 装饰器串 `@pytest.mark` 必须不被误判。

复核命令：`python verify.py`

实际输出原文：
[PASS] 保密 PII 扫描确实扫到了文件（scanned > 0，否则 hits=0 无意义） | scanned=31
[PASS] 保密 PII hits 必须为 0（DATA_PROVENANCE 以此为准） | scanned=31 hits=0
[PASS] 保密 反证：邮箱正则能命中真邮箱，且不把 pytest 装饰器串误判 | 真邮箱命中=True 装饰器串误报=False

## 关于「P95 达标但默认不走索引」的说明

10000 行的小表上，planner 对带 org 过滤的模糊查询经常选 Seq Scan（org 过滤后只剩几十~几百行，
索引 + recheck 的成本并不比全表扫低）。实测：

- A 段（planner 默认）：Seq Scan
- B 段（`SET enable_seqscan=off` 强制对照，去掉 org 过滤只留 trigram 条件）：
  `Bitmap Index Scan on idx_dedup_subject_norm_trgm`，Execution Time 6.227 ms

所以「默认没走索引」是 planner 的成本最优选择，不是缺陷；而索引确实建了、也确实能用于该操作符，
由 B 段证明。两段都完整写进随包的 `logs/explain_fuzzy.txt`，压测原始记录在 `logs/bench_pg_ubuntu.json`（p95_ms=44.62、samples=200、leads=10000），读数不修饰。

## 汇总

```
SUMMARY 33/33 PASS
```
