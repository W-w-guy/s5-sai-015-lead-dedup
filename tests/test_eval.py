# -*- coding: utf-8 -*-
"""端到端：数据形状、指标达标、破坏开关可证伪。"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cli(*a):
    return subprocess.run([sys.executable, "-m", "dedup", *a], capture_output=True,
                          cwd=ROOT, text=True, encoding="utf-8", errors="replace")


def test_pairs_shape():
    rows = [json.loads(l) for l in open(os.path.join(ROOT, "data", "name_pairs.jsonl"),
                                        encoding="utf-8") if l.strip()]
    assert len(rows) == 50
    from collections import Counter
    c = Counter(r["kind"] for r in rows)
    assert c["same_variant"] == 20, c


def test_leads_shape():
    rows = [json.loads(l) for l in open(os.path.join(ROOT, "data", "leads_10000.jsonl"),
                                        encoding="utf-8") if l.strip()]
    assert len(rows) == 10000
    for f in ("id", "org_id", "name", "credit_code", "contact_phone_hash",
              "contact_email_hash", "website"):
        assert f in rows[0], f


def test_cli_ok():
    r = _cli()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "THRESHOLD OK" in r.stdout


def test_break_normalize_drops_accuracy():
    """破坏开关：归一退化后 AC1 必须失败。"""
    r = _cli("--break-normalize", "--tag", "ci_bad")
    assert r.returncode == 1, r.returncode
    assert "THRESHOLD NOT MET" in r.stdout
    assert "name_norm_accuracy" in r.stdout.replace(" ", "") or "归一名" in r.stdout


def test_report_written():
    r = _cli("--tag", "test")
    assert r.returncode == 0
    md = os.path.join(ROOT, "reports", "dedup_test.md")
    assert os.path.isfile(md)
    t = open(md, encoding="utf-8").read()
    for kw in ("同名变体归一名准确率", "精确命中判定正确率", "单次召回 P95", "判定"):
        assert kw in t, kw


def test_no_latency_mode_still_runs():
    r = _cli("--no-latency", "--tag", "nolat")
    assert r.returncode in (0, 1)      # 无延迟数据时可能因 p95=0 判失败，但不该崩
