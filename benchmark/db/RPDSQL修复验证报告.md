# RPDSQL 修复验证报告

- 时间：2026-12-11
- 集群：`192.168.31.207:13316`，`5.0.2-RPDSQL`
- 库：`wkbot`，账号：`wkbot`（root 也可用，空密码）
- 结论：**三个缺陷全部修复，16/16 用例通过；两批真实数据按标准设计重建后一次导入成功，逐行 0 差异。**

## 一、三个缺陷复验

### 缺陷 1：NULL 被存成字符串 'NULL'

| 用例 | 期望 | 实测 | 结果 |
|---|---|---|---|
| COUNT(col)（4 行表，2 行 NULL） | 4,2,2,2,2 | 4,2,2,2,2 | PASS |
| `WHERE d IS NULL` | 命中 id 2,3 | 2,3 | PASS |
| `HEX(d)`（NULL 行） | 不等于 `4E554C4C` | `NULL` | PASS |
| DATE 读回 | 真实日期 / 空 | `2026-12-11` / `''` | PASS |
| `UPDATE SET n = NULL` | COUNT(n)=1，IS NULL 命中 1,2,3 | 一致 | PASS |
| 字符串 `'NULL'` 能否正常存储 | 能，HEX=`4E554C4C`，长度 4 | 一致，且 `s='NULL'` 只命中该行 | PASS |

补充：显式插入字符串 `'NULL'` 与真正的 NULL 已能区分——`s = 'NULL'` 只匹配字面量行，`s IS NULL` 只匹配 NULL 行，`LIKE '%NULL%'` 命中含子串的行。

### 缺陷 2：`checked_at` 等关键字前缀列被静默丢弃

建表 `id, checked_at, unique_id, check_id, constraint_id, fulltext_id, filled_at`：

| 检查项 | 结果 |
|---|---|
| 7 列全部创建 | PASS（`SHOW COLUMNS` 列表完整） |
| 插入/读回 | PASS（日期、字符串、整数均正确） |
| `UPDATE checked_at / unique_id` | PASS |
| NULL 行读回 | 空串（与全局 NULL 表现一致） |

### 缺陷 3：TRUNCATE 后批量 INSERT 不可见

| 步骤 | 期望 | 实测 |
|---|---|---|
| 首次插 500 | 500 | 500 |
| TRUNCATE | 0 | 0 |
| 第 1 批 500 | 500 | 500 |
| 第 2 批 500 | 1000 | 1000 |
| 第 3 批 500 | 1500 | 1500 |
| 第 4 批 500 | 2000 | 2000 |
| 范围/去重 | 1-2000，2000 个不同 id | 一致 |
| 末行内容 | v2000 | v2000 |

同一连接内连续查询即逐批可见，不需要重启。

### DML 回归

| 用例 | 结果 |
|---|---|
| INSERT 20 行 | PASS，rowcount=20 |
| UPDATE ... WHERE 命中 10 行 | PASS，rowcount=10 |
| DELETE ... WHERE 删 5 行 | PASS，rowcount=5 |

## 二、真实业务数据回归

旧表是绕过缺陷的 workaround 结构（`captured VARCHAR(10)`、`scan_at`）。修复后已删除并按标准设计重建：

| 表 | 结构 | 行数 | 校验 |
|---|---|---|---|
| `geo_benchmark_domain` | `captured DATE`、`verified_at DATETIME` | 3000 | host 集合 0 缺失 0 多出，逐行字段 0 差异 |
| `geo_cn_brand` | `checked_at DATETIME` | 211 | 同上 |

- 首次导入一次成功，5 批 × 500 全部落库，无丢批
- `TRUNCATE` + 全量重导再执行一次，仍为 3000 / 211，无重复
- 分布复核：markdown 2386 / json 483 / text 131；`llms_ok=1` 22；`dns_ok=0` 45；`card_ok=1` 0

## 三、本次验证中新发现的问题（不在三个修复范围内）

| 现象 | 实测行为 | 影响与规避 |
|---|---|---|
| **主键/唯一键不强制** | 重复 id 插入无报错，表里落成 2 行；复合 UNIQUE KEY 同样不拦截 | 重导前必须 TRUNCATE。已在 `load_rpdsql.py` 增加"表非空且未加 `--replace` 则中止"保护 |
| **UPDATE SET 不支持表达式** | `SET n = n + 1` 报 `1235 This version of rpdsql doesn't yet support expressions in UPDATE SET` | 在应用层算好新值再写 |
| **结果集 NULL 表现为空串** | `SELECT` 返回 `''` 而非 `None`，`COUNT`/`IS NULL` 逻辑正确 | 客户端判空需兼容 `''` |
| **MIN/MAX 返回浮点字符串** | `MIN(id)` 返回 `'1.000000'` | 取值时按 float 转换 |
| **跨库元数据查询不可靠** | `SHOW TABLES FROM wkbot` 返回空（实际有表）；`information_schema.columns` 的 WHERE 过滤不生效，返回全库列 | 用 `SHOW TABLES`（先 `USE`）/ `SHOW COLUMNS FROM 表` 替代 |
| **升级后账号元数据重置** | `wkbot` 账号丢失，`root` 空密码可登录 | 已重建：`CREATE USER wkbot PASSWORD '12345678'`（**不是** MySQL 的 `IDENTIFIED BY`），建完即可读写 |

## 四、复现

```powershell
cd E:\src2026\wellknown-agent\benchmark\db
python verify_fix.py     # 16 项回归用例，全部隔离表，跑完自动删除
python verify_data.py    # 两批数据 DB vs CSV 全量比对
```

连接参数支持环境变量覆盖：`RPD_HOST` / `RPD_PORT` / `RPD_USER` / `RPD_PASSWORD` / `RPD_DB`。
