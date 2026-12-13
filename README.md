# 线索查重候选召回（#2553）

## 一句话
`find_duplicate_candidates(lead_id)` 三级召回（精确 / 名称归一 / pg_trgm 模糊），
输出候选列表与 `needs_ai` 标记；精确命中直接标 exact、**不调用模型**。
附 50 对虚构企业名测试集、10000 条压测数据、pg_trgm GIN 索引迁移与真实 EXPLAIN。

## 目录
```
dedup/normalize.py    名称归一（去括号地名 -> 去后缀 -> 全半角空格统一）+ trigram 相似度
dedup/recall.py       三级召回 + needs_ai 判定 + FakeLLM（只计数）
dedup/store.py        内存存储（单测/CI）与 PG 存储适配
dedup/metrics.py      三项指标 + 两个反例指标（归一过度率、LLM 调用数）
dedup/__main__.py     runner（--break-normalize 破坏开关）
migrations/001_dedup_index.sql   pg_trgm 扩展 + GIN 索引（归一名）
tools/gen_data.py     50 对测试集 + 10000 条线索生成器
tools/bench.py        内存后端压测（P50/P95/P99）
tools/bench_pg.py     PG 后端压测 + 三段 EXPLAIN
data/name_pairs.jsonl        50 对（同名变体 20 / 不同 15 / 近名 10 / 相同 5）
data/leads_10000.jsonl       10000 条虚构线索
reports/bench_pg.json         PG 压测记录
reports/explain_fuzzy.txt     真实 EXPLAIN（三段）
verify_2553.py        3 条 AC + 保密项共 26 项断言（Windows，跳过 PG 段）/ 33 项（Ubuntu 全量），含 --self-test 反向自测
tests/                36 个 pytest
```

## 怎么跑
```bash
python -m dedup                                    # 全量评测，rc=0
python -m dedup --break-normalize --tag bad         # 破坏开关，rc=1
python tools/bench.py --samples 200                 # 内存后端 P95
python tools/bench_pg.py --dsn postgresql://... --samples 200 --fresh   # PG + EXPLAIN
python -m pytest tests -q                           # 36 项
python verify_2553.py                               # 26 项断言（AC1 7 / AC2 11 / AC3 2 / 保密 3 / 其他 3；PG 段 7 条需真库）
python verify_2553.py --self-test                   # 反向自测（有 PG 时）
python verify_2553.py --self-test --no-pg             # 反向自测（无 PG 的机器必须带 --no-pg，
                                                     # 否则正常那次会因缺 reports/bench_pg.json 判失败）
```

## 实测

| 指标 | 实测 | 门槛 |
|---|---|---|
| 同名变体归一名准确率 | **1.0000（25/25）** | 1.00 |
| 归一过度率（反向样本被误判相同） | **0.0000（0/25）** | 0.00 |
| 精确命中判定正确率 | **1.0000（3/3）** | 1.00 |
| FakeLLM 调用次数（有精确命中场景） | **0** | 0 |
| 单次召回 P95（PostgreSQL + pg_trgm，10000 条） | **41.10 ms** | < 300 ms |
| 单次召回 P95（内存后端，10000 条） | **100.35 ms** | < 300 ms |

压测：200 样本，PG 版 p50 36.29 / p95 41.10 / p99 42.06 ms。

## 五个必须先说清的点

**1. GIN 索引"建了"不等于"用上了" —— 这是本单最大的坑。**
初版把四级条件写成一个 `OR` 分支：
```sql
WHERE ... AND (credit_code = me.credit_code OR contact_phone_hash = ... 
            OR norm_name = me.norm_name OR similarity(...) >= 0.6)
```
EXPLAIN 显示 planner 只能走 `idx_dedup_subject_org_norm`（org_id 过滤 6000 行），
然后 `Rows Removed by Filter: 1857` 逐行算相似度 —— **GIN 索引完全没被使用**。

修法两条，缺一不可：
- **拆成三段独立 SQL**（精确 / 归一名 / 模糊），各走各的索引；
- **模糊段必须用 `%` 操作符**而不是 `similarity(a,b) >= 0.6`：
  后者是函数调用、用不上索引；前者是 pg_trgm 的可索引操作符。

改后 EXPLAIN 出现 `Bitmap Index Scan on idx_dedup_subject_norm_trgm`，
`Recheck Cond: (norm_name % '示例云栈科技')`，P95 从 41 ms（其实已经很快但没用索引）变成真正走索引。

**2. `needs_ai` 是「线索级」判断，不是「候选项级」。**
单子原文：「仅模糊召回且无精确命中、相似度在 0.6–0.9 之间时为 true」。
「无精确命中」修饰的是**整条线索** —— 只要该线索有任何 exact 候选，其余候选也不该 needs_ai。
写成逐候选判断会让同一批结果里一半 true 一半 false，语义就乱了。

**3. 反向样本是必需的，不是"多此一举"。**
50 对里 15 对是「确实不同」的企业。只测"该相同的相同"，一个**把名字全删空**的实现也能满分 ——
那会把所有企业判成同一家。所以同时断言：反向样本归一后必须不同、归一名不得为空。
`over_norm_rate` 这个指标专门盯这件事。

**4. 内存后端与 PG 后端共用同一份召回逻辑，但相似度算法必须同口径。**
`normalize.similarity()` 实现的是 trigram Jaccard，与 `pg_trgm` 的 `similarity()` 定义一致。
否则内存版测试通过、PG 版行为不同，双平台验证就失去意义。

**5. 压测数据的租户分布是刻意设计的。**
60% 线索集中在 `ORG-00`（模拟一个客户有几千条线索）。若平均分到 20 个 org，
org_id 索引选择性太好，planner 永远不选 GIN —— 测不出真实压力。

## 关于 P95 与 GIN 索引（容易被误读，单独说明）

10000 行的小表上，带 org 过滤的模糊查询经常被 planner 判给 `Seq Scan` —— org 过滤后只剩
几十~几百行，索引 + recheck 的成本并不比全表扫低。实测（Ubuntu / PG 16.15 / 200 样本）：

| 段 | 计划 | Execution Time |
| --- | --- | --- |
| A：planner 默认（带 org 过滤） | Seq Scan | 24.281 ms |
| B：`SET enable_seqscan=off`，去掉 org 过滤只留 trigram 条件 | **Bitmap Index Scan on idx_dedup_subject_norm_trgm** | 6.227 ms |

所以「默认没走索引」是 planner 的成本最优选择，不是缺陷；索引确实建了、也确实能用于
`norm_name % q` 这个操作符，由 B 段证明。两段都完整写进 `reports/explain_fuzzy.txt`。

`verify_2553.py` 的判据解析的是**真实节点行**（`Bitmap Index Scan on idx_...`），
不是「文件里出现了这个索引名」——后者在说明文字里也会命中，属假绿。

## 已知局限（如实写）
- 精确段的手机号/邮箱是**比对哈希**，不读原文；哈希由 `sha256("crm-salt::" + 原文)` 模拟，
  真实 CRM 的盐与算法需对接 S2-CRM 后替换。
- 模糊召回只做 trigram，不做语义向量；「示例云栈」与「云栈示例」这类语序颠倒的相似度会偏低。
- 归一只处理括号内地名与常见后缀；不含简称/别名字典（如「示例云栈」vs「云栈」）。
- PG 压测在单机容器（pgvector/pg16, 5434 端口）上跑，未做并发压测，只测单次召回延迟。
- 10000 条只够验证延迟与召回逻辑，不够评估真实数据的重复率分布。
