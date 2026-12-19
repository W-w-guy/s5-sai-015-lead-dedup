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

★ 2026-12-19 返工：召回不再写死在这里的 Python 循环里 —— 一律走 `store.recall(me)`：
    · MemoryStore.recall  → Python 逐行算（单测/CI，不依赖数据库）
    · PgStore.recall      → PostgreSQL 16 四条 SQL，模糊段用 pg_trgm 的 `%` 操作符
                            （走 norm_name 上的 GIN trigram 索引）+ similarity() 排序取前 10，
                            召回范围是同 org 下未删除的 lead / member / customer 三类主体
  本文件只做「拿候选 -> 取前 10 -> 打 needs_ai -> 排序 -> 需要时调模型」这一段，
  与存储无关，两个后端行为一致。
"""
from __future__ import annotations

from . import normalize as N
from .store import (MATCH_EXACT_CODE, MATCH_EXACT_HASH, MATCH_NAME, MATCH_FUZZY,
                    MATCH_DOMAIN, FUZZY_THRESHOLD, FUZZY_TOP_N)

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
    """store: 提供 get_lead / recall 的存储（MemoryStore 或 PgStore）。

    返回候选列表，按 (match_rules 优先级, -similarity) 排序。
    """
    me = store.get_lead(lead_id)
    if me is None:
        raise KeyError("lead not found: %s" % lead_id)

    # 召回（候选项从哪来由 store 决定：内存版 Python 逐行、PG 版 pg_trgm SQL）
    candidates = []
    for c in store.recall(me):
        c["exact"] = bool(c.get("exact"))
        candidates.append(c)

    # 模糊召回取前 10（按相似度降序）；精确与归一名命中不参与截断（它们本身就是强证据）
    def _fuzzy_only(c):
        return (not c["exact"]) and (MATCH_FUZZY in c["match_rules"]) \
            and (MATCH_NAME not in c["match_rules"])

    fuzzy_only = [c for c in candidates if _fuzzy_only(c)]
    strong = [c for c in candidates if not _fuzzy_only(c)]
    fuzzy_only.sort(key=lambda c: (-c["similarity"], str(c["candidate_id"])))
    kept = strong + fuzzy_only[:FUZZY_TOP_N]

    any_exact = any(c["exact"] for c in kept)
    for c in kept:
        # needs_ai：仅模糊召回 且 整条线索无精确命中 且 相似度在 0.6–0.9
        c["needs_ai"] = bool(
            (not any_exact)
            and (MATCH_FUZZY in c["match_rules"])
            and (MATCH_NAME not in c["match_rules"])
            and (AI_LOW <= c["similarity"] < AI_HIGH)
        )

    order = {MATCH_EXACT_CODE: 0, MATCH_EXACT_HASH: 0, MATCH_NAME: 1, MATCH_DOMAIN: 2, MATCH_FUZZY: 3}
    kept.sort(key=lambda c: (min(order.get(r, 9) for r in c["match_rules"]),
                             -c["similarity"], str(c["candidate_id"])))

    # 模型只对 needs_ai 的候选调用；有精确命中的线索一次都不调
    if llm is not None:
        for c in kept:
            if c["needs_ai"]:
                llm.judge(me, {"id": c["candidate_id"], "name": c.get("name")})

    if explain is not None:
        scanned = (store.count_targets(me.get("org_id"))
                   if hasattr(store, "count_targets") else None)
        explain.append({"lead_id": lead_id, "scanned": scanned, "kept": len(kept)})
    for c in kept:
        c.pop("name", None)
        c.pop("norm", None)
    return kept
