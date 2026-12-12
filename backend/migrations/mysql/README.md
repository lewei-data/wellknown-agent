# migrations/mysql —— MySQL / RPDSQL 主库迁移集

`DB_DRIVER=mysql` 或 `DB_DRIVER=rpdsql`（MySQL 协议别名）时，`initDatabase()` 走
`gorm.io/driver/mysql`，迁移由 golang-migrate 的 mysql 驱动执行本目录。

| `DB_DRIVER` | 迁移来源 | 说明 |
| --- | --- | --- |
| `postgres` | `migrations/versioned/` | 默认，144 对增量迁移 |
| `sqlite` | `migrations/sqlite/` | Lite 模式，56 对增量迁移 |
| `mysql` / `rpdsql` | `migrations/mysql/` | 本目录，MySQL 协议（RPDSQL 5.x 实测见下） |

## 当前状态（阶段性）

- `000000_init` 是**整库基线**：把 Postgres 侧 89 张表的现有 schema 机械转译成 MySQL DDL，
  不是 144 个增量迁移的逐条平移。后续变更请在 `000001_xxx` 起继续追加，并同时补 Postgres 侧。
- Go 层的方言分支（`Dialector.Name() == "mysql"`）仍在逐条补齐。启动链路（迁移、内置模型、
  存储后端回填）已按方言分支处理；业务查询里仍残留 Postgres 专有写法
  （`ILIKE`、`->>`、`ON CONFLICT`、`RETURNING`、`FOR UPDATE`、`::text` 等），
  走 RPDSQL 主库时这些路径会失败，属于后续阶段。

## 如何重新生成基线

```bash
# 1. 从 Postgres 现有 schema 导出（结构不要数据）
pg_dump -U <user> -d <db> --schema-only --no-owner --no-privileges > /tmp/pg_schema.sql

# 2. 重新生成 000000_init.up.sql / 000000_init.down.sql
python3 scripts/gen_mysql_baseline.py /tmp/pg_schema.sql
```

转译规则写在脚本头部注释里，核心几条：

- `character varying(n)` → `VARCHAR(n)`，`text` → `LONGTEXT`，`jsonb`/`json` → `JSON`
- `timestamp with/without time zone` → `DATETIME(6)`，`now()` → `CURRENT_TIMESTAMP(6)`
- `boolean` → `TINYINT(1)`，`text`/`JSON` 列的字面量默认值丢弃（MySQL 8.0.13 前不支持）
- `nextval(...)` → `AUTO_INCREMENT`；`uuid_generate_v4()` 默认值丢弃（ID 由应用层生成）
- 部分唯一索引（`WHERE deleted_at IS NULL` 等）→ 生成列 `_gN` + `(原列..., _gN)` 唯一键，
  保持「软删后可重建同名记录」的语义；`_gN` 在谓词为假时为 NULL，MySQL 允许多个 NULL
- 非唯一部分索引 → 丢掉 `WHERE`，保留整列索引
- `tenants` 表 `AUTO_INCREMENT=10000`，与 `DefaultBuiltinModelTenantID` 对齐

## 未等价移植清单

| 对象 | Postgres | MySQL 侧现状 |
| --- | --- | --- |
| 向量索引 | `embeddings` 的 3 个 HNSW + 1 个 BM25 索引 | 不建索引；主库不再承担向量检索，检索走 `RETRIEVE_DRIVER` 指定的独立引擎 |
| JSON 索引 | `gin`（`agent_steps`、`agent_config`、`context_config`、`source_refs` 等） | 不建；按需改成生成列 + 普通索引 |
| 全文/模糊索引 | `to_tsvector`、`gin_trgm_ops`、`text_pattern_ops` | 不建；`LIKE` 前缀查询退化为全表扫描 |
| 函数索引 | `knowledges.metadata->>'external_id'`、`sessions.fork_bootstrap->>'snapshot_id'` | 不建 |
| 触发器 | `trg_chunk_images_*`（chunks→chunk_images 同步）、`trg_wiki_source_attempt_fence`、`trigger_mcp_services_updated_at` | 未移植。chunk_images 同步目前只由应用层写入；attempt fence 的唯一性在 MySQL 侧没有数据库级兜底 |
| CHECK 约束 | `chk_im_channels_session_mode` 等 4 个 | 未移植，由服务层校验 |
| 扩展 | `vector`、`pg_trgm`、`pgcrypto` 等 10 个 | 不适用 |

## RPDSQL 实测兼容性（2026-12-11，5.0.2-RPDSQL，`wkagent` 库）

基础连通性已跑通：`root@'%'` 无密码可建库/建账号，`GRANT ALL PRIVILEGES ON wkagent.*` 可用；
89 张表 + 258 条索引 + 24 个外键共 372 条语句可全部执行成功。

但以下差异会直接卡住应用，属于**厂商侧问题**，需要 RPDSQL 修改：

| # | 现象 | 影响 |
| --- | --- | --- |
| 1 | 反引号多列 SELECT 解析错误：`SELECT \`a\`, \`b\` FROM t` 报 `Unknown column ', '`；`SELECT \`t\`.\`a\` FROM \`t\`` 报 `Unknown column 't'` | GORM 的 `Select`/`Pluck`/`Preload`/计数查询大量使用这种写法，直接失败 |
| 2 | 带引号建列会把引号写进列名：``CREATE TABLE t (`a` INT)`` → 实际列名 `"a"`；双引号同样如此 | 只能用裸标识符建表；`user`/`key`/`order`/`config`/`credentials`/`link` 等保留字不能作列名，本 schema 里有 10 张表因此建不出来 |
| 3 | 唯一约束不强制（重复唯一键不报错），主键强制 | 依赖唯一索引做幂等的路径全部失效；部分唯一索引的 `_gN` 生成列方案在 RPDSQL 上没有意义 |
| 4 | `ON DUPLICATE KEY UPDATE` 不支持（1235，提示 "unique constraints are UNENFORCED"） | GORM `clause.OnConflict`（仓库内 33 处）全部不可用，`INSERT IGNORE` 可用 |
| 5 | STORED 生成列不计算，恒为 NULL | 部分唯一索引守卫失效 |
| 6 | INSERT 省略列时 `DEFAULT` 不生效，`NOT NULL` 也不拦 | 依赖列默认值的写入会出现 NULL |
| 7 | INSERT 里的函数值（`NOW(6)`/`IF()`/`COALESCE()`）不被求值，落成 NULL | 任何 `gorm.Expr("NOW()")` 类写法失效 |
| 8 | `LastInsertId` 恒为 0 | 自增主键表（`tenants`、`audit_logs`、`embeddings` 等 13 处）GORM 插入后拿不到 ID |
| 9 | 空串与 NULL 等价：`INSERT ''` 读回 NULL，`WHERE v = ''` 匹配不到；`<=> NULL` 匹配所有行 | 区分 `""` 与 `NULL` 的业务判断（`token_hash`、`builtin_slug` 等）失真 |
| 10 | `COM_PING` 回包序号错误（期望 1 收到 0） | `go-sql-driver` 的 `Ping()` 必报 `commands out of sync`；`gorm.Open` 需 `DisableAutomaticPing`，golang-migrate 的 mysql 驱动不可用（已改用自己的迁移执行器） |
| 11 | `ALTER TABLE ... AUTO_INCREMENT = 10000` 不支持、建表选项 `AUTO_INCREMENT=10000` 不生效；`ADD UNIQUE KEY <name>` 语法不支持（需 `CREATE UNIQUE INDEX`）；`DROP KEY`/`DROP PRIMARY KEY` 不支持 | 租户自增起点无法对齐 10000；MySQL 侧迁移文件必须避开这些写法 |

实测**可用**的部分：`CREATE/ALTER/DROP TABLE`、`CREATE INDEX`、`CREATE UNIQUE INDEX`、
外键声明（但不强制作业）、事务、`multiStatements`、`JSON` 类型与 `JSON_EXTRACT`/`JSON_UNQUOTE`、
`DATETIME(6)`、`UPDATE SET col = col + 1` 表达式更新、参数化查询、`IN (?)` 展开、`LIMIT ? OFFSET ?`、
`LOWER(...) LIKE LOWER(?)`。

结论：在 RPDSQL 修掉第 1/2/3/4/6/7/8 条之前，本仓库无法以 RPDSQL 作为主库运行；
迁移文件与方言分支的准备工作已就绪，剩余为厂商侧兼容性缺口。

## 迁移文件写法约定（MySQL 侧）

- 不使用反引号（RPDSQL 会把引号写进列名）；表名/列名只用 `[a-z0-9_]`，避开保留字
- 唯一索引统一用 `CREATE UNIQUE INDEX name ON t (cols)`
- 生成列用 `CASE WHEN ... THEN ... ELSE ... END`（RPDSQL 不支持 `IF()`）
- 单条语句写在一行内以 `;` 结尾（自研迁移器按行尾分号切分，且 RPDSQL 不支持存储过程）
