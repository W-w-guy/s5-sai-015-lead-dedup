# logs/ 说明

本目录是**随包提供的运行记录快照**，供买家核对 ACCEPTANCE.md 里引用的每一行读数。
`reports/` 是每次运行都会重写的产物目录（不进 zip、不进 SHA256SUMS），
所以把最终那一轮的产物复制一份到这里固化下来。

| 文件 | 来源 | 对应 AC |
| --- | --- | --- |
| `windows_verify.log` | Windows 11 / Python 3.11.7，`python verify.py --no-pg` 原样输出（26 条） | AC1 AC2 保密 |
| `ubuntu_verify.log` | Ubuntu 24.04 / Python 3.12.3 + PostgreSQL 16.15，`DEDUP_PG_DSN=... python3 verify.py` 原样输出（33 条） | AC1 AC2 AC3 保密 |
| `bench_pg_ubuntu.json` | 与 `ubuntu_verify.log` 同一轮真跑产物（200 样本 / 10000 条 / pg_trgm GIN） | AC3 |
| `bench_memory_windows.json` | 与 `windows_verify.log` 同一轮真跑产物（内存后端，不依赖数据库） | AC3 |
| `explain_fuzzy.txt` | 与 `bench_pg_ubuntu.json` 同一轮：模糊召回的两段 EXPLAIN（planner 默认 + 强制走索引） | AC3 |
| `explain_exact.txt` | 同一轮：精确召回的 EXPLAIN | AC3 |

两份日志都是该次运行的**原样 stdout**，未做任何数字修饰；P95 是计时指标，
同一份代码连跑两次会有几毫秒差（见 CROSS_PLATFORM.md「读数会随机器负载波动」）。
