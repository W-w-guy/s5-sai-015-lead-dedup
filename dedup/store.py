# -*- coding: utf-8 -*-
"""存储适配：内存版（默认，零依赖）+ PostgreSQL 版（有 PG 时用真 pg_trgm 与 GIN 索引）。

为什么要有两套：
  · 内存版用于单测与 CI —— 不需要数据库，秒级跑完；
  · PG 版用于 AC3 的「10000 条上 P95 < 300ms + EXPLAIN」—— 只有真库才有执行计划。
两套共用同一份召回逻辑（recall.py），存储层只负责"给我同 org 的候选行"。
"""
from __future__ import annotations

import os

from . import normalize as N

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


class PgStore:
    """PostgreSQL 存储：召回的模糊段走 pg_trgm + GIN 索引，其余规则在 SQL 里筛。"""

    def __init__(self, dsn):
        self.dsn = dsn
        self._pk = None   # PKG 内的连接包装（此处不直接 import pg8000，由调用方注入）

    def connect(self):
        try:
            import pg8000.native as pn
        except Exception as e:      # pragma: no cover
            raise RuntimeError("pg8000 不可用：%s" % e)
        import urllib.parse
        u = urllib.parse.urlparse(self.dsn)
        return pn.Connection(user=u.username or "postgres", password=u.password or "",
                             host=u.hostname or "127.0.0.1", port=u.port or 5432,
                             database=(u.path or "/postgres").lstrip("/"))
