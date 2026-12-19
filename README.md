# 线索查重候选召回（#2553）

## 一句话
`find_duplicate_candidates(lead_id, store)` 三级召回（精确 / 名称归一 / pg_trgm 模糊）+ 官网主域名召回，
输出候选列表与 `needs_ai` 标记；精确命中直接标 exact、**不调用模型**。
附 50 对虚构企业名测试集、10000 条压测线索（另加 501 会员企业 + 401 已签约客户）、
pg_trgm GIN 索引迁移，以及「召回真的跑在 PostgreSQL 16 上」的证据链。

## 2026-12-19 返工说明（买家退回意见）
买家指出：`PgStore` 只有 `connect()`，`find_duplicate_candidates` 只能吃 `MemoryStore`，
模糊相似度是 Python 里逐行算的；`tools/bench_pg.py` 的 `find_pg` 是另写的三段 SQL
（不输出 match_rules / needs_ai，不含官网主域名召回，只导入了线索一类），所以那个 P95
测的不是交付的召回函数。核对属实，本次只改召回下推与压测，其余交付物未动：

| 处 | 改前 | 改后 |
| --- | --- | --- |
| `dedup/store.py` | `PgStore` 只有 `connect()` | 新增 `get_lead / recall / count_targets / explain / explain_index_proof`；四条模块级 SQL 常量 `SQL_EXACT / SQL_NORM / SQL_FUZZY / SQL_DOMAIN` 就是召回执行的语句；连接时 `SET pg_trgm.similarity_threshold = 0.6` |
| 模糊段 | Python `normalize.similarity()` 逐行算 | **PostgreSQL pg_trgm**：`norm_name % :q`（可索引操作符，走 GIN）+ `similarity()` 排序 + `LIMIT 10` |
| `dedup/recall.py` | 自己在 Python 里遍历 `iter_targets` | 统一走 `store.recall(me)`（内存版 Python / PG 版 SQL），取前 10、needs_ai、排序、调模型这一段与存储无关 |
| 召回范围 | 压测只导入了线索一类 | SQL 写 `candidate_type IN ('lead','member','customer')`，同一张 `dedup_subject` 表、同一份 GIN 索引覆盖三类；压测数据 10000 线索 + 501 会员 + 401 客户 |
| `tools/bench_pg.py` | 另写 `find_pg` 三段 SQL | 计时只压 `find_duplicate_candidates(lead_id, PgStore(dsn))`；EXPLAIN 走 `PgStore.explain()`，跑的就是那几个 SQL 常量 |
| 断言 | 33 条（Win 26） | **49 条**（Win 30）：新增源码层 4、压测记录 4、EXPLAIN 3、真库 8（含双后端一致性 2） |
| 注入 | 7 条 | 10 条（新增 I08 PgStore 失去 recall / I09 退回 similarity() 比较 / I10 只覆盖线索一类） |

## 目录
```
dedup/normalize.py    名称归一（去括号地名 -> 去后缀 -> 全半角空格统一）+ trigram 相似度（内存版用）
dedup/recall.py       find_duplicate_candidates：取 store.recall(me) -> 前 10 -> needs_ai -> 排序 -> 调模型
dedup/store.py        MemoryStore（单测/CI）+ PgStore（召回 SQL 下推：SQL_EXACT/SQL_NORM/SQL_FUZZY/SQL_DOMAIN）
dedup/metrics.py      三项指标 + 两个反例指标（归一过度率、LLM 调用数）
dedup/__main__.py     runner（--break-normalize 破坏开关）
migrations/001_dedup_index.sql   pg_trgm 扩展 + GIN 索引（归一名）
tools/gen_data.py     50 对测试集 + 10000 条线索生成器
tools/bench.py        内存后端压测（P50/P95/P99）
tools/bench_pg.py     PG 压测（压的是 find_duplicate_candidates）+ 四段 EXPLAIN
tools/inject.py       10 处缺陷注入自测
data/name_pairs.jsonl        50 对（同名变体 20 / 不同 15 / 近名 10 / 相同 5）
data/leads_10000.jsonl       10000 条虚构线索
logs/                        随包运行记录快照（见 logs/README.md）
verify.py        49 条断言（Ubuntu 全量）/ 30 条（Windows --no-pg），含 --self-test 反向自测
tests/           pytest 43 条（Ubuntu 带 DSN）/ 42 passed + 1 skipped（Windows 无 DSN）
```

## 怎么跑
```bash
python -m dedup                                    # 全量评测，rc=0
python -m dedup --break-normalize --tag bad         # 破坏开关，rc=1
python tools/bench.py --samples 200                 # 内存后端 P95
python tools/bench_pg.py --dsn postgresql://... --samples 200 --fresh   # PG 压测 + EXPLAIN
python -m pytest tests -q                           # 42 passed + 1 skipped（Windows）/ 43 passed（带 DSN）
python verify.py --no-pg                           # 30 条断言（跳过真库段）
DEDUP_PG_DSN=postgresql://... python3 verify.py     # 49 条断言（真库全量）
python tools/inject.py                             # 10 处注入必须全部变红
```

## 实测（Ubuntu 24.04 / Python 3.12.3 / PostgreSQL 16.15 / pg_trgm）

| 指标 | 实测 | 门槛 |
|---|---|---|
| 同名变体归一名准确率 | **1.0000（25/25）** | 1.00 |
| 归一过度率（反向样本被误判相同） | **0.0000（0/25）** | 0.00 |
| 精确命中判定正确率 | **1.0000（3/3）** | 1.00 |
| FakeLLM 调用次数（有精确命中场景） | **0** | 0 |
| 单次召回 P95（PostgreSQL 16 + pg_trgm，10000 线索 + 501 会员 + 401 客户） | **47.00 ms** | < 300 ms |
| 单次召回 P95（内存后端，10000 条） | **85.80 ms**（Windows：105.84 ms） | < 300 ms |

压测（`logs/bench_pg_ubuntu.json`）：200 样本，p50 35.49 / p95 47.00 / p99 52.60 / mean 29.84 ms，
平均每次召回 53.6 个候选，逐类型 lead 10092 / member 579 / customer 50，
needs_ai 共 1960 次、exact 共 4 次（都是完整召回输出，不是裸 SQL 行数）。

## 五个必须先说清的点

**1. 召回是 SQL 下推，不是 Python 逐行算；而且必须拆成四条 SQL。**
`find_duplicate_candidates` 只调 `store.recall(me)`。PG 版 `PgStore.recall` 依次执行
`SQL_EXACT`（信用代码 / 电话哈希 / 邮箱哈希）、`SQL_NORM`（归一名相等）、`SQL_FUZZY`（pg_trgm `%` + similarity 排序取前 10）、
`SQL_DOMAIN`（官网主域名相同）四条语句，再在 Python 里合并规则、打 needs_ai、排序、按需调模型。
为什么不能合成一个 `OR`：合在一起 planner 只能用 `org_id` 的 btree（实测 `Rows Removed by Filter: 1857`），
GIN trigram 索引永远用不上；为什么模糊段必须用 `%` 而不是 `similarity(a,b) >= 0.6`：
后者是函数调用，走不了 GIN。

**2. EXPLAIN 的三段（`logs/explain_fuzzy.txt`）要分开读。**
- A = planner 默认（带 org 过滤，就是召回真正执行的那条 `SQL_FUZZY`）：10000 行小表上走 `Bitmap Index Scan on idx_dedup_subject_org_norm` + Filter 里算 `%`，`Rows Removed by Filter: 6764`；
- B = 同一条 SQL 加 `SET enable_seqscan=off`：仍然走 org 的 btree（成本更低），**不是** GIN；
- C = `SQL_FUZZY_INDEX_PROOF`（去掉 org 过滤只留 `norm_name % q`）：`Bitmap Index Scan on idx_dedup_subject_norm_trgm`，`Index Cond: (norm_name % '示例云栈科技')` —— 证明索引存在且能支撑该操作符。

所以「默认没走 GIN」是 planner 的成本最优选择，索引可用性由 C 段证明；三段都原样写进 `logs/explain_fuzzy.txt`，
`verify.py` 的判据解析的是**真实节点行**（`Bitmap Index Scan on idx_...`），不是查字符串出现。

**3. `needs_ai` 是「线索级」判断，不是「候选项级」。**
单子原文：「仅模糊召回且无精确命中、相似度在 0.6–0.9 之间时为 true」。
只要该线索有任何 exact 候选，其余候选也不该 needs_ai（真库实测：L000000 有 exact 命中 -> 99 条候选全部 needs_ai=False，FakeLLM 调用 0 次）。

**4. 反向样本是必需的。**
50 对里 15 对「确实不同」+ 10 对「近名不同主体」，只测「该相同的相同」，把名字全删空的实现也能满分。

**5. 两个后端同口径，由断言锁住。**
`MemoryStore.recall` 用 `normalize.similarity()`（trigram Jaccard，与 pg_trgm 同定义）逐行算；
`PgStore.recall` 用 pg_trgm。`verify.py` 的「双后端一致性」两条断言把同 5 条主体分别灌进内存与 PG，
断言候选集合 + match_rules 逐条相同，且四条规则（exact / 归一名 / 模糊 / 主域名）两个后端都命中。

## 已知局限（如实写）
- 精确段的手机号/邮箱是**比对哈希**，不读原文；哈希由 `sha256("crm-salt::" + 原文)` 模拟，
  真实 CRM 的盐与算法需对接 S2-CRM 后替换。
- 模糊召回只做 trigram，不做语义向量；「示例云栈」与「云栈示例」这类语序颠倒的相似度会偏低。
- 归一只处理括号内地名与常见后缀；不含简称/别名字典（如「示例云栈」vs「云栈」）。
- PG 压测在单机 Ubuntu 虚拟机（PostgreSQL 16.15，127.0.0.1:5432/dedup）上跑，单连接串行、未做并发压测，只测单次召回延迟。
- `SQL_DOMAIN` 用 `position(:dom in lower(website)) > 0` 先把候选缩到「含该域名」的行，再用 lateral 做规范化后比对；
  域名列未单独建索引，可作为后续优化。
- 10000 条只够验证延迟与召回逻辑，不够评估真实数据的重复率分布。
