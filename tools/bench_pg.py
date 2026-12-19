# -*- coding: utf-8 -*-
"""PG 版压测：直接压交付的召回函数（find_duplicate_candidates + PgStore）。

AC3 要的是「10000 条上单次召回 P95 < 300ms，附 EXPLAIN 与压测记录」。

★ 2026-12-19 返工（买家意见核实属实）：上一版这里另写了三段 SQL（find_pg），跟交付的
  召回函数不是一回事——不输出 match_rules / needs_ai，不含官网主域名召回，只导入了
  线索一类，所以那个 P95 测的不是 find_duplicate_candidates。本版起：
    · 计时只压 find_duplicate_candidates(lead_id, PgStore(dsn))，就是交付的入口；
    · EXPLAIN 用的是 dedup/store.py 里那四条 SQL 常量本身（PgStore.explain），不另写查询；
    · 表里同时导入三类主体：10000 条线索 + 会员企业（member）+ 已签约客户（customer）。

    python tools/bench_pg.py --dsn postgresql://... --samples 200 --fresh

产出：
    reports/bench_pg.json      压测记录
    reports/explain_fuzzy.txt  模糊段 EXPLAIN（A 默认 / B 强走索引 / C 仅 trigram 条件）
    reports/explain_exact.txt  精确段 + 归一名段 + 主域名段的 EXPLAIN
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
from dedup import normalize as N       # noqa: E402
from dedup import recall as R          # noqa: E402
from dedup import store as S           # noqa: E402

MEMBERS = "member"
CUSTOMERS = "customer"


def conn(dsn):
    s = S.PgStore(dsn)
    return s.connect()


def hmac(v):
    return hashlib.sha256(("crm-salt::" + v).encode()).hexdigest()[:32]


def load_leads(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def strip_sql_comments(sql: str) -> str:
    """逐行剥离 `--` 行注释，再交给按 `;` 切分（注释与语句可能混在同一段）。"""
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


def build_other_subjects(leads):
    """会员企业（member）与已签约客户（customer）两类主体（全部虚构）。

    单子写的召回范围是「同 org 内未删除的线索、会员企业、已签约客户」三类。
    上一版只导入了线索一类（买家退回意见点到的），这里补上另外两类，并且刻意覆盖
    三种命中路径，好让三类主体在召回结果里都能出现：

      · 每 20 条线索派生 1 条会员企业：归一名与线索相同（括号写法不同）-> normalized_name 命中
      · 每 25 条线索派生 1 条已签约客户：官网主域名与线索相同、名字完全不同 -> same_domain 命中
      · 第 0 条线索另外各派生 1 条：信用代码与线索相同 -> exact_credit_code 命中
    """
    others = []
    for k in range(0, len(leads), 20):
        src = leads[k]
        name = src["name"].replace("（", "(").replace("）", ")")     # 同归一名、不同写法
        others.append({
            "id": "MB-%05d" % k, "org_id": src["org_id"], "candidate_type": MEMBERS,
            "name": name,
            "credit_code": "92%06dMA%07d%d" % (999999, k, k % 10),
            "contact_phone_hash": hmac("member-phone-%d" % k),
            "contact_email_hash": hmac("member-mail-%d" % k),
            "website": "http://example-%d.com/" % (k % 3000),          # 同主域名、不同 URL 写法
            "deleted_at": None,
        })
    for k in range(0, len(leads), 25):
        src = leads[k]
        others.append({
            "id": "CU-%05d" % k, "org_id": src["org_id"], "candidate_type": CUSTOMERS,
            "name": "签约客户甲%d号有限公司" % k,                        # 名字与线索完全不同
            "credit_code": "93%06dMA%07d%d" % (999999, k, k % 10),
            "contact_phone_hash": hmac("cust-phone-%d" % k),
            "contact_email_hash": hmac("cust-mail-%d" % k),
            "website": src["website"],                                  # 同主域名 -> same_domain
            "deleted_at": None,
        })
    # 精确命中跨类型：第 0 条线索的同信用代码会员企业 / 客户
    src0 = leads[0]
    others.append({
        "id": "MB-EXACT-0", "org_id": src0["org_id"], "candidate_type": MEMBERS,
        "name": "示例云栈（华东）会员企业有限公司",
        "credit_code": src0["credit_code"],
        "contact_phone_hash": hmac("member-exact-0"),
        "contact_email_hash": hmac("member-exact-mail-0"),
        "website": "https://member-exact.example",
        "deleted_at": None,
    })
    others.append({
        "id": "CU-EXACT-0", "org_id": src0["org_id"], "candidate_type": CUSTOMERS,
        "name": "示例云栈（华东）已签约客户有限公司",
        "credit_code": src0["credit_code"],
        "contact_phone_hash": hmac("cust-exact-0"),
        "contact_email_hash": hmac("cust-exact-mail-0"),
        "website": "https://cust-exact.example",
        "deleted_at": None,
    })
    for r in others:
        r["norm_name"] = N.normalize_name(r["name"])
    return others


def import_subjects(c, leads, others):
    """批量 INSERT 三类主体（每 batch 行一条语句）。"""
    c.run("TRUNCATE dedup_subject")
    rows = [dict(r, candidate_type="lead", norm_name=N.normalize_name(r["name"])) for r in leads]
    rows += others
    n = 0
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        vals = []
        for r in chunk:
            vals.append("(%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL)" % (
                _esc(r["id"]), _esc(r["org_id"]), _esc(r["candidate_type"]), _esc(r["name"]),
                _esc(r["norm_name"]), _esc(r["credit_code"]),
                _esc(r["contact_phone_hash"]), _esc(r["contact_email_hash"]),
                _esc(r["website"])))
        c.run("INSERT INTO dedup_subject (id,org_id,candidate_type,name,norm_name,"
              "credit_code,contact_phone_hash,contact_email_hash,website,deleted_at) VALUES "
              + ",".join(vals))
        n += len(chunk)
    c.run("ANALYZE dedup_subject")
    print("imported %d subjects（lead %d / member %d / customer %d）"
          % (n, len(leads),
             sum(1 for r in rows if r["candidate_type"] == MEMBERS),
             sum(1 for r in rows if r["candidate_type"] == CUSTOMERS)))
    return n


def bench(store, leads, samples, seed=11):
    """计时只压交付的召回函数本身：find_duplicate_candidates(lead_id, PgStore)。"""
    rnd = random.Random(seed)
    pick = rnd.sample(leads, min(samples, len(leads)))
    times = []
    stats = {"candidates": [], "types": set(), "by_type": {}, "needs_ai": 0, "exact": 0}
    for x in pick:
        t = time.perf_counter()
        cands = R.find_duplicate_candidates(x["id"], store)
        times.append((time.perf_counter() - t) * 1000)
        stats["candidates"].append(len(cands))
        for c in cands:
            stats["types"].add(c["candidate_type"])
            stats["by_type"][c["candidate_type"]] = stats["by_type"].get(c["candidate_type"], 0) + 1
            stats["needs_ai"] += 1 if c.get("needs_ai") else 0
            stats["exact"] += 1 if c.get("exact") else 0
    return times, stats


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def explain_fuzzy(store, lid):
    """模糊段的 EXPLAIN：A=planner 默认；B=强制不走 seqscan（同一条 SQL_FUZZY）；
    C=去掉 org 过滤的索引可用性对照（SQL_FUZZY_INDEX_PROOF）。

    全部通过 PgStore.explain / explain_index_proof 出计划 —— 跑的是 store.py 里那
    几个 SQL 常量本身，不是另写一份查询。
    """
    out = []
    out.append("========== 模糊段 A：planner 默认选择（find_duplicate_candidates 执行的 SQL_FUZZY）==========")
    out.append("SET pg_trgm.similarity_threshold = 0.6;")
    out.extend(store.explain(lid, "fuzzy"))
    out.append("")
    out.append("========== 模糊段 B：强制对照（SET enable_seqscan=off，同一条 SQL_FUZZY）==========")
    store.conn.run("SET enable_seqscan = off")
    try:
        out.extend(store.explain(lid, "fuzzy"))
    finally:
        store.conn.run("SET enable_seqscan = on")
    out.append("")
    out.append("========== 模糊段 C：仅 trigram 条件（去掉 org 过滤，证明 GIN 索引可用）==========")
    out.append("用途：证明 idx_dedup_subject_norm_trgm 存在且能支撑 `norm_name % q` 这个操作符；")
    out.append("这不是生产查询形态（生产查询带 org 过滤），只作索引可用性证明。")
    store.conn.run("SET enable_seqscan = off")
    try:
        out.extend(store.explain_index_proof(lid))
    finally:
        store.conn.run("SET enable_seqscan = on")
    return "\n".join(out)


def explain_other(store, lid):
    out = ["========== 精确段（SQL_EXACT：信用代码 / 电话哈希 / 邮箱哈希）=========="]
    out.extend(store.explain(lid, "exact"))
    out.append("")
    out.append("========== 归一名段（SQL_NORM：norm_name =，走 (org_id, norm_name) btree）==========")
    out.extend(store.explain(lid, "norm"))
    out.append("")
    out.append("========== 官网主域名段（SQL_DOMAIN：同主域名召回）==========")
    out.extend(store.explain(lid, "domain"))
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
    store = S.PgStore(a.dsn)
    c = store.connect()
    migrate(c)
    if a.fresh:
        others = build_other_subjects(leads)
        total = import_subjects(c, leads, others)
    else:
        total = int(list(c.run("SELECT count(*) FROM dedup_subject"))[0][0])
        others = build_other_subjects(leads)
    times, stats = bench(store, leads, a.samples)
    l0 = leads[0]
    ex_fuzzy = explain_fuzzy(store, l0["id"])
    ex_other = explain_other(store, l0["id"])
    out = {"backend": "postgresql+pg_trgm",
           "entry": "dedup.recall.find_duplicate_candidates(lead_id, PgStore)",
           "leads": len(leads), "members": sum(1 for r in others if r["candidate_type"] == MEMBERS),
           "customers": sum(1 for r in others if r["candidate_type"] == CUSTOMERS),
           "subjects": total, "samples": len(times),
           "p50_ms": pct(times, .50), "p95_ms": pct(times, .95), "p99_ms": pct(times, .99),
           "max_ms": round(max(times), 2), "mean_ms": round(statistics.mean(times), 2),
           "avg_candidates": round(statistics.mean(stats["candidates"]), 2),
           "candidate_types": sorted(stats["types"]),
           "candidates_by_type": stats["by_type"],
           "needs_ai_total": stats["needs_ai"], "exact_total": stats["exact"]}
    v = list(c.run("SELECT current_setting('server_version')"))
    out["pg_version"] = v[0][0] if v else None
    json.dump(out, open(os.path.join(rd, "bench_pg.json"), "w", encoding="utf-8", newline="\n"),
              ensure_ascii=False, indent=1)
    open(os.path.join(rd, "explain_fuzzy.txt"), "w", encoding="utf-8", newline="\n").write(ex_fuzzy)
    open(os.path.join(rd, "explain_exact.txt"), "w", encoding="utf-8", newline="\n").write(ex_other)
    print(json.dumps(out, ensure_ascii=False, indent=1))

    # 判据必须解析 EXPLAIN 的**节点行**（Bitmap Index Scan on idx_...），不能查字符串出现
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
    seg_b = ex_fuzzy.split("模糊段 B")[1].split("模糊段 C")[0] if "模糊段 B" in ex_fuzzy else ""
    seg_c = ex_fuzzy.split("模糊段 C")[1] if "模糊段 C" in ex_fuzzy else ""
    idx_default = "idx_dedup_subject_norm_trgm" in _nodes(head_a)
    idx_forced = "idx_dedup_subject_norm_trgm" in _nodes(seg_b)
    idx_proof = "idx_dedup_subject_norm_trgm" in _nodes(seg_c)
    idx_used = bool(idx_forced or idx_proof)
    out["index_exists_and_usable"] = idx_used
    out["planner_default_uses_index"] = idx_default
    out["index_used_when_forced"] = idx_forced
    out["index_used_trigram_only"] = idx_proof
    out["types_covered"] = sorted(stats["types"])
    json.dump(out, open(os.path.join(rd, "bench_pg.json"), "w", encoding="utf-8", newline="\n"),
              ensure_ascii=False, indent=1)
    print("三类主体都在召回结果里：%s" % sorted(stats["types"]))
    print("GIN 索引可被该查询使用（强走索引段=%s / 仅 trigram 段=%s）：%s"
          % (idx_forced, idx_proof, idx_used))
    print("planner 默认是否选它：%s（小表上选 Seq Scan 属成本最优，见 EXPLAIN B/C 段对照）"
          % idx_default)
    ok = (out["p95_ms"] < 300 and idx_used
          and sorted(stats["types"]) == ["customer", "lead", "member"])
    print("BENCH_PG %s（P95 %.2f ms < 300 ms；三类主体=%s；索引可用=%s）"
          % ("PASS" if ok else "FAIL", out["p95_ms"], sorted(stats["types"]), idx_used))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
