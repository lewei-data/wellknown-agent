-- WellKnown Cloud 自身元数据表（RPDSQL 5.0.2 兼容写法）
-- 约定：无反引号；表名/列名只用 [a-z0-9_]；单条语句一行并以 ; 结尾；
--       不使用 DEFAULT / NOT NULL / ON DUPLICATE KEY / 生成列；写入时显式给出全部列。
-- 执行方式：cloud/wkcloud/store.py 的 ensure_schema() 逐行切分并跳过已存在的表。

CREATE TABLE wk_cloud_apps (app_id VARCHAR(64) NOT NULL, app_secret VARCHAR(128) NOT NULL, app_name VARCHAR(128), status VARCHAR(16), created_at DATETIME(6), updated_at DATETIME(6), PRIMARY KEY (app_id));
CREATE TABLE wk_cloud_doc_tasks (task_id VARCHAR(64) NOT NULL, app_id VARCHAR(64), status VARCHAR(16), file_name VARCHAR(255), file_type VARCHAR(32), progress DOUBLE, result_json LONGTEXT, error_message LONGTEXT, created_at DATETIME(6), updated_at DATETIME(6), PRIMARY KEY (task_id));
CREATE TABLE wk_cloud_usage (usage_id VARCHAR(64) NOT NULL, app_id VARCHAR(64), capability VARCHAR(32), model_name VARCHAR(64), status_code INT, latency_ms INT, error_message VARCHAR(255), created_at DATETIME(6), PRIMARY KEY (usage_id));
CREATE TABLE wk_cloud_sync_state (table_name VARCHAR(128) NOT NULL, watermark VARCHAR(64), last_pk VARCHAR(512), synced_rows BIGINT, status VARCHAR(16), last_error LONGTEXT, updated_at DATETIME(6), PRIMARY KEY (table_name));