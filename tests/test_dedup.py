# -*- coding: utf-8 -*-
"""本单专属测试：名称归一、相似度、三级召回与 needs_ai 判定。"""
import pytest

from dedup import normalize as N
from dedup import recall as R
from dedup import store as S


# ---------------- 名称归一（手算） ----------------
@pytest.mark.parametrize("a,b,expect", [
    ("示例科技（华东）有限公司", "示例科技有限公司", True),
    ("示例科技(华东)有限公司", "示例科技（华南）有限责任公司", True),
    ("示例科技集团有限公司", "示例科技有限公司", True),
    ("示例科技股份有限公司", "示例科技", True),
    ("示例  云栈科技 有限公司", "示例云栈科技有限公司", True),
    ("示例云栈科技有限公司", "示例星河传媒有限公司", False),
])
def test_normalize_pairs(a, b, expect):
    assert (N.normalize_name(a) == N.normalize_name(b)) is expect


def test_normalize_must_not_be_empty():
    """归一结果不能为空：删空也能让"所有名字都相同"。"""
    for s in ("示例科技（华东）有限公司", "示例科技集团有限公司", "示例科技有限公司"):
        assert N.normalize_name(s).strip()


def test_normalize_suffix_order():
    """后缀必须从长到短：有限责任公司 -> 剩余不能是 有限。"""
    assert N.normalize_name("示例科技有限公司") == "示例科技"
    assert N.normalize_name("示例科技有限责任公司") == "示例科技"


def test_normalize_nested_brackets():
    assert N.normalize_name("示例科技（华东（新区））有限公司") == "示例科技"


# ---------------- 相似度（trigram Jaccard，与 pg_trgm 同口径） ----------------
def test_similarity_identical():
    assert N.similarity("示例云栈科技", "示例云栈科技") == 1.0


def test_similarity_disjoint():
    assert N.similarity("云栈科技", "完全不同名字") < 0.2


def test_similarity_partial_in_range():
    s = N.similarity("示例云栈科技", "示例云栈科达")
    assert 0.3 < s < 1.0, s


# ---------------- 三级召回 ----------------
def _lead(i, **kw):
    d = {"id": "L%d" % i, "org_id": "O1", "name": "示例云栈科技有限公司",
         "credit_code": "91%016d" % i, "contact_phone_hash": "p%d" % i,
         "contact_email_hash": "e%d" % i, "website": "https://s%d.example" % i,
         "deleted_at": None}
    d.update(kw)
    return d


def test_exact_credit_code():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, credit_code="91%016d" % 1)])
    c = R.find_duplicate_candidates("L1", st)
    assert any(R.MATCH_EXACT_CODE in x["match_rules"] for x in c)
    assert all(x["exact"] for x in c if R.MATCH_EXACT_CODE in x["match_rules"])


def test_exact_phone_hash():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, contact_phone_hash="p1", name="别的公司")])
    c = R.find_duplicate_candidates("L1", st)
    assert any(R.MATCH_EXACT_HASH in x["match_rules"] for x in c)


def test_exact_email_hash():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, contact_email_hash="e1", name="别的公司")])
    c = R.find_duplicate_candidates("L1", st)
    assert any(R.MATCH_EXACT_HASH in x["match_rules"] for x in c)


def test_normalized_name_hit():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, name="示例云栈科技（华东）有限责任公司")])
    c = R.find_duplicate_candidates("L1", st)
    assert any(R.MATCH_NAME in x["match_rules"] for x in c)


def test_same_domain_recalls():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, name="完全不同的名字有限公司",
                                         website="https://www.s1.example/x")])
    c = R.find_duplicate_candidates("L1", st)
    assert any(R.MATCH_DOMAIN in x["match_rules"] for x in c)


def test_deleted_not_recalled():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, deleted_at="2026-01-01")])
    c = R.find_duplicate_candidates("L1", st)
    assert not [x for x in c if x["candidate_id"] == "L2"]


def test_other_org_not_recalled():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, org_id="O2")])
    c = R.find_duplicate_candidates("L1", st)
    assert not [x for x in c if x["candidate_id"] == "L2"]


def test_self_not_recalled():
    st = S.MemoryStore(leads=[_lead(1), _lead(2)])
    c = R.find_duplicate_candidates("L1", st)
    assert not [x for x in c if x["candidate_id"] == "L1"]


# ---------------- needs_ai ----------------
def test_needs_ai_false_when_exact_exists():
    """只要该线索有 exact 命中，所有候选都不 needs_ai。"""
    st = S.MemoryStore(leads=[
        _lead(1), _lead(2, credit_code="91%016d" % 1),
        _lead(3, name="示例云栈科技（华南）有限公司", credit_code="99%016d" % 3)])
    llm = R.FakeLLM()
    c = R.find_duplicate_candidates("L1", st, llm=llm)
    assert all(x["needs_ai"] is False for x in c)
    assert llm.calls == 0


def test_needs_ai_true_for_fuzzy_only():
    # ★ 必须用「归一名不同、但相似度落在 0.6~0.9」的名字：
    #   「示例云栈科技（华南）有限公司」归一后是「示例云栈科技」，与 L1 相同，
    #   走的是 MATCH_NAME（强证据），needs_ai 就永远是 False（实测踩过）。
    st = S.MemoryStore(leads=[_lead(1), _lead(2, name="示例云栈科技发展有限公司")])
    llm = R.FakeLLM()
    c = R.find_duplicate_candidates("L1", st, llm=llm)
    ai = [x for x in c if x["needs_ai"]]
    assert ai, [(x["candidate_id"], x["similarity"]) for x in c]
    assert all(0.60 <= x["similarity"] < 0.90 for x in ai)
    assert llm.calls > 0


def test_no_llm_call_when_llm_none():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, name="示例云栈科技（华南）有限公司")])
    c = R.find_duplicate_candidates("L1", st, llm=None)
    assert isinstance(c, list)


def test_candidate_shape():
    st = S.MemoryStore(leads=[_lead(1), _lead(2, credit_code="91%016d" % 1)])
    c = R.find_duplicate_candidates("L1", st)
    assert c
    for x in c:
        assert set(x) >= {"candidate_type", "candidate_id", "match_rules",
                          "similarity", "needs_ai", "exact"}
        assert x["candidate_type"] in ("lead", "member", "customer")
