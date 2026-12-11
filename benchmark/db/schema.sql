-- Rapids RPDSQL (MySQL 协议兼容) 建表脚本
-- 用法: mysql -h <host> -P <port> -u <user> -p <database> < schema.sql
-- 或由 load_rpdsql.py 自动执行

-- 表1: GEO/AEO/A2A 3000 条扫描基准
CREATE TABLE IF NOT EXISTS geo_benchmark_domain (
  id                  INT          NOT NULL                COMMENT '源数据序号 1-3000',
  host                VARCHAR(255) NOT NULL                COMMENT '主机名(唯一)',
  url                 VARCHAR(512) NOT NULL                COMMENT '探测入口 URL',
  sources             VARCHAR(64)  NOT NULL                COMMENT '来源: llmstxt.cloud / a2aregistry.org',
  expected_llms_txt   TINYINT      NOT NULL DEFAULT 0      COMMENT '源侧是否应存在 llms.txt',
  expected_agent_card TINYINT      NOT NULL DEFAULT 0      COMMENT '源侧是否应存在 agent-card',
  probe_kind          VARCHAR(16)  DEFAULT NULL            COMMENT '实测内容形态: markdown/json/text',
  probe_status        SMALLINT     DEFAULT NULL            COMMENT 'HTTP 状态码',
  probe_ms            INT          DEFAULT NULL            COMMENT '探测耗时(ms)',
  captured            DATE         DEFAULT NULL            COMMENT '采集日期',
  verified_at         DATETIME     DEFAULT NULL            COMMENT '实测时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_host (host),
  KEY idx_sources (sources),
  KEY idx_probe_kind (probe_kind)
) DEFAULT CHARSET=utf8mb4 COMMENT='GEO/AEO/A2A 扫描基准 3000 条';

-- 表2: 国内品牌厂商 211 条专项检测
CREATE TABLE IF NOT EXISTS geo_cn_brand (
  id          INT          NOT NULL                COMMENT '行号 1-211',
  brand       VARCHAR(64)  NOT NULL                COMMENT '品牌名',
  brand_en    VARCHAR(64)  DEFAULT NULL            COMMENT '英文名',
  industry    VARCHAR(32)  DEFAULT NULL            COMMENT '行业',
  host        VARCHAR(255) NOT NULL                COMMENT '域名(唯一)',
  dns_ok      TINYINT      DEFAULT NULL            COMMENT '1=本机可解析 0=本机DNS不可达(非域名无效)',
  home_status VARCHAR(32)  DEFAULT NULL            COMMENT '首页状态码或异常类型',
  title       VARCHAR(512) DEFAULT NULL            COMMENT '首页 title(域名真伪校验)',
  title_match TINYINT      DEFAULT NULL            COMMENT '1=title 与品牌匹配',
  llms_status VARCHAR(32)  DEFAULT NULL            COMMENT 'llms.txt HTTP 状态',
  llms_ok     TINYINT      DEFAULT NULL            COMMENT '1=有效 llms.txt',
  llms_kind   VARCHAR(32)  DEFAULT NULL            COMMENT 'markdown/text/html-app-shell',
  card_status VARCHAR(32)  DEFAULT NULL            COMMENT 'agent-card HTTP 状态',
  card_ok     TINYINT      DEFAULT NULL            COMMENT '1=有效 Agent Card, 211 条全为 0',
  checked_at  DATETIME     DEFAULT NULL            COMMENT '检测时间',
  PRIMARY KEY (id),
  UNIQUE KEY uk_host (host),
  KEY idx_industry (industry),
  KEY idx_llms_ok (llms_ok)
) DEFAULT CHARSET=utf8mb4 COMMENT='国内品牌厂商 llms.txt/agent-card 检测 211 条';
