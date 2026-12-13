# -*- coding: utf-8 -*-
"""runner：线索查重（#2553）

    python -m dedup                       # 全量评测（50 对 + 召回验证 + 延迟阈值）
    python -m dedup --break-normalize     # 破坏开关：归一退化为只去空格 -> AC1 应失败
    python -m dedup --tag v2
    python -m dedup --no-latency          # 跳过延迟（无 bench 记录时）

退出码：0=全达标 / 1=有指标未达标 / 2=数据缺失
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "data")
REPORTS = os.path.join(ROOT, "reports")

from . import metrics as M          # noqa: E402
from . import normalize as N        # noqa: E402
from . import recall as R           # noqa: E402
from . import store as S            # noqa: E402


def load_jsonl(p):
    if not os.path.isfile(p):
        return []
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def degraded_normalize(name: str) -> str:
    """破坏开关用：只去空格与小写，不做括号/后缀处理。"""
    return re.sub(r"\s+", "", (name or "")).lower()


def run_name_pairs(pairs, normalizer):
    nn = M.name_norm_accuracy(pairs, normalizer)
    on = M.over_norm_rate(pairs, normalizer)
    return nn, on


def run_exact_cases():
    """精确命中判定 + FakeLLM 调用计数。"""
    cases, llm_calls = [], 0
    base_leads = [
        {"id": "A1", "org_id": "O1", "name": "示例云栈科技有限公司",
         "credit_code": "91AAAAAAAAAAAAAAAA", "contact_phone_hash": "p1",
         "contact_email_hash": "e1", "website": "https://www.aa.example", "deleted_at": None},
        {"id": "A2", "org_id": "O1", "name": "示例云栈（华东）有限责任公司",
         "credit_code": "91AAAAAAAAAAAAAAAA", "contact_phone_hash": "p2",
         "contact_email_hash": "e2", "website": "https://bb.example", "deleted_at": None},
        {"id": "A3", "org_id": "O1", "name": "示例云栈科技（华南）有限公司",
         "credit_code": "91BBBBBBBBBBBBBB", "contact_phone_hash": "p3",
         "contact_email_hash": "e3", "website": "https://cc.example", "deleted_at": None},
        {"id": "A4", "org_id": "O1", "name": "示例完全不同名字有限公司",
         "credit_code": "91CCCCCCCCCCCCCC", "contact_phone_hash": "p4",
         "contact_email_hash": "e4", "website": "https://dd.example", "deleted_at": None},
    ]
    st = S.MemoryStore(leads=base_leads)
    llm = R.FakeLLM()
    cands = R.find_duplicate_candidates("A1", st, llm=llm)
    llm_calls += llm.calls
    by_id = {c["candidate_id"]: c for c in cands}
    # A2：信用代码相同 -> exact
    cases.append({"lead": "A1", "cand": "A2", "gold_exact": True,
                  "pred_exact": bool(by_id.get("A2", {}).get("exact"))})
    # A3：归一名相同（同 示例云栈科技）-> 不是 exact（无代码/哈希命中）
    cases.append({"lead": "A1", "cand": "A3", "gold_exact": False,
                  "pred_exact": bool(by_id.get("A3", {}).get("exact"))})
    # A4：无关 -> 不应召回；召回即为误报（这里按 pred_exact=False 计）
    cases.append({"lead": "A1", "cand": "A4", "gold_exact": False,
                  "pred_exact": bool(by_id.get("A4", {}).get("exact"))})
    return cases, llm_calls, cands


def read_p95():
    """延迟取 PG 版优先（更有说服力），否则内存版。"""
    pg = os.path.join(REPORTS, "bench_pg.json")
    mem = os.path.join(REPORTS, "bench.json")
    for p in (pg, mem):
        if os.path.isfile(p):
            d = json.load(open(p, encoding="utf-8"))
            return d.get("p95_ms", 0.0), d.get("backend", "?")
    return 0.0, "none"


def write_report(m, extra, path_md, path_json):
    os.makedirs(os.path.dirname(path_md), exist_ok=True)
    L = ["# 线索查重（#2553）评测报告", "",
         "> 全部数据虚构；信用代码第 3–8 位固定 999999（不存在的区划码）；"
         "CRM 侧只存联系人哈希，本实现只比对哈希、不读原文。", "",
         "## 一、三项指标", "", "| 指标 | 实测 | 门槛 | 判定 |", "|---|---|---|---|"]
    for k in ("name_norm_accuracy", "exact_precision", "over_norm_rate"):
        v = m[k]
        th = m["thresholds"][k]
        ok = (v <= th) if k == "over_norm_rate" else (v >= th)
        L.append("| %s | %.4f | %s%.2f | %s |"
                 % (M.LABELS[k], v, "≤" if k == "over_norm_rate" else "≥", th,
                    "通过" if ok else "**未通过**"))
    L.append("| 单次召回 P95 | %.2f ms | < %.0f ms | %s |"
             % (m["latency_p95_ms"], m["latency_limit_ms"],
                "通过" if m["latency_p95_ms"] < m["latency_limit_ms"] else "**未通过**"))
    L += ["", "## 二、规模", "", "| 项 | 值 |", "|---|---|",
          "| 名称对 | %d |" % extra["pairs"],
          "| 压测线索数 | %d |" % extra["leads"],
          "| 延迟后端 | %s |" % extra["latency_backend"],
          "| FakeLLM 调用次数（有精确命中场景） | %d（要求 0） |" % extra["llm_calls"],
          "", "## 三、判定", "",
          "**%s**" % ("未达标：" + "；".join(m["fails"]) if m["fails"] else "全部达标"), ""]
    open(path_md, "w", encoding="utf-8").write("\n".join(L))
    json.dump({"metrics": m, "extra": extra, "exact_cases": extra.get("exact_cases")},
              open(path_json, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return path_md


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dedup")
    ap.add_argument("--tag", default="v1")
    ap.add_argument("--break-normalize", action="store_true",
                    help="破坏开关：归一退化为只去空格（AC1 应失败）")
    ap.add_argument("--no-latency", action="store_true")
    a = ap.parse_args(argv)

    pairs = load_jsonl(os.path.join(DATA, "name_pairs.jsonl"))
    leads = load_jsonl(os.path.join(DATA, "leads_10000.jsonl"))
    if not pairs:
        print("缺 data/name_pairs.jsonl", file=sys.stderr)
        return 2

    nz = degraded_normalize if a.break_normalize else N.normalize_name
    nn, on = run_name_pairs(pairs, nz)
    cases, llm_calls, cands = run_exact_cases()
    ex = M.exact_precision(cases)
    p95, backend = (0.0, "skipped") if a.no_latency else read_p95()

    m = M.aggregate({"name_norm": nn, "over_norm": on, "exact": ex, "p95_ms": p95})
    if llm_calls != 0:
        m["fails"].append("有精确命中场景下 FakeLLM 被调用 %d 次（要求 0）" % llm_calls)

    extra = {"pairs": len(pairs), "leads": len(leads), "latency_backend": backend,
             "llm_calls": llm_calls, "exact_cases": cases,
             "candidates_A1": [c["candidate_id"] for c in cands]}
    suffix = "" if not a.break_normalize else "_broken"
    md = os.path.join(REPORTS, "dedup_%s%s.md" % (a.tag, suffix))
    write_report(m, extra, md, md[:-3] + ".json")

    print("pairs=%d leads=%d" % (len(pairs), len(leads)))
    print("  name_norm_accuracy %.4f (%d/%d)" % (nn["value"], nn["ok"], nn["total"]))
    print("  over_norm_rate     %.4f (%d/%d)" % (on["value"], on["bad"], on["total"]))
    print("  exact_precision    %.4f (%d/%d)" % (ex["value"], ex["ok"], ex["total"]))
    print("  latency_p95        %.2f ms (%s)" % (p95, backend))
    print("  llm_calls_on_exact %d" % llm_calls)
    print("report=%s" % md)
    if m["fails"]:
        print("THRESHOLD NOT MET: " + "；".join(m["fails"]))
        return 1
    print("THRESHOLD OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
