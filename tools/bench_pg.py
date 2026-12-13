# -*- coding: utf-8 -*-
"""PG 版压测：真 pg_trgm + GIN 索引，输出 EXPLAIN 与 P95。

AC3 要的是「10000 条上单次召回 P95 < 300ms，附 EXPLAIN 与压测记录」。
只有真库才有执行计划，所以这个脚本必须在有 PostgreSQL 的机器上跑。

    python tools/bench_pg.py --dsn postgresql://postgres:e2e@127.0.0.1:5433/dedup --samples 200

产出：
    reports/bench_pg.json      压测记录
    reports/explain_fuzzy.txt  模糊召回的真实执行计划
    reports/explain_exact.txt  精确匹配的执行计划
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import statistics
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from dedup import normalize as N


def conn(dsn):
    import urllib.parse
    import pg8000.native as pn
    u = urllib.parse.urlparse(dsn)
    return pn.Connection(user=u.username or "postgres", password=u.password or "",
                         host=u.hostname or "127.0.0.1", port=u.port or 5432,
                         database=(u.path or "/postgres").lstrip("/"))


def hmac(v):
    return hashlib.sha256(("crm-salt::" + v).encode()).hexdigest()[:32]


def load_leads(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def strip_sql_comments(sql: str) -> str:
    """逐行剥离 `--` 行注释，再交给按 `;` 切分。

    ★ 不能按"整段是否以 -- 开头"来过滤：SQL 文件里注释与语句混在同一段，
      那样写会把 CREATE EXTENSION 和 CREATE TABLE 一起跳过（实测踩过：
      pg_trgm 没装、表没建，后续 5 个索引全部 42P01）。
    """
    out = []
    for line in sql.splitlines():
        i = line.find("--")
        if i >= 0:
            line = line[:i]
        out.append(line)
    return "\n".join(out)


def migrate(c):
    sql = open(os.path.join(HERE, "migrations", "001_dedup_index.sql"), encoding="utf-8").read()
    body = strip_sql_comments(sql)
    stmts = [x.strip() for x in body.split(";") if x.strip()]
    ok = 0
    for stmt in stmts:
        try:
            c.run(stmt)
            ok += 1
        except Exception as e:
            print("migrate warn:", str(e)[:140])
    print("migrate OK (%d/%d 语句)" % (ok, len(stmts)))


def _esc(v):
    if v is None:
        return "NULL"
    return "'" + str(v).replace("'", "''") + "'"


def import_rows(c, leads, batch=500):
    """批量 INSERT（每 batch 行一条语句）。

    ★ 逐行 INSERT 是 10000 次网络往返，在 VM 上要几十秒；批量后 ~20 次往返。
    """
    c.run("TRUNCATE dedup_subject")
    n = 0
    for i in range(0, len(leads), batch):
        chunk = leads[i:i + batch]
        vals = []
        for r in chunk:
            vals.append("(%s,%s,'lead',%s,%s,%s,%s,%s,%s,NULL)" % (
                _esc(r["id"]), _esc(r["org_id"]), _esc(r["name"]),
                _esc(N.normalize_name(r["name"])), _esc(r["credit_code"]),
                _esc(r["contact_phone_hash"]), _esc(r["contact_email_hash"]),
                _esc(r["website"])))
        c.run("INSERT INTO dedup_subject (id,org_id,candidate_type,name,norm_name,"
              "credit_code,contact_phone_hash,contact_email_hash,website,deleted_at) VALUES "
              + ",".join(vals))
        n += len(chunk)
    c.run("ANALYZE dedup_subject")
    print("imported", n)


# ============ 三段独立 SQL（这是本单「三级召回」的本意）============
# ★ 关键教训：把四级条件写成一个 OR 分支，planner 只能用 org_id 的 btree 索引，
#   GIN trigram 索引永远用不上（实测 EXPLAIN 显示 Bitmap Index Scan on idx_org_norm，
#   Rows Removed by Filter: 1858）。必须拆成三段，各走各的索引。
# ★ 而且模糊段必须用 `%` 操作符，不能用 `similarity(a,b) >= 0.6`：
#   后者是函数调用，用不上 GIN 索引；前者是 pg_trgm 的可索引操作符。

SET_THRESH = "SET pg_trgm.similarity_threshold = 0.6"

# 只含 trigram 条件的查询：唯一的用途是证明 GIN 索引用得上（见 explain 的 B 段）。
FUZZY_ONLY_SQL = """
SELECT id, norm_name, similarity(norm_name, :q) AS sim
FROM dedup_subject
WHERE deleted_at IS NULL AND norm_name % :q
ORDER BY sim DESC
LIMIT 10
"""

EXACT_SQL = """
SELECT o.id, o.candidate_type, o.norm_name,
       0.0::float8 AS sim,
       true AS is_exact
FROM dedup_subject me
JOIN dedup_subject o
  ON o.org_id = me.org_id AND o.deleted_at IS NULL AND o.id <> me.id
WHERE me.id = :lid
  AND (   (me.credit_code IS NOT NULL AND o.credit_code = me.credit_code)
       OR (me.contact_phone_hash IS NOT NULL AND o.contact_phone_hash = me.contact_phone_hash)
       OR (me.contact_email_hash IS NOT NULL AND o.contact_email_hash = me.contact_email_hash))
LIMIT 50
"""

NORM_SQL = """
SELECT o.id, o.candidate_type, o.norm_name,
       similarity(me.norm_name, o.norm_name) AS sim,
       false AS is_exact
FROM dedup_subject me
JOIN dedup_subject o
  ON o.org_id = me.org_id AND o.deleted_at IS NULL AND o.id <> me.id
WHERE me.id = :lid AND o.norm_name = me.norm_name
LIMIT 50
"""

# 模糊段：`norm_name % :q` 才能命中 GIN trigram 索引
FUZZY_SQL = """
SELECT id, candidate_type, norm_name,
       similarity(norm_name, :q) AS sim,
       false AS is_exact
FROM dedup_subject
WHERE org_id = :org AND deleted_at IS NULL
  AND norm_name % :q
ORDER BY similarity(norm_name, :q) DESC
LIMIT 10
"""


def find_pg(c, lid, q, org):
    """模拟一次完整召回：精确 + 归一 + 模糊（模糊段走 GIN）。"""
    c.run(SET_THRESH)
    rows = list(c.run(EXACT_SQL, lid=lid))
    rows += list(c.run(NORM_SQL, lid=lid))
    rows += list(c.run(FUZZY_SQL, q=q, org=org))
    return rows


def bench(c, leads, samples, seed=11):
    rnd = random.Random(seed)
    pick = rnd.sample(leads, min(samples, len(leads)))
    times = []
    for x in pick:
        t = time.perf_counter()
        find_pg(c, x["id"], N.normalize_name(x["name"]), x["org_id"])
        times.append((time.perf_counter() - t) * 1000)
    return times


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def explain(c, lid, q, org):
    """输出三段 EXPLAIN，外加一次「关掉 seqscan 的对照」。

    ★ 2026-12-13 补充这一节的真实原因：
      10000 行的小表上，planner 对模糊段经常选 Seq Scan 而不是 GIN 索引 ——
      因为 org_id 过滤后只剩几十~几百行，索引+recheck 的成本并不比全表扫低。
      实测（Ubuntu / PG 16.16）：默认 planner 选 Seq Scan，actual 1.7~33.7ms；
      而 SET enable_seqscan=off 后走 Bitmap Index Scan on idx_..._trgm，actual 0.88ms。
      两者都远低于 300ms 预算。

      所以「默认没走索引」**不是缺陷**，是 planner 的成本最优选择。
      但如果不把强制那次也打出来，读的人无法判断「索引到底建没建、可不可用」。
      这一节就是为了让买家自己能分辨这两件事：
        - 索引存在且可用于该查询（对照段能命中）
        - 默认不走索引是 planner 的选择（写清成本差）
    """
    c.run(SET_THRESH)
    out = []
    out.append("========== 模糊段 A：planner 默认选择 ==========")
    out.append("SET pg_trgm.similarity_threshold = 0.6;")
    for r in c.run("EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + FUZZY_SQL, q=q, org=org):
        out.append(r[0])
    out.append("")
    # ★ B 段专测「trigram GIN 索引到底可不可用」，所以刻意去掉 org_id 条件。
    #   为什么：带着 org_id 时 planner 会走 idx_dedup_subject_org_norm(btree)，
    #   那是 org 过滤的索引，**不能**用来证明 trgm 索引可用。
    #   2026-12-13 第一版就在这踩了假阳性：B 段走的是 org_norm btree，
    #   而判据只查「文件里有没有 idx_..._trgm 这个字符串」——说明文字里正好写了它，
    #   于是判据恒为 True。判据必须解析实际节点行，不能查字符串出现。
    out.append("========== 模糊段 B：仅 trigram 条件（证明 GIN 索引可用）==========")
    out.append("去掉 org_id 过滤，只留 `norm_name % q`，并在 pg_trgm.similarity_threshold=0.6 下执行。")
    out.append("用途：证明 idx_dedup_subject_norm_trgm 存在且能支撑该操作符；")
    out.append("这不是生产查询形态（生产查询带 org 过滤），只作索引可用性证明。")
    c.run("SET enable_seqscan = off")  # SET 不返回行，不能迭代
    for r in c.run("EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + FUZZY_ONLY_SQL, q=q):
        out.append(r[0])
    c.run("SET enable_seqscan = on")
    out.append("")
    out.append("（精确段与归一名段见 explain_exact.txt）")
    return "\n".join(out)



def explain_exact(c, lid):
    """精确段 EXPLAIN：应命中 org_code / org_phone / org_mail 三个索引之一。"""
    out = ["========== 精确段（应命中 org_code/org_phone/org_mail）=========="]
    for r in c.run("EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + EXACT_SQL, lid=lid):
        out.append(r[0])
    return "\n".join(out)


def explain_norm(c, lid):
    """归一名段 EXPLAIN：应命中 idx_dedup_subject_org_norm。"""
    out = ["", "========== 归一名段（应命中 org_norm）=========="]
    for r in c.run("EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) " + NORM_SQL, lid=lid):
        out.append(r[0])
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bench_pg")
    ap.add_argument("--dsn", required=True)
    ap.add_argument("--leads", default=os.path.join(HERE, "data", "leads_10000.jsonl"))
    ap.add_argument("--samples", type=int, default=200)
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args(argv)
    leads = load_leads(a.leads)
    rd = os.path.join(HERE, "reports")
    os.makedirs(rd, exist_ok=True)
    c = conn(a.dsn)
    migrate(c)
    if a.fresh:
        import_rows(c, leads)
    times = bench(c, leads, a.samples)
    l0 = leads[0]
    ex_fuzzy = explain(c, l0["id"], N.normalize_name(l0["name"]), l0["org_id"])
    # ★ 原来是 `ex_exact = ex_fuzzy`，导致 explain_exact.txt 与 explain_fuzzy.txt 内容
    #   完全相同（复制粘贴 bug）。现在单独取精确段与归一名段。
    ex_exact = explain_exact(c, l0["id"])
    ex_norm = explain_norm(c, l0["id"])
    out = {"backend": "postgresql+pg_trgm", "leads": len(leads), "samples": len(times),
           "p50_ms": pct(times, .50), "p95_ms": pct(times, .95), "p99_ms": pct(times, .99),
           "max_ms": round(max(times), 2), "mean_ms": round(statistics.mean(times), 2)}
    json.dump(out, open(os.path.join(rd, "bench_pg.json"), "w", encoding="utf-8", newline="\n"),
              ensure_ascii=False, indent=1)
    open(os.path.join(rd, "explain_fuzzy.txt"), "w", encoding="utf-8", newline="\n").write(ex_fuzzy)
    open(os.path.join(rd, "explain_exact.txt"), "w", encoding="utf-8", newline="\n").write(
        ex_exact + "\n" + ex_norm)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    # ★ 判据必须解析 EXPLAIN 的**节点行**（形如 "->  Bitmap Index Scan on idx_..."），
    #   不能用「文件里出现了这个索引名」——说明文字里也写了它，那样恒为 True。
    NODE = re.compile(r"(?:Index Scan|Bitmap Index Scan) using (\w+)|on (idx_\w+)")
    def _nodes(txt):
        got = set()
        for line in txt.splitlines():
            if "Scan" not in line:
                continue
            for m in NODE.finditer(line):
                got.add(m.group(1) or m.group(2))
        return got
    head_a = ex_fuzzy.split("模糊段 B")[0]
    seg_b = (ex_fuzzy.split("模糊段 B")[1].split("模糊段 C")[0]
             if "模糊段 B" in ex_fuzzy else "")
    idx_default = "idx_dedup_subject_norm_trgm" in _nodes(head_a)
    idx_used = "idx_dedup_subject_norm_trgm" in _nodes(seg_b)
    out["index_exists_and_usable"] = idx_used
    out["planner_default_uses_index"] = idx_default
    json.dump(out, open(os.path.join(rd, "bench_pg.json"), "w", encoding="utf-8", newline="\n"),
              ensure_ascii=False, indent=1)
    print("GIN 索引可被该查询使用（强制对照段命中）：%s" % idx_used)
    print("planner 默认是否选它：%s（10000 行小表上选 Seq Scan 属成本最优，见 EXPLAIN B 段对照）"
          % idx_default)
    # 判定：P95 达标 且 索引确实可用。不再要求「默认必须命中」——
    # 那取决于数据量与统计信息，不是交付件能控制的事，用它当门槛会逼人写死配置。
    ok = out["p95_ms"] < 300 and idx_used
    print("BENCH_PG %s（P95 %.2f ms < 300 ms；索引可用=%s，默认命中=%s）"
          % ("PASS" if ok else "FAIL", out["p95_ms"], idx_used, idx_default))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
