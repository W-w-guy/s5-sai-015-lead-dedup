# -*- coding: utf-8 -*-
"""存储适配：内存版（默认，零依赖）+ PostgreSQL 版（真 pg_trgm 模糊召回 + GIN 索引）。

两套存储共用同一套接口，find_duplicate_candidates 只依赖这三个方法：

    get_lead(lead_id)     -> dict | None    取被查的这条线索
    recall(me)            -> list[dict]     召回原始候选（match_rules / similarity / exact）
    count_targets(org_id) -> int            本次召回扫过多少行（explain 用）

★ 2026-12-19 返工（买家退回意见核实属实）：上一版 PgStore 只有 connect()，既没有
  get_lead 也没有 recall —— find_duplicate_candidates 只能吃 MemoryStore，模糊相似度
  是 normalize.similarity() 在 Python 里对同 org 每一行逐个算的，pg_trgm 与 GIN 索引
  根本没在召回路径上；tools/bench_pg.py 的 find_pg 是另写的三段 SQL（不输出
  match_rules / needs_ai，不含官网主域名召回，也只导入了线索一类），量出来的 P95
  不是交付的召回函数。

  本版把召调整体下推到 PostgreSQL 16：
    · 精确段（信用代码 / 电话哈希 / 邮箱哈希） -> 一条 SQL
    · 归一名段（norm_name =）                  -> 一条 SQL（走 (org_id, norm_name) btree）
    · 模糊段（`norm_name % :q` 走 pg_trgm GIN，similarity() 排序取前 10） -> 一条 SQL
    · 官网主域名段（同域）                      -> 一条 SQL
  四条 SQL 都是模块级常量（SQL_EXACT / SQL_NORM / SQL_FUZZY / SQL_DOMAIN），
  bench_pg 的 EXPLAIN 就是在**同一个字符串**上跑出来的，不是另写一份 SQL。
  三类主体（lead / member / customer）在同一张 dedup_subject 表里、用 candidate_type
  区分；召回 SQL 不按 candidate_type 过滤，所以三类都被同一份 GIN 索引覆盖。

内存版（MemoryStore）走同一套规则、在 Python 里逐行算（单测与 CI 不依赖数据库）。
两个后端是否同口径由 verify.py 的「双后端一致性」断言锁住。
"""
from __future__ import annotations

import os

from . import normalize as N

# 模糊召回的阈值与取数（工单原文：pg_trgm 相似度 >= 0.6，取前 10）
FUZZY_THRESHOLD = 0.60
FUZZY_TOP_N = 10
CANDIDATE_TYPES = ("lead", "member", "customer")

# 规则名（store 与 recall 共用；recall 里再导出一次，调用方仍可用 R.MATCH_xxx）
MATCH_EXACT_CODE = "exact_credit_code"
MATCH_EXACT_HASH = "exact_contact_hash"
MATCH_NAME = "normalized_name"
MATCH_FUZZY = "fuzzy_name"
MATCH_DOMAIN = "same_domain"

SCHEMA_PG = """
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE TABLE IF NOT EXISTS dedup_lead (
  id text PRIMARY KEY,
  org_id text NOT NULL,
  name text NOT NULL,
  norm_name text NOT NULL,
  credit_code text,
  contact_phone_hash text,
  contact_email_hash text,
  website text,
  deleted_at timestamptz
);
CREATE INDEX IF NOT EXISTS idx_lead_norm_trgm
  ON dedup_lead USING gin (norm_name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_lead_org_norm
  ON dedup_lead (org_id, norm_name);
"""

# ======================================================================
# PostgreSQL 版召回用的四条 SQL（find_duplicate_candidates 真正执行的就是它们）
# ======================================================================
# 为什么必须拆成四条而不是一个大 OR：合在一个 OR 条件里 planner 只能用
# org_id 的 btree（实测 Rows Removed by Filter: 1857），GIN trigram 索引永远用不上。
# 模糊段必须用 `%` 操作符（pg_trgm 的可索引操作符），不能写 similarity(...) >= 0.6 ——
# 后者是函数调用，走不了 GIN。
_WHERE_SCOPE = """
  AND s.candidate_type IN ('lead', 'member', 'customer')"""

SQL_EXACT = """
SELECT s.id, s.candidate_type, similarity(s.norm_name, :q) AS sim,
       s.name, s.norm_name,
       COALESCE((:code <> '' AND s.credit_code = :code), false)        AS m_code,
       COALESCE((:ph   <> '' AND s.contact_phone_hash = :ph), false)   AS m_phone,
       COALESCE((:mh   <> '' AND s.contact_email_hash = :mh), false)   AS m_mail
FROM dedup_subject s
WHERE s.org_id = :org
  AND s.deleted_at IS NULL
  AND s.id <> :lid
""" + _WHERE_SCOPE + """
  AND (   (:code <> '' AND s.credit_code = :code)
       OR (:ph   <> '' AND s.contact_phone_hash = :ph)
       OR (:mh   <> '' AND s.contact_email_hash = :mh))
"""

SQL_NORM = """
SELECT s.id, s.candidate_type, similarity(s.norm_name, :q) AS sim,
       s.name, s.norm_name
FROM dedup_subject s
WHERE s.org_id = :org
  AND s.deleted_at IS NULL
  AND s.id <> :lid
""" + _WHERE_SCOPE + """
  AND s.norm_name = :norm
"""

# 模糊段：`%` + similarity()。阈值由会话参数 pg_trgm.similarity_threshold 决定
# （PgStore.connect 里设为 0.6），这样 `%` 才能用上 GIN 索引。
SQL_FUZZY = """
SELECT s.id, s.candidate_type, similarity(s.norm_name, :q) AS sim,
       s.name, s.norm_name
FROM dedup_subject s
WHERE s.org_id = :org
  AND s.deleted_at IS NULL
  AND s.id <> :lid
""" + _WHERE_SCOPE + """
  AND s.norm_name <> :norm
  AND NOT (:code <> '' AND s.credit_code = :code)
  AND NOT (:ph   <> '' AND s.contact_phone_hash = :ph)
  AND NOT (:mh   <> '' AND s.contact_email_hash = :mh)
  AND s.norm_name % :q
ORDER BY sim DESC, s.id
LIMIT :topn
"""

# 官网主域名段：与 normalize.main_domain() 同口径（去 scheme -> 截到首个 /?#: -> 去 www.）
SQL_DOMAIN = """
SELECT s.id, s.candidate_type, similarity(s.norm_name, :q) AS sim,
       s.name, s.norm_name
FROM (
  SELECT s2.*
  FROM dedup_subject s2
  WHERE s2.org_id = :org
    AND s2.deleted_at IS NULL
    AND s2.id <> :lid
    AND s2.candidate_type IN ('lead', 'member', 'customer')
    AND :dom <> ''
    AND position(:dom in lower(coalesce(s2.website, ''))) > 0
) s
CROSS JOIN LATERAL (
  SELECT CASE WHEN w.h LIKE 'www.%' THEN substr(w.h, 5) ELSE w.h END AS dom
  FROM (SELECT regexp_replace(
                 regexp_replace(lower(coalesce(s.website, '')), '^[a-z]+://', ''),
                 '[/?#:].*$', '') AS h) w
) d
WHERE d.dom = :dom
"""

# 只用于 EXPLAIN 的「索引可用性对照」：同一条模糊段 SQL 去掉 org 过滤，
# 让 planner 在没有 org 选择性时可自由选择 GIN。**不是生产查询形态**。
SQL_FUZZY_INDEX_PROOF = """
SELECT s.id, s.candidate_type, similarity(s.norm_name, :q) AS sim,
       s.name, s.norm_name
FROM dedup_subject s
WHERE s.deleted_at IS NULL
""" + _WHERE_SCOPE + """
  AND s.norm_name % :q
ORDER BY sim DESC, s.id
LIMIT :topn
"""


class MemoryStore:
    """内存存储。用于单测与无需数据库的场景。"""

    def __init__(self, leads=None, members=None, customers=None):
        self.leads = list(leads or [])
        self.members = list(members or [])
        self.customers = list(customers or [])
        self._idx = {r["id"]: r for r in self.leads}
        for r in self.leads:
            r.setdefault("norm_name", N.normalize_name(r.get("name")))

    def get_lead(self, lid):
        return self._idx.get(lid)

    def iter_targets(self, org_id):
        """返回 [(candidate_type, rows)]。排除已删除线索与本 org 之外的主体。"""
        yield ("lead", [r for r in self.leads
                        if r.get("org_id") == org_id and not r.get("deleted_at")])
        yield ("member", [r for r in self.members if r.get("org_id") == org_id])
        yield ("customer", [r for r in self.customers if r.get("org_id") == org_id])

    def count_targets(self, org_id):
        return sum(len(rows) for _t, rows in self.iter_targets(org_id))

    def recall(self, me):
        """内存版召回：逐行在 Python 里算规则（单测/CI 用，不依赖数据库）。"""
        my_norm = N.normalize_name(me.get("name"))
        my_domain = N.main_domain(me.get("website") or "")
        my_phone_h = me.get("contact_phone_hash") or ""
        my_mail_h = me.get("contact_email_hash") or ""
        my_code = (me.get("credit_code") or "").strip()
        out = []
        for ctype, rows in self.iter_targets(me.get("org_id")):
            for row in rows:
                if row.get("id") == me.get("id"):
                    continue
                rules = []
                exact = False
                # ① 精确：信用代码
                code = (row.get("credit_code") or "").strip()
                if my_code and code and code == my_code:
                    rules.append(MATCH_EXACT_CODE)
                    exact = True
                # ① 精确：联系人哈希（只比哈希）
                if my_phone_h and row.get("contact_phone_hash") == my_phone_h \
                        and MATCH_EXACT_HASH not in rules:
                    rules.append(MATCH_EXACT_HASH)
                    exact = True
                if my_mail_h and row.get("contact_email_hash") == my_mail_h \
                        and MATCH_EXACT_HASH not in rules:
                    rules.append(MATCH_EXACT_HASH)
                    exact = True
                # ② 名称归一
                other_norm = N.normalize_name(row.get("name"))
                same_norm = bool(my_norm) and my_norm == other_norm
                if same_norm:
                    rules.append(MATCH_NAME)
                # ③ 模糊（Python 版 trigram Jaccard，与 pg_trgm 同口径）
                sim = N.similarity(my_norm, other_norm) if (my_norm and other_norm) else 0.0
                if not exact and not same_norm and sim >= FUZZY_THRESHOLD:
                    rules.append(MATCH_FUZZY)
                # ③ 官网主域名
                other_domain = N.main_domain(row.get("website") or "")
                if my_domain and other_domain and my_domain == other_domain:
                    rules.append(MATCH_DOMAIN)
                if not rules:
                    continue
                out.append({
                    "candidate_type": ctype,
                    "candidate_id": row.get("id"),
                    "match_rules": rules,
                    "similarity": sim,
                    "exact": exact,
                    "name": row.get("name"),
                    "norm": other_norm,
                })
        return out


class PgStore:
    """PostgreSQL 存储：召回下推成 SQL，模糊段走 pg_trgm（`%` + GIN）与 similarity()。"""

    COLS = ("id", "org_id", "candidate_type", "name", "norm_name", "credit_code",
            "contact_phone_hash", "contact_email_hash", "website", "deleted_at")

    EXPLAIN_KEYS = {
        "exact": ("lid", "org", "q", "code", "ph", "mh"),
        "norm": ("lid", "org", "q", "norm"),
        "fuzzy": ("lid", "org", "q", "norm", "code", "ph", "mh", "topn"),
        "domain": ("lid", "org", "q", "dom"),
    }

    def __init__(self, dsn, conn=None):
        self.dsn = dsn
        self._conn = conn
        self._session_ready = False

    # ---- 连接 ----
    def connect(self):
        import urllib.parse
        import pg8000.native as pn
        u = urllib.parse.urlparse(self.dsn)
        self._conn = pn.Connection(user=u.username or "postgres", password=u.password or "",
                                   host=u.hostname or "127.0.0.1", port=u.port or 5432,
                                   database=(u.path or "/postgres").lstrip("/"))
        self._apply_session()
        return self._conn

    def _apply_session(self):
        """`%` 操作符用的是会话参数 pg_trgm.similarity_threshold（默认 0.3），
        工单要 0.6 —— 每个连接设一次，不然阈值就悄悄变成 0.3。"""
        self._conn.run("SET pg_trgm.similarity_threshold = %s" % FUZZY_THRESHOLD)
        self._session_ready = True

    @property
    def conn(self):
        if self._conn is None:
            self.connect()
        elif not self._session_ready:
            self._apply_session()
        return self._conn

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None
        self._session_ready = False

    # ---- 取数 ----
    def get_lead(self, lid):
        rows = self.conn.run(
            "SELECT " + ", ".join(self.COLS) + " FROM dedup_subject "
            "WHERE id = :lid AND candidate_type = 'lead'", lid=lid)
        return dict(zip(self.COLS, rows[0])) if rows else None

    def iter_targets(self, org_id):
        """按类型逐组给出行（与 MemoryStore 同形）。召回本身不走这里——
        recall() 用四条 SQL 下推，这里留给对拍与小批量场景。"""
        for ctype in CANDIDATE_TYPES:
            rows = self.conn.run(
                "SELECT " + ", ".join(self.COLS) + " FROM dedup_subject "
                "WHERE org_id = :org AND candidate_type = :t"
                + (" AND deleted_at IS NULL" if ctype == "lead" else ""),
                org=org_id, t=ctype)
            yield (ctype, [dict(zip(self.COLS, r)) for r in rows])

    def count_targets(self, org_id):
        rows = self.conn.run(
            "SELECT count(*) FROM dedup_subject s WHERE s.org_id = :org "
            "AND s.deleted_at IS NULL" + _WHERE_SCOPE, org=org_id)
        return int(rows[0][0]) if rows else 0

    # ---- 参数 ----
    def _params(self, me, keys):
        q = N.normalize_name(me.get("name"))
        allp = {"lid": me.get("id"), "org": me.get("org_id"), "q": q, "norm": q,
                "code": (me.get("credit_code") or "").strip(),
                "ph": me.get("contact_phone_hash") or "",
                "mh": me.get("contact_email_hash") or "",
                "dom": N.main_domain(me.get("website") or ""),
                "topn": FUZZY_TOP_N}
        return {k: allp[k] for k in keys}     # pg8000 不认多余的命名参数

    @staticmethod
    def _merge(found, cid, ctype, sim, name, norm, rules):
        d = found.get(cid)
        if d is None:
            d = {"candidate_type": ctype, "candidate_id": cid, "name": name, "norm": norm,
                 "match_rules": [], "similarity": float(sim or 0.0), "exact": False}
            found[cid] = d
        for r in rules:
            if r not in d["match_rules"]:
                d["match_rules"].append(r)
        sim = float(sim or 0.0)
        if sim > d["similarity"]:
            d["similarity"] = sim
        if any(r in (MATCH_EXACT_CODE, MATCH_EXACT_HASH) for r in d["match_rules"]):
            d["exact"] = True

    # ---- 召回（真 pg_trgm） ----
    def recall(self, me):
        c = self.conn
        found = {}
        # ① 精确段：信用代码 / 电话哈希 / 邮箱哈希
        for row in c.run(SQL_EXACT, **self._params(me, self.EXPLAIN_KEYS["exact"])):
            cid, ctype, sim, name, norm, m_code, m_phone, m_mail = row
            rules = []
            if m_code:
                rules.append(MATCH_EXACT_CODE)
            if m_phone or m_mail:
                rules.append(MATCH_EXACT_HASH)
            self._merge(found, cid, ctype, sim, name, norm, rules)
        # ② 归一名段
        for row in c.run(SQL_NORM, **self._params(me, self.EXPLAIN_KEYS["norm"])):
            cid, ctype, sim, name, norm = row
            self._merge(found, cid, ctype, sim, name, norm, [MATCH_NAME])
        # ③ 模糊段：pg_trgm `%`（GIN）+ similarity() 排序取前 10
        for row in c.run(SQL_FUZZY, **self._params(me, self.EXPLAIN_KEYS["fuzzy"])):
            cid, ctype, sim, name, norm = row
            self._merge(found, cid, ctype, sim, name, norm, [MATCH_FUZZY])
        # ③ 官网主域名段
        if N.main_domain(me.get("website") or ""):
            for row in c.run(SQL_DOMAIN, **self._params(me, self.EXPLAIN_KEYS["domain"])):
                cid, ctype, sim, name, norm = row
                self._merge(found, cid, ctype, sim, name, norm, [MATCH_DOMAIN])
        return list(found.values())

    # ---- EXPLAIN：对「召回真正执行的那条 SQL」出执行计划 ----
    _SQL = {"exact": SQL_EXACT, "norm": SQL_NORM, "fuzzy": SQL_FUZZY, "domain": SQL_DOMAIN}

    def explain(self, lead_id, which="fuzzy", analyze=True):
        me = self.get_lead(lead_id)
        if me is None:
            raise KeyError("lead not found: %s" % lead_id)
        opts = "ANALYZE, BUFFERS, FORMAT TEXT" if analyze else "FORMAT TEXT"
        rows = self.conn.run("EXPLAIN (%s) %s" % (opts, self._SQL[which]),
                             **self._params(me, self.EXPLAIN_KEYS[which]))
        return [r[0] for r in rows]

    def explain_index_proof(self, lead_id, analyze=True):
        """索引可用性对照：同一条模糊段 SQL 去掉 org 过滤后的计划（生产查询不带这条）。"""
        me = self.get_lead(lead_id)
        if me is None:
            raise KeyError("lead not found: %s" % lead_id)
        opts = "ANALYZE, BUFFERS, FORMAT TEXT" if analyze else "FORMAT TEXT"
        rows = self.conn.run("EXPLAIN (%s) %s" % (opts, SQL_FUZZY_INDEX_PROOF),
                             **self._params(me, ("q", "topn")))
        return [r[0] for r in rows]
