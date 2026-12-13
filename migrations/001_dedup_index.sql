-- 001 线索查重：归一名 + pg_trgm GIN 索引
-- 单子要求：「为归一名建 pg_trgm GIN 索引并写迁移」

CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 三类主体统一放一张表（lead/member/customer），用 candidate_type 区分，
-- 这样一次索引覆盖三类召回范围，不用维护三份索引。
CREATE TABLE IF NOT EXISTS dedup_subject (
  id                 text PRIMARY KEY,
  org_id             text NOT NULL,
  candidate_type     text NOT NULL CHECK (candidate_type IN ('lead','member','customer')),
  name               text NOT NULL,
  norm_name          text NOT NULL,          -- 由应用层 normalize_name() 写入
  credit_code        text,
  contact_phone_hash text,                   -- CRM 只存哈希，本单只比对哈希
  contact_email_hash text,
  website            text,
  deleted_at         timestamptz
);

-- 归一名的 trigram GIN 索引：模糊召回走它
CREATE INDEX IF NOT EXISTS idx_dedup_subject_norm_trgm
  ON dedup_subject USING gin (norm_name gin_trgm_ops);

-- 精确匹配与 org 过滤的普通索引
CREATE INDEX IF NOT EXISTS idx_dedup_subject_org_norm
  ON dedup_subject (org_id, norm_name);
CREATE INDEX IF NOT EXISTS idx_dedup_subject_org_code
  ON dedup_subject (org_id, credit_code);
CREATE INDEX IF NOT EXISTS idx_dedup_subject_org_phone
  ON dedup_subject (org_id, contact_phone_hash);
CREATE INDEX IF NOT EXISTS idx_dedup_subject_org_mail
  ON dedup_subject (org_id, contact_email_hash);

COMMENT ON INDEX idx_dedup_subject_norm_trgm IS
  '归一名 trigram GIN 索引，供 similarity(norm_name, $1) >= 0.6 的模糊召回使用';
