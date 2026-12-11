-- RPDSQL (MySQL 协议) 版表结构，与本地 SQLite 对齐
-- 用法: mysql -h 192.168.31.207 -P 13316 -u wkbot -p wkbot < schema_rpdsql.sql
-- 注意: RPDSQL 不强制主键唯一，重导前必须按日期 DELETE

CREATE TABLE IF NOT EXISTS idx_site (
  site_id   VARCHAR(255) NOT NULL COMMENT '站点ID(host)',
  host      VARCHAR(255) NOT NULL,
  root      VARCHAR(255) NOT NULL,
  cohort    VARCHAR(16)  NOT NULL COMMENT 'global/cn',
  sources   VARCHAR(32)  NOT NULL COMMENT 'llms/a2a/both/brand',
  stratum   VARCHAR(32),
  industry  VARCHAR(32),
  brand     VARCHAR(64),
  first_seen VARCHAR(32),
  active    TINYINT DEFAULT 1,
  PRIMARY KEY (site_id)
) DEFAULT CHARSET=utf8mb4 COMMENT='指数面板站点';

CREATE TABLE IF NOT EXISTS idx_score_daily (
  site_id   VARCHAR(255) NOT NULL,
  obs_date  DATE NOT NULL,
  l1        DOUBLE COMMENT 'ADO/AVI',
  l2        DOUBLE COMMENT 'APO/ACI',
  l3        DOUBLE COMMENT 'ATO/ATI',
  l1_json   TEXT,
  l2_json   TEXT,
  l3_json   TEXT,
  rule_version VARCHAR(16),
  PRIMARY KEY (site_id, obs_date)
) DEFAULT CHARSET=utf8mb4 COMMENT='站点三层得分';

CREATE TABLE IF NOT EXISTS idx_index_daily (
  code      VARCHAR(8) NOT NULL COMMENT 'AVI/ACI/ATI',
  obs_date  DATE NOT NULL,
  cohort    VARCHAR(16) NOT NULL COMMENT 'fixed',
  scope     VARCHAR(32) NOT NULL COMMENT 'all/cohort:*/sources:*',
  value     DOUBLE,
  mean      DOUBLE,
  n         INT,
  ci_low    DOUBLE,
  ci_high   DOUBLE,
  PRIMARY KEY (code, obs_date, scope)
) DEFAULT CHARSET=utf8mb4 COMMENT='三层指数日值';

CREATE TABLE IF NOT EXISTS idx_breadth (
  obs_date  DATE NOT NULL,
  cohort    VARCHAR(16) NOT NULL,
  scope     VARCHAR(32) NOT NULL,
  metric    VARCHAR(32) NOT NULL COMMENT 'llms/card/schema/offer/price_text/robots_blocked/pay',
  value     DOUBLE,
  n         INT,
  PRIMARY KEY (obs_date, scope, metric)
) DEFAULT CHARSET=utf8mb4 COMMENT='覆盖率类广度指标';

CREATE TABLE IF NOT EXISTS idx_change_event (
  site_id   VARCHAR(255) NOT NULL,
  path      VARCHAR(128) NOT NULL,
  obs_date  DATE NOT NULL,
  kind      VARCHAR(16) NOT NULL COMMENT 'appear/disappear/modify',
  old_sha   VARCHAR(64),
  new_sha   VARCHAR(64),
  bytes_delta INT,
  summary   VARCHAR(512)
) DEFAULT CHARSET=utf8mb4 COMMENT='声明文件变更事件';
