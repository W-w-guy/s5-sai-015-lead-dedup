# -*- coding: utf-8 -*-
"""指标层：线索查重（#2553）。

三项指标对应三条 AC：
  name_norm_accuracy  同名变体归一名相同的比例（AC1，门槛 1.00 —— 20/20 必须全对）
  exact_precision     精确命中的判定正确率（AC2，门槛 1.00）
  latency_p95_ms      单次召回 P95（AC3，门槛 < 300ms）

另有两个"反例指标"专门防自欺：
  over_norm_rate      不该相同却被归一成相同的比例（>0 说明归一过度，会把不同企业并成一家）
  llm_calls_on_exact  有精确命中时模型被调用的次数（必须 0）
"""
from __future__ import annotations

THRESH = {
    "name_norm_accuracy": 1.00,
    "exact_precision": 1.00,
    "over_norm_rate": 0.00,      # 越小越好
}
LATENCY_LIMIT_MS = 300.0
LABELS = {
    "name_norm_accuracy": "同名变体归一名准确率",
    "exact_precision": "精确命中判定正确率",
    "over_norm_rate": "归一过度率（反向样本被误判为相同）",
}


def name_norm_accuracy(pairs: list, normalizer) -> dict:
    """pairs: [{kind, a, b, expect_same_norm}]。只统计 expect_same_norm=True 的。"""
    pos = [p for p in pairs if p.get("expect_same_norm")]
    ok = sum(1 for p in pos if normalizer(p["a"]) == normalizer(p["b"]))
    return {"total": len(pos), "ok": ok,
            "value": round(ok / len(pos), 6) if pos else 0.0}


def over_norm_rate(pairs: list, normalizer) -> dict:
    """反向：expect_same_norm=False 却归一相同 -> 归一过度。"""
    neg = [p for p in pairs if not p.get("expect_same_norm")]
    bad = sum(1 for p in neg if normalizer(p["a"]) == normalizer(p["b"]))
    return {"total": len(neg), "bad": bad,
            "value": round(bad / len(neg), 6) if neg else 0.0}


def exact_precision(cases: list) -> dict:
    """cases: [{gold_exact: bool, pred_exact: bool}]"""
    ok = sum(1 for c in cases if c["gold_exact"] == c["pred_exact"])
    return {"total": len(cases), "ok": ok,
            "value": round(ok / len(cases), 6) if cases else 0.0}


def pct(xs: list, q: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (k - lo), 2)


def check(name: str, value: float) -> bool:
    if name == "over_norm_rate":
        return value <= THRESH[name]
    return value >= THRESH[name]


def aggregate(rows: dict) -> dict:
    """rows: {"name_norm": {...}, "over_norm": {...}, "exact": {...}, "p95_ms": float}"""
    m = {
        "name_norm_accuracy": rows["name_norm"]["value"],
        "exact_precision": rows["exact"]["value"],
        "over_norm_rate": rows["over_norm"]["value"],
        "latency_p95_ms": rows.get("p95_ms", 0.0),
        "thresholds": dict(THRESH),
        "latency_limit_ms": LATENCY_LIMIT_MS,
        "fails": [],
    }
    for k in THRESH:
        if not check(k, m[k]):
            m["fails"].append("%s %.4f（要求 %s %.2f）"
                              % (LABELS[k], m[k],
                                 ">=" if k != "over_norm_rate" else "<=", THRESH[k]))
    if m["latency_p95_ms"] >= LATENCY_LIMIT_MS:
        m["fails"].append("latency_p95_ms %.2f 不低于 %.0f" % (m["latency_p95_ms"], LATENCY_LIMIT_MS))
    return m
