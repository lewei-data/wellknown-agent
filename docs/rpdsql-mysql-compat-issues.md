# RPDSQL MySQL 兼容性待修复清单

面向 RPDSQL 研发侧的问题汇总。用于评估「well known agent（WellKnown）以 RPDSQL 作为主库」的可行性。

- 版本：`5.0.2-RPDSQL`
- 实例：`192.168.31.207:13316`，验证库 `wkagent`（89 张表基线 schema）
- 验证时间：2026-12-11
- 验证方式：`go-sql-driver/mysql` + `gorm.io/driver/mysql` 直连，逐条 SQL 复现；应用侧为 WellKnown 后端（GORM，`DB_DRIVER=rpdsql`）
- 结论：**P0 问题未修复前，本应用无法以 RPDSQL 作为主库运行**；迁移 DDL 本身可以跑通（372 条语句全部成功）

---

## P0：阻断应用运行

### 1. 反引号标识符在 SELECT 列表中解析错误

应用里每一条 GORM 查询都会生成这种 SQL，属于最高优先级。

```sql
CREATE TABLE _b (a INT, b VARCHAR(8));
INSERT INTO _b (a, b) VALUES (1, 'x');

-- 多列反引号列表
SELECT `a`, `b` FROM `_b`;
-- 实际: Error 1054 (42S22): Unknown column ', ' in 'field list'

-- 带表名限定的反引号列
SELECT `_b`.`a` FROM `_b`;
-- 实际: Error 1054 (42S22): Unknown column '_b' in 'field list'

-- 对照组，以下两种可用
SELECT * FROM `_b`;                       -- OK
SELECT * FROM `_b` WHERE `_b`.`a` = 1;    -- OK
```

期望：与 MySQL 一致，反引号包裹的标识符（含逗号分隔的多列、`表.列` 限定形式）都能正确解析。

影响：GORM 的 `Select`、`Pluck`、`Count`、`Preload`、以及大量手写查询全部失败；实测应用启动阶段就死在
`SELECT * FROM vector_stores WHERE vector_stores.deleted_at IS NULL` 之后的模型查询上。

### 2. 建表时带引号的列名会把引号写进列名

```sql
CREATE TABLE t (`a` INT);
SHOW CREATE TABLE t;
-- 实际: CREATE TABLE `t` ( `"a"` INT )   -- 列名字面量是 "a"（含双引号）
SELECT a FROM t;
-- 实际: Error 1064 (42000): Compilation failed: column "a" does not exist

CREATE TABLE t2 ("b" INT);   -- 双引号同样被写进列名
SELECT b FROM t2;
-- 实际: Error 1064 (42000): Compilation failed: column "b" does not exist
```

期望：与 MySQL 一致，`` `a` `` 或 `"a"` 都应得到列名 `a`。

影响：
- 迁移 DDL 只能写裸标识符（我们已改成无反引号），但这与 MySQL 生态的通行写法冲突；
- 更严重的是保留字列名无法绕开，见下一条。

### 3. 保留字不能作为列名，且没有可用的转义手段

```sql
CREATE TABLE k1 (id INT, user VARCHAR(8));
-- 实际: Error 1064 (42000): Compilation failed: syntax error at or near "user"

CREATE TABLE k2 (id INT, config VARCHAR(8));
-- 实际: syntax error at or near "config"

CREATE TABLE k3 (id INT, key VARCHAR(8));
-- 实际: syntax error at or near "8"   （`key` 被当成索引定义开头）

CREATE TABLE k4 (id INT, `user` VARCHAR(8));
-- 实际: 建表“成功”，但列名变成 "user"，后续 SELECT user 报列不存在
```

实测确认会被拒的列名：`user`、`key`、`order`、`config`、`credentials`、`link`。
可作为列名的对照：`position`、`value`、`type`、`status`、`size`、`comment`、`path`、`level`、`interval`、`ref`、`system`、`role`、`source`。

影响：现有 schema 里 `browser_devices`/`browser_pairings`/`custom_agents`/`data_sources`/`im_channels`/
`notifications`/`storage_backends`/`system_settings`/`tenant_sandbox_configs`/`tenants` 共 10 张表因此建不出来。
这些列名在应用代码、以及 Postgres/MySQL 两种主库里都已固定，不可能为 RPDSQL 单独改名。

### 4. 唯一约束不强制

```sql
CREATE TABLE _u (
  id BIGINT NOT NULL AUTO_INCREMENT,
  name VARCHAR(64) NOT NULL,
  _g1 TINYINT GENERATED ALWAYS AS (CASE WHEN deleted_at IS NULL THEN 0 ELSE NULL END) STORED,
  PRIMARY KEY (id), UNIQUE KEY uq_name_live (name, _g1)
);
INSERT INTO _u (name) VALUES ('a');
INSERT INTO _u (name) VALUES ('a');   -- 实际: 成功，产生两行同名记录
```

- 主键是强制的（重复主键插入报 `Error 1062`）；
- `UNIQUE KEY` 不强制，`ON DUPLICATE KEY UPDATE` 的报错信息里也写明了
  `unique constraints are UNENFORCED`。

影响：所有依赖唯一索引做幂等/防重的路径失效（应用里 33 处 `clause.OnConflict`、以及 Postgres 侧
25 个部分唯一索引所表达的"软删后可重建同名记录"语义）。这是数据正确性问题，不是性能问题。

### 5. `ON DUPLICATE KEY UPDATE` 不支持

```sql
INSERT INTO t (id, name) VALUES (1, 'x') ON DUPLICATE KEY UPDATE name = 'x';
-- 实际: Error 1235 ...: ON DUPLICATE KEY UPDATE is not supported by RapidsDB
--       (unique constraints are UNENFORCED); use DELETE followed by INSERT instead.
```

影响：GORM 的 `clause.OnConflict`（`DoNothing` / `DoUpdate` 两种变体）在 MySQL 方言下都生成该语法，
仓库内共 33 处，覆盖系统设置、模型配置、知识库/成员/授权等核心写入路径。
`INSERT IGNORE` 是可用的对照写法。

### 6. 生成列（GENERATED ... STORED）不计算，恒为 NULL

```sql
CREATE TABLE _g (
  id VARCHAR(36) NOT NULL,
  deleted_at DATETIME(6),
  _g1 TINYINT GENERATED ALWAYS AS (CASE WHEN deleted_at IS NULL THEN 1 ELSE 0 END) STORED,
  PRIMARY KEY (id)
);
INSERT INTO _g (id) VALUES ('a');
SELECT _g1 FROM _g;   -- 实际: NULL（期望 1）
```

另外 `IF(1=1,1,0)` 返回 `0`、`IF(1=0,1,0)` 也返回 `0`（即 `IF()` 条件判断结果恒为假），这很可能是同一处表达式求值问题；
`CASE WHEN 1=1 THEN 1 ELSE 0 END` 返回值正确。

影响：部分唯一索引的守卫列方案在执行层失效；任何依赖 `IF()` 的表达式（生成列、查询、INSERT 值）都需要改写。

### 7. INSERT 省略列时，列 DEFAULT 与 NOT NULL 都不生效

```sql
CREATE TABLE _d (
  id INT PRIMARY KEY,
  score DOUBLE NOT NULL DEFAULT 7,
  flag TINYINT(1) NOT NULL DEFAULT 0,
  ts DATETIME(6) DEFAULT CURRENT_TIMESTAMP(6)
);
INSERT INTO _d (id) VALUES (1);
SELECT score, flag, ts FROM _d;
-- 实际: NULL, NULL, NULL
-- 期望: 7, 0, 当前时间
```

预处理语句与文本协议（`InterpolateParams=true`）行为一致，不是驱动侧问题。

影响：所有"插入时省略该列、靠 DEFAULT 兜底"的写入都会落 NULL；`NOT NULL` 也不拦，坏数据不会被发现。

### 8. INSERT 值里的函数不求值，落成 NULL

```sql
INSERT INTO _n (id, v, d) VALUES (4, IF(1=1,'y','n'), NOW(6));
SELECT v, d FROM _n WHERE id = 4;
-- 实际: NULL, NULL

INSERT INTO _n (id, v) VALUES (5, COALESCE(NULL,'z'));
-- 实际: v = NULL
```

影响：应用里 `gorm.Expr("NOW()")`、`gorm.Expr("COALESCE(...)")` 一类写法会静默写空值。

### 9. `LastInsertId` 恒为 0

```go
res, _ := db.Exec("INSERT INTO _ai (name) VALUES (?)", "a")
id, _ := res.LastInsertId()   // 实际: 0（期望自增值）
```

影响：仓库内 13 个自增主键表（`tenants`、`audit_logs`、`embeddings`、`system_settings`、
`tenant_members`、`tenant_api_keys`、`chunks.seq_id`、`knowledge_tags.seq_id` 等）。
GORM 的 `Create` 依赖 `LastInsertId` 回填主键，拿不到就是 ID=0，后续外键/关联写入全部错位。

### 10. 空串与 NULL 等价

```sql
INSERT INTO _n (id, v) VALUES (2, '');
SELECT v FROM _n WHERE id = 2;        -- 实际: NULL（期望空串）
SELECT id FROM _n WHERE v = '';       -- 实际: 0 行
SELECT id FROM _n WHERE v IS NULL;    -- 实际: 命中 NULL 行和空串行
SELECT id FROM _n WHERE v <=> NULL;   -- 实际: 命中所有行（NULL 安全等于解析错误）
```

影响：业务里区分 `""` 与 `NULL` 的判断全部失真（例如 `token_hash <> ''`、`builtin_slug` 的空串语义、
软删判定）。

### 11. 连接层：COM_PING 回包序号不符合协议

```
[mysql] packets.go:68 [warn] unexpected sequence nr: expected 1, got 0
→ commands out of sync. You can't run this command now
```

- `go-sql-driver/mysql` 的 `db.Ping()` 必失败，普通查询正常；
- `gorm.Open` 默认会 Ping（已通过 `DisableAutomaticPing` 绕过）；
- golang-migrate 的 mysql 驱动在建连时 Ping，直接不可用（我们改成了自研顺序迁移器）。

期望：`COM_PING` 的 response 序号按协议返回 1。

---

## P1：迁移与运维脚本会踩到

| 现象 | 复现 | 现状 |
| --- | --- | --- |
| `ADD UNIQUE KEY <name>` 语法不支持 | `ALTER TABLE t ADD UNIQUE KEY uq (a)` | `syntax error at or near "uq"` |
| `ADD UNIQUE INDEX <name>` 语法不支持 | `ALTER TABLE t ADD UNIQUE INDEX uq (a)` | `syntax error at or near "uq"` |
| 可用的等价写法 | `CREATE UNIQUE INDEX uq ON t (a)` / `ALTER TABLE t ADD CONSTRAINT uq UNIQUE (a)` / `ALTER TABLE t ADD UNIQUE (a)` | 均可用 |
| 自增起始值不生效 | `CREATE TABLE t (id BIGINT NOT NULL AUTO_INCREMENT, ...) AUTO_INCREMENT=10000` | 建表成功但首行 id 仍为 1 |
| `ALTER TABLE ... AUTO_INCREMENT = 10000` | 同上 | 执行失败 |
| `DROP KEY` / `DROP PRIMARY KEY` | `ALTER TABLE t DROP KEY ix` / `DROP PRIMARY KEY` | 执行失败（回滚迁移会受影响） |
| `INSERT INTO t VALUES ()` | 空值列表插入 | 语法错误 |
| `REPLACE INTO` | `REPLACE INTO t (id, name) VALUES (1,'x')` | 报 1062，等价于 INSERT 而非替换 |
| `LIMIT offset, count` | `SELECT id FROM t LIMIT 1,2` | 不支持（`LIMIT ? OFFSET ?` 可用） |
| `SHOW TABLES FROM <db>` 忽略库名 | `SHOW TABLES FROM rpdsql` | 返回当前库的表 |
| `information_schema` + `DATABASE()` | `SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE()` | `function database() does not exist` |
| 函数索引/表达式索引 | 依赖 `(metadata->>'x')` 的索引 | 未验证（我们的迁移已跳过） |
| 触发器 | `CREATE TRIGGER` | 未验证（我们的迁移未使用；原 Postgres 侧有 6 个） |
| SELECT 列表里的布尔表达式 | `SELECT deleted_at IS NULL FROM t` | 报错（`Unknown column 'IS'`） |
| HAVING 引用列别名 | `SELECT name, COUNT(*) c FROM t GROUP BY name HAVING c > 0` | `column "c" does not exist` |
| `CAST(... AS DATETIME)` | `SELECT CAST('2026-12-11 10:00:00' AS DATETIME)` | `type datetime does not exist` |
| `SHOW GRANTS` 与实际权限不一致 | `root@'%'` 下 `SHOW GRANTS FOR 'wkbot'@'%'` 只显示 `USAGE` | 实际 DDL 全部放行、DML 全部 1142；权限模型建议对齐 MySQL 语义 |

---

## 已验证可用的能力（无需修改）

- `CREATE/ALTER/DROP TABLE`、`CREATE INDEX`、`CREATE UNIQUE INDEX`、`ALTER TABLE ADD COLUMN`、`ADD COLUMN IF NOT EXISTS`
- 外键声明可建（是否强制未验证；实测插入孤立子行未被拦截）
- 事务（`BEGIN`/`ROLLBACK`）、`multiStatements`
- 数据类型：`JSON`（含 `JSON_EXTRACT`/`JSON_UNQUOTE`）、`DATETIME(6)`、`BIGINT/INT/VARCHAR(n)/LONGTEXT/DOUBLE/TINYINT(1)`
- `UPDATE ... SET col = col + 1` 这类算术表达式更新
- 参数化查询、`IN (?)` 参数展开、`LIMIT ? OFFSET ?`、`LOWER(...) LIKE LOWER(?)`
- 账号：`CREATE USER ... PASSWORD '...'`、`GRANT ALL PRIVILEGES ON db.* TO user` 可用（`root@'%'` 空密码）

---

## 我们这边已做的适配（不需要 RPDSQL 配合的部分）

- 反引号全部去掉的整库基线 DDL：`backend/migrations/mysql/000000_init.up.sql`（89 表 / 258 索引 / 24 外键，372 条语句在 RPDSQL 上全部执行成功）
- 唯一索引统一 `CREATE UNIQUE INDEX` 形式；生成列统一 `CASE WHEN` 写法
- 绕过 `COM_PING`：GORM 关闭自动 Ping，MySQL 方言改用自研顺序迁移器
- 反引号、保留字（第 2、3 条）和唯一约束（第 4 条）无法靠应用侧绕过

---

## 复现脚本说明

以上行为均用 Go 直连复现，关键命令：

```bash
# 连接（root 无密码）
mysql://root:@tcp(192.168.31.207:13316)/wkagent?charset=utf8mb4&parseTime=true&loc=UTC

# 应用侧启动
DB_DRIVER=rpdsql DB_HOST=192.168.31.207 DB_PORT=13316 DB_USER=wkagent DB_NAME=wkagent ./cmd/server
```

如需逐条复现的具体 SQL 与输出，可向我们要探测程序（`rpdsql` 探针集）或直接在 `wkagent` 库重放文中的 SQL 片段。
