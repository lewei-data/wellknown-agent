-- WellKnownBot schema v1 (RPDSQL, MySQL protocol)
--
-- Conventions
--   * every timestamp is BIGINT epoch milliseconds (UTC); no DATETIME, no server timezone
--   * table/column names are stable API: the Rust crates read them by name
--   * utf8mb4 everywhere; URLs are stored both raw (for humans) and hashed (for joins)
--
-- Verified against RPDSQL 5.0.2 (192.168.31.207:13316, 2026-12-11):
--   * PRIMARY KEY / UNIQUE KEY are accepted but NOT enforced on rowstore tables;
--     a duplicate insert produces a second row. Idempotency therefore uses
--     delete-then-insert per segment in mysql_db.rs, not ON DUPLICATE KEY.
--   * BIGINT UNSIGNED is normalised to signed BIGINT; 64-bit hashes are cast to i64.
--   * rejected syntax: VALUES(col) in ON DUPLICATE, INSERT IGNORE, prefix index
--     target(191), and `shard` as a column name (renamed shard_id).
--   * JSON columns are accepted.
--   * PARTITION BY is not used: every unique key of a partitioned table would
--     have to contain the partition column, which weakens uk_seg_seq anyway.
--
-- This file is intentionally free of ON DUPLICATE KEY / INSERT IGNORE so it can
-- be replayed on RPDSQL without surprises.

CREATE TABLE IF NOT EXISTS wkb_meta (
  k   VARCHAR(64)  NOT NULL,
  v   VARCHAR(255) NOT NULL,
  PRIMARY KEY (k)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='schema version and one-off markers';

DELETE FROM wkb_meta WHERE k = 'schema_version';
INSERT INTO wkb_meta (k, v) VALUES ('schema_version', '1');

-- ---------------------------------------------------------------- discovery

CREATE TABLE IF NOT EXISTS crawl_host (
  host              VARCHAR(255) NOT NULL,
  registrable       VARCHAR(255) NOT NULL,
  authority         TINYINT      NOT NULL DEFAULT 0,   -- 4/3/2/1/0/-1, same scale as gateway
  tier              TINYINT      NOT NULL DEFAULT 3,   -- 1 daily .. 4 monthly
  next_at           BIGINT       NOT NULL DEFAULT 0,
  inflight          TINYINT      NOT NULL DEFAULT 0,   -- 0/1, cheap mutual exclusion
  lease_owner       VARCHAR(64)  NULL,
  lease_until       BIGINT       NOT NULL DEFAULT 0,
  interval_ms       BIGINT       NOT NULL DEFAULT 86400000,
  robots_sha        CHAR(64)     NULL,
  robots_at         BIGINT       NULL,
  robots_blocks_ai  TINYINT      NOT NULL DEFAULT 0,   -- GPTBot/ClaudeBot/... disallowed
  err_streak        INT          NOT NULL DEFAULT 0,
  ok_streak         INT          NOT NULL DEFAULT 0,
  last_status       SMALLINT     NULL,
  created_at        BIGINT       NOT NULL,
  updated_at        BIGINT       NOT NULL,
  PRIMARY KEY (host),
  KEY idx_due (next_at),
  KEY idx_registrable (registrable)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='per-host crawl policy and lease';

CREATE TABLE IF NOT EXISTS crawl_task (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  domain       VARCHAR(255)    NOT NULL,
  url          VARCHAR(2048)   NOT NULL,
  url_hash     BIGINT UNSIGNED NOT NULL,
  priority     INT             NOT NULL DEFAULT 100,
  state        VARCHAR(16)     NOT NULL DEFAULT 'queued', -- queued|leased|done|dead
  attempts     INT             NOT NULL DEFAULT 0,
  lease_owner  VARCHAR(64)     NULL,
  lease_until  BIGINT          NOT NULL DEFAULT 0,
  next_at      BIGINT          NOT NULL DEFAULT 0,
  last_status  SMALLINT        NULL,
  created_at   BIGINT          NOT NULL,
  updated_at   BIGINT          NOT NULL,
  PRIMARY KEY (id),
  KEY idx_pick (state, next_at),
  KEY idx_domain (domain),
  KEY idx_hash (url_hash)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='URL frontier; leased with affected_rows=1';

-- ---------------------------------------------------------------- storage manifest

CREATE TABLE IF NOT EXISTS segment_manifest (
  seg_id     CHAR(26)        NOT NULL,           -- ULID
  kind       VARCHAR(8)      NOT NULL DEFAULT 'warc',
  path       VARCHAR(512)    NOT NULL,           -- path under SEFS root
  bytes      BIGINT UNSIGNED NOT NULL DEFAULT 0,
  records    INT UNSIGNED    NOT NULL DEFAULT 0,
  crc32      BIGINT UNSIGNED NOT NULL DEFAULT 0, -- crc32 of all record frames
  first_at   BIGINT          NOT NULL,
  last_at    BIGINT          NOT NULL,
  state      VARCHAR(16)     NOT NULL DEFAULT 'open', -- open|sealed|committed|gc
  owner      VARCHAR(64)     NOT NULL DEFAULT '',
  created_at BIGINT          NOT NULL DEFAULT 0,
  PRIMARY KEY (seg_id),
  KEY idx_state (state, last_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='segment commit protocol: open->sealed->committed';

CREATE TABLE IF NOT EXISTS page_version (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  domain       VARCHAR(255)    NOT NULL,
  url_hash     BIGINT UNSIGNED NOT NULL,
  url          VARCHAR(2048)   NOT NULL,
  fetched_at   BIGINT          NOT NULL,
  http_status  SMALLINT        NOT NULL,
  mime         VARCHAR(128)    NOT NULL,
  bytes        INT UNSIGNED    NOT NULL,
  content_sha  CHAR(64)        NOT NULL,
  ref_sha      CHAR(64)        NULL,             -- non-NULL: body identical to this sha, row is a metadata update only
  title        VARCHAR(512)    NOT NULL DEFAULT '',
  lang         VARCHAR(16)     NOT NULL DEFAULT '',
  text_len     INT UNSIGNED    NOT NULL DEFAULT 0,
  simhash      BIGINT UNSIGNED NOT NULL DEFAULT 0,
  flags        INT UNSIGNED    NOT NULL DEFAULT 0,
  seg_id       CHAR(26)        NULL,
  seq          INT UNSIGNED    NOT NULL DEFAULT 0,
  seg_offset   BIGINT UNSIGNED NOT NULL DEFAULT 0,
  seg_len      INT UNSIGNED    NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  UNIQUE KEY uk_seg_seq (seg_id, seq),
  KEY idx_url_time (url_hash, fetched_at),
  KEY idx_domain_time (domain, fetched_at),
  KEY idx_sha (content_sha)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='one row per (url, change); dedup by content_sha';

-- ---------------------------------------------------------------- GEO / AEO audit

CREATE TABLE IF NOT EXISTS geo_target (
  domain      VARCHAR(255) NOT NULL,
  brand       VARCHAR(255) NOT NULL DEFAULT '',
  home_url    VARCHAR(1024) NOT NULL,
  tier        TINYINT      NOT NULL DEFAULT 3,
  enabled     TINYINT      NOT NULL DEFAULT 1,
  created_at  BIGINT       NOT NULL,
  updated_at  BIGINT       NOT NULL,
  PRIMARY KEY (domain),
  KEY idx_tier (enabled, tier)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='curated enterprise site list';

CREATE TABLE IF NOT EXISTS geo_audit (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  domain           VARCHAR(255)    NOT NULL,
  url              VARCHAR(2048)   NOT NULL,
  url_hash         BIGINT UNSIGNED NOT NULL,
  scanned_at       BIGINT          NOT NULL,
  score            TINYINT         NOT NULL,   -- 0..100
  grade            VARCHAR(2)      NOT NULL,   -- A/B/C/D
  s_discover       TINYINT         NOT NULL,   -- 0..20
  s_agent          TINYINT         NOT NULL,   -- 0..20 Agent Card / MCP
  s_semantic       TINYINT         NOT NULL,   -- 0..20 schema.org / JSON-LD
  s_extract        TINYINT         NOT NULL,   -- 0..20 SSR text / FAQ
  s_authority      TINYINT         NOT NULL,   -- 0..10
  s_somv           TINYINT         NOT NULL,   -- 0..10 share of model voice
  has_agent_card   TINYINT         NOT NULL DEFAULT 0,
  has_llms_txt     TINYINT         NOT NULL DEFAULT 0,
  has_org_schema   TINYINT         NOT NULL DEFAULT 0,
  has_faq_schema   TINYINT         NOT NULL DEFAULT 0,
  ssr_text_len     INT             NOT NULL DEFAULT 0,
  robots_blocks_ai TINYINT         NOT NULL DEFAULT 0,
  detail           JSON            NULL,
  improvement      JSON            NULL,
  PRIMARY KEY (id),
  KEY idx_domain_time (domain, scanned_at),
  KEY idx_score (scanned_at, score)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='one row per audit run';

-- ---------------------------------------------------------------- learning signals

CREATE TABLE IF NOT EXISTS interest_event (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  kind        VARCHAR(32)     NOT NULL,  -- chat_query|kb_ref|click|manual|gsc_import
  target      VARCHAR(255)    NOT NULL,  -- query text, URL or domain
  weight      INT             NOT NULL DEFAULT 1,
  created_at  BIGINT          NOT NULL,
  PRIMARY KEY (id),
  KEY idx_target (target, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='interest -> crawl priority decay source';

-- ---------------------------------------------------------------- rollups (precomputed, cheap to query)

CREATE TABLE IF NOT EXISTS domain_stat_daily (
  dt         INT UNSIGNED NOT NULL,   -- yyyymmdd
  domain     VARCHAR(255) NOT NULL,
  fetched    INT UNSIGNED NOT NULL DEFAULT 0,
  ok         INT UNSIGNED NOT NULL DEFAULT 0,
  err        INT UNSIGNED NOT NULL DEFAULT 0,
  changed    INT UNSIGNED NOT NULL DEFAULT 0,
  new_urls   INT UNSIGNED NOT NULL DEFAULT 0,
  bytes      BIGINT UNSIGNED NOT NULL DEFAULT 0,
  avg_ms     INT UNSIGNED NOT NULL DEFAULT 0,
  PRIMARY KEY (dt, domain),
  KEY idx_domain (domain, dt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS geo_score_daily (
  dt          INT UNSIGNED NOT NULL,
  domain      VARCHAR(255) NOT NULL,
  score       TINYINT      NOT NULL,
  grade       VARCHAR(2)   NOT NULL,
  s_discover  TINYINT      NOT NULL,
  s_agent     TINYINT      NOT NULL,
  s_semantic  TINYINT      NOT NULL,
  s_extract   TINYINT      NOT NULL,
  s_authority TINYINT      NOT NULL,
  s_somv      TINYINT      NOT NULL,
  PRIMARY KEY (dt, domain),
  KEY idx_domain (domain, dt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ---------------------------------------------------------------- index builds (P2)

CREATE TABLE IF NOT EXISTS index_manifest (
  shard_id    SMALLINT UNSIGNED NOT NULL,
  generation  BIGINT UNSIGNED   NOT NULL,
  base_seg    CHAR(26)          NOT NULL DEFAULT '',
  built_at    BIGINT            NOT NULL,
  doc_cnt     BIGINT UNSIGNED   NOT NULL DEFAULT 0,
  bytes       BIGINT UNSIGNED   NOT NULL DEFAULT 0,
  state       VARCHAR(16)       NOT NULL DEFAULT 'building', -- building|live|retired
  PRIMARY KEY (shard_id, generation),
  KEY idx_live (shard_id, state)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='immutable Tantivy generations per shard';
