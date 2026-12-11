# RPDSQL 入库说明

两批扫描结果已写入柏睿 Rapids RPDSQL 集群。

- 集群：`192.168.31.207:13316`（非默认 3306）
- 库：`wkbot`，账号：`wkbot`
- 服务版本：`5.0.2-RPDSQL`（MySQL 协议兼容，建表实际落为 `CREATE ROWSTORE TABLE`）

## 表

### geo_benchmark_domain — GEO/AEO/A2A 扫描基准 3000 条

| 列 | 类型 | 说明 |
|---|---|---|
| id | INT PK | 源序号 1-3000 |
| host | VARCHAR(255) UK | 主机名 |
| url | VARCHAR(512) | 探测入口 |
| sources | VARCHAR(64) | llmstxt.cloud / a2aregistry.org / 双源 |
| expected_llms_txt | TINYINT | 源侧预期 |
| expected_agent_card | TINYINT | 源侧预期 |
| probe_kind | VARCHAR(16) | markdown / json / text |
| probe_status | SMALLINT | HTTP 状态 |
| probe_ms | INT | 耗时 |
| captured | DATE | 采集日期 |
| verified_at | DATETIME | 实测时间 |

### geo_cn_brand — 国内品牌厂商 211 条

| 列 | 类型 | 说明 |
|---|---|---|
| id | INT PK | 1-211 |
| brand / brand_en / industry | VARCHAR | 品牌与行业 |
| host | VARCHAR(255) UK | 域名 |
| dns_ok | TINYINT | 0 = 本机 DNS 不可达（非域名无效） |
| home_status / title / title_match | — | 首页校验 |
| llms_status / llms_ok / llms_kind | — | llms.txt 检测 |
| card_status / card_ok | — | agent-card 检测（211 条全为 0） |
| checked_at | DATETIME | 检测时间 |

## 重新导入

```powershell
# 两表全量（建表 + 导入）
python load_rpdsql.py --host 192.168.31.207 --port 13316 -u wkbot -p <pwd> --database wkbot

# 只导一张
python load_rpdsql.py ... --only cn

# 清空重导
python load_rpdsql.py ... --replace

# 只建表不导数据
python load_rpdsql.py ... --check-only
```

数据源默认读 `../data/geo_aeo_a2a_3000.csv` 与 `../data/cn_brands_probe.csv`。

## RPDSQL 兼容性备忘

### 已于 2026-12-11 修复（新二进制）

1. ~~DATE/DATETIME/INT 写入 NULL 落成字符串 `'NULL'`~~ → 已修复。`COUNT(col)`、`IS NULL`、`HEX()` 均正确；`captured` 已恢复为 `DATE`。
2. ~~列名 `checked_at` 等关键字前缀列被静默丢弃~~ → 已修复。`checked_at / unique_id / check_id / constraint_id / fulltext_id / filled_at` 均可创建、读写。
3. ~~TRUNCATE 后批量 INSERT 只可见首批~~ → 已修复。同连接连续 4 批 × 500 逐批可见 500/1000/1500/2000，无需重启。

详见 `RPDSQL修复验证报告.md`。

### 仍然存在的限制

1. **主键/唯一键不强制唯一**：重复 id 插入不报错，会落成多行。重导前必须 TRUNCATE；`load_rpdsql.py` 已内置"表非空且未加 `--replace` 则中止"保护。
2. **UPDATE SET 不支持表达式**：`SET n = n + 1` 报 1235，需应用层算好新值。
3. **结果集 NULL 返回空串**：客户端拿到 `''` 而非 `None`，判空要兼容。
4. **MIN/MAX 返回浮点字符串**：如 `'1.000000'`，按 float 转换。
5. **COUNT(*) 经 pymysql 返回字符串**（非 int），格式化用 `%s`。
6. **跨库元数据查询不可靠**：`SHOW TABLES FROM db` 可能返回空；`information_schema` 的 WHERE 过滤不生效。改用先 `USE` 再 `SHOW TABLES` / `SHOW COLUMNS FROM 表`。
7. **建用户语法不同**：`CREATE USER wkbot PASSWORD '12345678'`（不是 MySQL 的 `IDENTIFIED BY`）；`GRANT ... TO` 不支持。
8. `CREATE TABLE` / `DEFAULT CHARSET=utf8mb4` / 列注释 / 表注释 / UNIQUE KEY / 复合唯一键语法均可用（只是约束不强制）。

## 校验结果

- host 集合：benchmark 3000/3000、cn_brand 211/211，缺失 0、多出 0
- 逐行字段比对（host/sources/probe_kind/probe_ms/captured/verified_at 等）：**0 差异**
- benchmark 形态分布：markdown 2,386 / json 483 / text 131
- benchmark 来源分布：llmstxt.cloud 2,515 / a2aregistry.org 483 / 双源 2
- cn_brand：llms_ok=1 共 22，dns_ok=0 共 45，card_ok=1 共 0
- 行业命中：美妆日化 4、服装 3、新能源 3、家电 3、食品饮料 2、医药 2、互联网 1、消费电子 1、汽车 1、制造 1、金融 1
