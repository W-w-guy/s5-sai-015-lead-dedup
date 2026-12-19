# logs/ 说明

本目录是**随包提供的运行记录快照**，供买家核对 ACCEPTANCE.md 里引用的每一行读数。
`reports/` 是每次运行都会重写的产物目录（不进 zip、不进 SHA256SUMS），
所以把最终那一轮的产物复制一份到这里固化下来。

| 文件 | 来源 | 对应 AC |
| --- | --- | --- |
| `verify_win.log` | Windows 11 / Python 3.11.7，`python verify.py --no-pg` 原样输出（30 条，跳过真库段） | AC1 AC2 AC3（源码层） 保密 |
| `verify_ubuntu.log` | Ubuntu 24.04 / Python 3.12.3 + PostgreSQL 16.15 + pg_trgm，`DEDUP_PG_DSN=... python3 verify.py` 原样输出（49 条） | AC1 AC2 AC3 保密 |
| `bench_pg_ubuntu.json` | 与 `verify_ubuntu.log` 同一轮真跑产物（200 样本 / 10000 条线索 + 501 会员企业 + 401 已签约客户，pg_trgm GIN；压的是交付的 `find_duplicate_candidates(lead_id, PgStore)`） | AC3 |
| `bench_memory_windows.json` | 与 `verify_win.log` 同一轮真跑产物（内存后端，不依赖数据库） | AC3 |
| `explain_fuzzy.txt` | 与 `bench_pg_ubuntu.json` 同一轮：模糊召回的三段 EXPLAIN（A planner 默认 / B 强制不走 seqscan / C 仅 trigram 条件） | AC3 |
| `explain_exact.txt` | 同一轮：精确段（SQL_EXACT）、归一名段（SQL_NORM）、官网主域名段（SQL_DOMAIN）的 EXPLAIN | AC3 |
| `pytest_win.log` | Windows：`python -m pytest tests -q --no-header -p no:cacheprovider -o addopts=` | AC1 AC2 回归 |
| `pytest_ubuntu.log` | Ubuntu（带 DEDUP_PG_DSN）：同一条命令，含真库用例 1 条 | AC1 AC2 AC3 回归 |

两份 verify 日志都是该次运行的**原样 stdout**，未做任何数字修饰；P95 是计时指标，
同一份代码连跑两次会有几毫秒差（见 CROSS_PLATFORM.md「读数会随机器负载波动」）。

## 2026-12-19 返工（买家退回意见：召回没有用上 PostgreSQL）

退回原文核对属实：上一版 `PgStore` 只有 `connect()`，没有 `get_lead` / `recall`，
`find_duplicate_candidates` 只能吃 `MemoryStore`，模糊相似度是 Python 里逐行算的；
`tools/bench_pg.py` 的 `find_pg` 另写了三段 SQL（不输出 match_rules / needs_ai、不含主域名召回、
只导入了线索一类），所以那个 P95 测的不是交付的召回函数。

本次改动（只动召回下推与压测，其余交付物未改）：

1. `dedup/store.py`：`PgStore` 新增 `get_lead()` / `recall(me)` / `count_targets()` /
   `explain()` / `explain_index_proof()`；四条模块级 SQL 常量（`SQL_EXACT` / `SQL_NORM` /
   `SQL_FUZZY` / `SQL_DOMAIN`）就是召回真正执行的语句；模糊段用 `norm_name % :q`
   （pg_trgm 可索引操作符，走 `idx_dedup_subject_norm_trgm` GIN）+ `similarity()` 排序取前 10；
   连接时 `SET pg_trgm.similarity_threshold = 0.6`。召回 SQL 不按 `candidate_type` 过滤，
   而是 `candidate_type IN ('lead','member','customer')` —— 三类主体都被同一份索引覆盖。
2. `dedup/recall.py`：`find_duplicate_candidates` 不再自己扫描，统一走 `store.recall(me)`；
   两个后端（内存 / PG）共用同一段「取前 10 → 打 needs_ai → 排序 → 需要时调模型」。
3. `tools/bench_pg.py`：计时只压 `find_duplicate_candidates(lead_id, PgStore(dsn))`；
   EXPLAIN 走 `PgStore.explain()`，跑的就是上面那几个 SQL 常量；导入 10902 条主体
   （线索 10000 + 会员企业 501 + 已签约客户 401），三类都以不同命中路径出现。
4. `verify.py`：断言 33 → 49 条。新增 16 条，分四组：
   · 源码层 4 条（不需要数据库，两个平台都跑）：PgStore 有 recall 等方法、模糊 SQL 用 `%`+similarity+前 10、
     recall.py 走 store.recall 且不残留 `N.similarity(`、SQL 覆盖三类主体；
   · 压测记录 4 条：P95 < 300ms、entry 是交付的召回函数、三类主体都出现、记录含 needs_ai/exact 计数；
   · EXPLAIN 3 条（原有 4 条之外新增）：是召回函数那条 SQL 的计划（含 candidate_type 过滤与 similarity 排序）、
     A/B/C 三段齐；
   · 真库 8 条（有 DEDUP_PG_DSN 时才跑）：PG16 上可跑并返回候选、三类主体齐、跨类型 exact（CU-EXACT-0 / MB-EXACT-0）、
     模糊段 pg_trgm similarity ≥0.6 最多 10 条按降序、needs_ai 口径、FakeLLM 0 次、
     双后端一致性两条（同 5 条主体在内存与 PG 上召回结果逐条相同、四条规则两个后端都命中）。
5. `tests/test_dedup.py`：新增 7 条（PgStore API 存在、SQL 用 `%` 不用函数比较、SQL 覆盖三类、
   召回走 store.recall、recall.py 不残留 Python 相似度循环、bench_pg 导入三类、
   真库用例 1 条 skipif(DEDUP_PG_DSN)）。Windows 侧 42 passed + 1 skipped，Ubuntu 侧 43 passed。
6. `tools/inject.py`：注入 7 → 10 条（新增 I08 PgStore 失去 recall、I09 模糊段退回 similarity() 比较、
   I10 召回 SQL 只覆盖线索一类），10/10 全抓到。
