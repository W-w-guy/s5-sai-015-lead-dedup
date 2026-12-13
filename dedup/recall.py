# -*- coding: utf-8 -*-
"""find_duplicate_candidates(lead_id)：三级召回 + needs_ai 判定。

三级（严格按单子）：
  ① 精确：统一社会信用代码相同，或联系人手机号/邮箱的 HMAC 哈希相同
     （CRM 侧只存哈希，本单只比对哈希、不读原文）
  ② 名称归一：归一名相同 -> normalized_name 命中
  ③ 模糊：pg_trgm 相似度 >= 0.6 取前 10；官网主域名相同也召回

needs_ai 为 true 的条件（单子原文）：**仅模糊召回且无精确命中、相似度在 0.6–0.9 之间**。
注意「无精确命中」是整条线索级别的判断 —— 只要该线索有任何 exact 命中，
所有候选都不该 needs_ai。这一条最容易写错成「逐候选判断」。

精确命中直接标 exact，**不调用模型**（AC2：FakeLLM 调用次数必须为 0）。
"""
from __future__ import annotations

from . import normalize as N

MATCH_EXACT_CODE = "exact_credit_code"
MATCH_EXACT_HASH = "exact_contact_hash"
MATCH_NAME = "normalized_name"
MATCH_FUZZY = "fuzzy_name"
MATCH_DOMAIN = "same_domain"

FUZZY_THRESHOLD = 0.60
FUZZY_TOP_N = 10
AI_LOW, AI_HIGH = 0.60, 0.90


class FakeLLM:
    """被测模型桩：只计数，不做真判断。

    AC2 要求「信用代码相同的两条被标为 exact，测试断言 FakeLLM 调用次数为 0」。
    所以召回层必须完全绕开模型；模型只在 needs_ai=True 的候选上才被调用（由上层决定）。
    """

    def __init__(self):
        self.calls = 0
        self.seen = []

    def judge(self, a, b):
        self.calls += 1
        self.seen.append((a.get("id"), b.get("id")))
        # 桩的判定：归一名相同即同一主体
        return N.normalize_name(a.get("name")) == N.normalize_name(b.get("name"))


def _hmac(v: str) -> str:
    """CRM 侧存的是 HMAC 哈希，本函数模拟侧算（不落原文）。"""
    import hashlib
    return hashlib.sha256(("crm-salt::" + (v or "")).encode()).hexdigest()[:32]


def find_duplicate_candidates(lead_id, store, llm=None, explain=None):
    """store: 提供 leads/members/customers 三个列表的任意对象（内存或 PG 适配）。

    返回候选列表，按 (match_rules 优先级, -similarity) 排序。
    """
    me = store.get_lead(lead_id)
    if me is None:
        raise KeyError("lead not found: %s" % lead_id)
    my_norm = N.normalize_name(me.get("name"))
    my_domain = N.main_domain(me.get("website") or "")
    my_phone_h = me.get("contact_phone_hash") or ""
    my_mail_h = me.get("contact_email_hash") or ""
    my_code = (me.get("credit_code") or "").strip()

    candidates = []
    for ctype, rows in store.iter_targets(me.get("org_id")):
        for row in rows:
            if ctype == "lead" and row.get("id") == lead_id:
                continue
            rules = []
            exact = False
            # ① 精确：信用代码
            code = (row.get("credit_code") or "").strip()
            if my_code and code and code == my_code:
                rules.append(MATCH_EXACT_CODE)
                exact = True
            # ① 精确：联系人哈希（只比哈希）
            if my_phone_h and row.get("contact_phone_hash") and row["contact_phone_hash"] == my_phone_h:
                rules.append(MATCH_EXACT_HASH)
                exact = True
            if my_mail_h and row.get("contact_email_hash") and row["contact_email_hash"] == my_mail_h:
                rules.append(MATCH_EXACT_HASH)
                exact = True
            # ② 名称归一
            other_norm = N.normalize_name(row.get("name"))
            same_norm = bool(my_norm) and my_norm == other_norm
            if same_norm and MATCH_NAME not in rules:
                rules.append(MATCH_NAME)
            # ③ 模糊 / 域名
            sim = N.similarity(my_norm, other_norm) if (my_norm and other_norm) else 0.0
            if not exact and not same_norm and sim >= FUZZY_THRESHOLD:
                rules.append(MATCH_FUZZY)
            other_domain = N.main_domain(row.get("website") or "")
            if my_domain and other_domain and my_domain == other_domain:
                if MATCH_DOMAIN not in rules:
                    rules.append(MATCH_DOMAIN)
            if not rules:
                continue
            candidates.append({
                "candidate_type": ctype,
                "candidate_id": row.get("id"),
                "match_rules": rules,
                "similarity": sim,
                "name": row.get("name"),
                "norm": other_norm,
                "_exact": exact,
            })

    # 模糊召回取前 10（按相似度降序）；精确与归一名命中不参与截断（它们本身就是强证据）
    fuzzy_only = [c for c in candidates if not c["_exact"]
                  and MATCH_FUZZY in c["match_rules"] and MATCH_NAME not in c["match_rules"]]
    strong = [c for c in candidates if c not in fuzzy_only]
    fuzzy_only.sort(key=lambda c: (-c["similarity"], str(c["candidate_id"])))
    kept = strong + fuzzy_only[:FUZZY_TOP_N]

    any_exact = any(c["_exact"] for c in kept)
    for c in kept:
        # needs_ai：仅模糊召回 且 整条线索无精确命中 且 相似度在 0.6–0.9
        c["needs_ai"] = bool(
            (not any_exact)
            and (MATCH_FUZZY in c["match_rules"])
            and (MATCH_NAME not in c["match_rules"])
            and (AI_LOW <= c["similarity"] < AI_HIGH)
        )
        c["exact"] = c["_exact"]
        c.pop("_exact", None)

    order = {MATCH_EXACT_CODE: 0, MATCH_EXACT_HASH: 0, MATCH_NAME: 1, MATCH_DOMAIN: 2, MATCH_FUZZY: 3}
    kept.sort(key=lambda c: (min(order.get(r, 9) for r in c["match_rules"]),
                             -c["similarity"], str(c["candidate_id"])))

    # 模型只对 needs_ai 的候选调用；有精确命中的线索一次都不调
    if llm is not None:
        for c in kept:
            if c["needs_ai"]:
                llm.judge(me, {"id": c["candidate_id"], "name": c.get("name")})

    if explain is not None:
        explain.append({"lead_id": lead_id, "scanned": sum(
            1 for _ in store.iter_targets(me.get("org_id")) for _row in _[1]),
            "kept": len(kept)})
    for c in kept:
        c.pop("name", None)
        c.pop("norm", None)
    return kept
