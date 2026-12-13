# -*- coding: utf-8 -*-
"""指标手算用例（本单三项 + 两个反例指标）。"""
import pytest

from dedup import metrics as M


def test_name_norm_accuracy_handcalc():
    pairs = [{"kind": "same_variant", "a": "A", "b": "A", "expect_same_norm": True},
             {"kind": "same_variant", "a": "A", "b": "B", "expect_same_norm": True},
             {"kind": "different", "a": "A", "b": "B", "expect_same_norm": False}]
    r = M.name_norm_accuracy(pairs, lambda x: x)
    assert r["total"] == 2 and r["ok"] == 1          # 只统计正样本
    assert abs(r["value"] - 0.5) < 1e-6


def test_over_norm_rate_handcalc():
    pairs = [{"expect_same_norm": False, "a": "A", "b": "A"},
             {"expect_same_norm": False, "a": "A", "b": "B"}]
    r = M.over_norm_rate(pairs, lambda x: x)
    assert r["bad"] == 1 and abs(r["value"] - 0.5) < 1e-6


def test_exact_precision_handcalc():
    cases = [{"gold_exact": True, "pred_exact": True},
             {"gold_exact": False, "pred_exact": False},
             {"gold_exact": True, "pred_exact": False}]
    assert abs(M.exact_precision(cases)["value"] - 2 / 3) < 1e-6


def test_pct_handcalc():
    assert M.pct([1, 2, 3, 4, 5], 0.5) == 3.0
    assert M.pct([1, 2, 3, 4, 5], 0.95) == 4.8      # 0.95*(5-1)=3.8 -> 4 + 0.8*(5-4)=4.8
    assert M.pct([], 0.5) == 0.0


def test_aggregate_flags_latency():
    rows = {"name_norm": {"value": 1.0}, "over_norm": {"value": 0.0},
            "exact": {"value": 1.0}, "p95_ms": 400.0}
    m = M.aggregate(rows)
    assert any("latency" in f for f in m["fails"])


def test_aggregate_all_pass():
    rows = {"name_norm": {"value": 1.0}, "over_norm": {"value": 0.0},
            "exact": {"value": 1.0}, "p95_ms": 41.1}
    assert M.aggregate(rows)["fails"] == []
