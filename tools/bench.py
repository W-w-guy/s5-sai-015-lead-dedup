# -*- coding: utf-8 -*-
"""召回压测：10000 条线索上单次 find_duplicate_candidates 的 P95。

    python tools/bench.py --leads data/leads_10000.jsonl --samples 200
    python tools/bench.py --dsn postgresql://... --samples 200   # 用真 PG + GIN 索引

输出 reports/bench.json（含 P50/P95/P99、样本数、后端），供 AC3 引用。
内存版用于随时可跑；PG 版才是 AC3 要的「EXPLAIN + 压测记录」的正式证据。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

from dedup import recall as R
from dedup import store as S


def load_jsonl(p):
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def run_memory(leads, samples, seed=7):
    st = S.MemoryStore(leads=leads)
    rnd = random.Random(seed)
    pick = rnd.sample(leads, min(samples, len(leads)))
    times, cand_counts = [], []
    for x in pick:
        t = time.perf_counter()
        cands = R.find_duplicate_candidates(x["id"], st)
        times.append((time.perf_counter() - t) * 1000)   # ms
        cand_counts.append(len(cands))
    return times, cand_counts, "memory"


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bench")
    ap.add_argument("--leads", default=os.path.join(HERE, "data", "leads_10000.jsonl"))
    ap.add_argument("--samples", type=int, default=200)
    ap.add_argument("--out", default=os.path.join(HERE, "reports", "bench.json"))
    ap.add_argument("--dsn", default="")
    a = ap.parse_args(argv)

    leads = load_jsonl(a.leads)
    if a.dsn:
        print("PG 模式需要 tools/bench_pg.py（真库 + EXPLAIN）", file=sys.stderr)
        return 2
    t0 = time.perf_counter()
    times, counts, backend = run_memory(leads, a.samples)
    total = (time.perf_counter() - t0)
    out = {
        "backend": backend,
        "leads": len(leads),
        "samples": len(times),
        "p50_ms": pct(times, 0.50),
        "p95_ms": pct(times, 0.95),
        "p99_ms": pct(times, 0.99),
        "max_ms": round(max(times), 2),
        "mean_ms": round(statistics.mean(times), 2),
        "avg_candidates": round(statistics.mean(counts), 2) if counts else 0,
        "total_sec": round(total, 2),
    }
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    json.dump(out, open(a.out, "w", encoding="utf-8", newline="\n"), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    ok = out["p95_ms"] < 300
    print("BENCH %s（P95 %.2f ms，上限 300 ms）" % ("PASS" if ok else "FAIL", out["p95_ms"]))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
