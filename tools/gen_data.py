# -*- coding: utf-8 -*-
"""生成 50 对虚构企业名测试集 + 10000 条虚构线索（压测用）。

50 对的结构（严格按单子：20 对同名变体）：
  · 20 对「同名变体」：只差括号内地名 / 后缀 / 全半角 / 空格，归一名必须相同
  · 15 对「确实不同」：主名不同，归一后也必须不同（防"归一过度"把不同企业判成同一家）
  · 10 对「近名不同主体」：相似度落在 0.6~0.9，用于 needs_ai 判定
  · 5 对「完全相同」：完全一样的字符串（兜底）

为什么要 15 对"确实不同"：只测"该相同的相同"，一个"把名字全删空"的实现也能过 ——
那会把所有企业判成同一家。所以反向样本必须有。
"""
from __future__ import annotations

import hashlib
import json
import os
import random

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAIRS = os.path.join(HERE, "data", "name_pairs.jsonl")
LEADS = os.path.join(HERE, "data", "leads_10000.jsonl")

BASES = ["示例云栈", "示例智联", "示例绿源", "示例星河", "示例衡远", "示例锐思",
         "示例海纳", "示例同创", "示例新程", "示例合诚"]
INDUSTRY = ["科技", "数据", "节能", "传媒", "咨询", "医疗", "物流", "教育", "机器人", "律所"]
AREAS = ["华东", "华南", "华北", "西溪", "近江", "临港"]


def same_variant(i):
    b = BASES[i % len(BASES)] + INDUSTRY[i % len(INDUSTRY)]
    area = AREAS[i % len(AREAS)]
    kinds = [
        ("%s（%s）有限公司" % (b, area), "%s有限公司" % b),
        # 第 2 种：只把括号换成全角、后缀换成「有限责任公司」。
        # ★ 不要在这里拼 "科技"：b 未必含「科技」，拼错会产出
        #   「示例智联数据科技有限公司科技」这种脏数据（实测踩过：AC1 报 2 对不一致）。
        ("%s(%s)有限责任公司" % (b, area), "%s有限责任公司" % b),
        ("%s集团有限公司" % b, "%s有限公司" % b),
        ("%s 股份 有限公司" % b, "%s股份有限公司" % b),
        ("%s有限公司" % b, "%s（%s）有限责任公司" % (b, area)),
    ]
    return kinds[i % len(kinds)]


def different_pair(i):
    b1 = BASES[i % len(BASES)] + INDUSTRY[i % len(INDUSTRY)]
    b2 = BASES[(i + 3) % len(BASES)] + INDUSTRY[(i + 5) % len(INDUSTRY)]
    return ("%s有限公司" % b1, "%s有限公司" % b2)


def near_pair(i):
    b = BASES[i % len(BASES)] + INDUSTRY[i % len(INDUSTRY)]
    other = INDUSTRY[(i + 1) % len(INDUSTRY)]
    return ("%s科技有限公司" % b, "%s%s科技有限公司" % (b[:-2], other))


def build_pairs():
    rows = []
    for i in range(20):
        a, b = same_variant(i)
        rows.append({"pair_id": "P-S%02d" % (i + 1), "kind": "same_variant",
                     "a": a, "b": b, "expect_same_norm": True})
    for i in range(15):
        a, b = different_pair(i)
        rows.append({"pair_id": "P-D%02d" % (i + 1), "kind": "different",
                     "a": a, "b": b, "expect_same_norm": False})
    for i in range(10):
        a, b = near_pair(i)
        rows.append({"pair_id": "P-N%02d" % (i + 1), "kind": "near",
                     "a": a, "b": b, "expect_same_norm": False})
    for i in range(5):
        a = "%s科技有限公司" % (BASES[i] + INDUSTRY[i])
        rows.append({"pair_id": "P-E%02d" % (i + 1), "kind": "identical",
                     "a": a, "b": a, "expect_same_norm": True})
    assert len(rows) == 50, len(rows)
    return rows


def build_leads(n=10000, seed=2553):
    r = random.Random(seed)

    def hmac(v):
        return hashlib.sha256(("crm-salt::" + v).encode()).hexdigest()[:32]

    rows = []
    for i in range(n):
        b = BASES[i % len(BASES)] + INDUSTRY[(i // 7) % len(INDUSTRY)]
        area = AREAS[i % len(AREAS)]
        tail = ["", "科技", "实业"][i % 3]
        name = ("%s（%s）%s有限公司" % (b, area, tail)) if i % 2 == 0 \
            else ("%s%s有限责任公司" % (b, tail))
        rows.append({
            "id": "L%06d" % i,
            # 单租户场景：60% 的线索集中在 ORG-00（模拟一个客户有几千条线索），
            # 这既是真实形态，也让 org_id 索引失去选择性 —— 模糊召回才有机会用上 GIN。
            "org_id": ("ORG-00" if i % 10 < 6 else "ORG-%02d" % (1 + i % 4)),
            "name": name,
            # ★ 2026-12-13 修：原写法 "91%06d%010d" 生成 18 位纯数字，会被 PII 正则
            #   按身份证/银行卡命中（实测 data/leads_10000.jsonl 命中 20000 处）。
            #   改成真实形态且中间夹字母：91 + 6 位行政区 + MA + 7 位序号 + 1 位校验，
            #   共 18 位，最长数字段 7 位 < 16，既消除误判又保持唯一。
            "credit_code": "91%06d%s%07d%d" % (999999, "MA", i, i % 10),
            "contact_phone_hash": hmac("phone-%d" % i),
            "contact_email_hash": hmac("mail-%d" % i),
            "website": "https://www.example-%d.com" % (i % 3000),
            "deleted_at": None,
        })
    # 造重复对：每 100 条里让后一条与前一条同信用代码；每 300 条造一组括号风格变体
    for k in range(n // 100):
        a, b = k * 100, k * 100 + 1
        if b < n:
            rows[b]["credit_code"] = rows[a]["credit_code"]
    for k in range(0, n // 100, 3):
        a = k * 100
        if a + 50 < n:
            rows[a + 50]["name"] = rows[a]["name"].replace("（", "(").replace("）", ")")
    return rows


def main():
    os.makedirs(os.path.dirname(PAIRS), exist_ok=True)
    pairs = build_pairs()
    with open(PAIRS, "w", encoding="utf-8", newline="\n") as fh:
        for p in pairs:
            fh.write(json.dumps(p, ensure_ascii=False, sort_keys=True) + "\n")
    leads = build_leads()
    with open(LEADS, "w", encoding="utf-8", newline="\n") as fh:
        for l in leads:
            fh.write(json.dumps(l, ensure_ascii=False, sort_keys=True) + "\n")
    from collections import Counter
    print("pairs", len(pairs), dict(Counter(p["kind"] for p in pairs)))
    print("leads", len(leads))


if __name__ == "__main__":
    main()
