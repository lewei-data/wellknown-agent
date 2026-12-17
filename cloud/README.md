# WellKnown Cloud（cloud/）

WellKnown Cloud 是配套 WellKnown App 的托管云服务：提供带签名的托管模型代理（chat / embedding / rerank / vlm）
与异步文档解析，元数据存放在 RPDSQL 集群，并支持把现有 PostgreSQL（ParadeDB）里的表自动同步到 RPDSQL。

应用侧（Go 后端 + 前端）沿用原有 `weknoracloud` 技术标识，界面与文档统一显示为 **WellKnown Cloud**，
云服务基址由 `WELLKNOWN_CLOUD_BASE_URL`（后端）/ `window.__RUNTIME_CONFIG__.WELLKNOWN_CLOUD_BASE_URL`
（前端 `public/config.js`）/ `VITE_WELLKNOWN_CLOUD_BASE_URL`（构建时）配置，默认 `https://ai.boraydata.com/cloud`。

## 目录

```
cloud/
├── server.py                 # 服务入口：HTTP + 可选内置同步线程
├── sync_cli.py               # PG → RPDSQL 同步 CLI（单轮 / --full / --loop）
├── config.example.json       # 配置样例（复制为 config.json，已在 .gitignore）
├── requirements.txt          # pymysql（必需）、psycopg[binary]（PG 源库）
├── schema/000001_init.up.sql # 云服务元数据表（RPDSQL 兼容 DDL）
├── wkcloud/
│   ├── config.py             # JSON 配置 + 环境变量覆盖
│   ├── signing.py            # 与后端 internal/models/utils/signer.go 对齐的签名/验签
│   ├── store.py              # RpdsqlPool / RpdsqlStore / MemoryStore
│   ├── model_proxy.py        # 模型上游代理（支持 SSE 透传）
│   ├── docreader.py          # 异步文档解析任务 + 内置解析器 / upstream 委托
│   ├── syncing.py            # PG → RPDSQL 同步引擎
│   └── app.py                # HTTP 路由与鉴权
├── systemd/wellknown-cloud.service
└── nginx/wellknown-cloud.conf
```

## 快速开始

```bash
pip install -r cloud/requirements.txt
cp cloud/config.example.json cloud/config.json     # 修改 admin.token、rpdsql_cluster、models、sync
python cloud/server.py --config cloud/config.json
```

本地不接 RPDSQL 时可把 `storage.driver` 设为 `memory`（仅用于联调，数据不持久化）。

健康检查：`curl http://127.0.0.1:9161/healthz`

## 应用侧对接

| 应用侧调用 | WellKnown Cloud 端点 | 说明 |
| --- | --- | --- |
| 凭证校验 | `GET /api/v1/health` | 必须带签名头；无效凭证返回 401 |
| 对话 / 视觉 | `POST /api/v1/chat/completions` | 透传到 `models.chat`（含 `image_url` 且配置了 `models.vlm` 时走 `models.vlm`） |
| 向量 | `POST /api/v1/embeddings` | 透传到 `models.embedding` |
| 重排 | `POST /api/v1/rerank` | 透传到 `models.rerank` |
| 提交解析 | `POST /api/v1/doc/reader` | 返回 202 `{task_id,status,message,created_at}` |
| 轮询解析 | `GET /api/v1/doc/reader/<task_id>` | 返回 `{task_id,status,message,progress,result,error,created_at,updated_at}` |

请求签名与后端 `modelsutils.Sign` 完全一致：

- 头：`X-APPID`、`X-API-Key`（即 AppSecret）、`X-Request-ID`、`X-Timestamp`、`X-Nonce`、`X-Signature`
- 签名串：把 `x-appid / x-api-key / x-request-id / x-timestamp / x-nonce / body`（`body` 为请求体 MD5，空请求体按 `{}`）
  按 key 字典序、RFC3986 编码后 `&` 拼接，取 MD5。
- 校验：APPID 存在且 active → `X-API-Key` 与密钥常量时间比较 → 时间戳偏差 ≤ `signing.clock_skew_seconds` →
  重算签名 → nonce 去重（`signing.nonce_ttl_seconds`，0 表示关闭）。

## 管理 API

管理接口用 `Authorization: Bearer <admin.token>`（环境变量 `WKCLOUD_ADMIN_TOKEN` 可覆盖）；`admin.token` 为空时管理接口关闭。

```bash
# 签发一对 APPID / APPSECRET（填到前端「设置 → WellKnown Cloud」）
curl -sS -X POST http://127.0.0.1:9161/admin/apps \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"app_name":"ai.boraydata.com"}'
# => {"app_id":"wk_...","app_secret":"wks_...", ...}

curl -sS http://127.0.0.1:9161/admin/apps -H "Authorization: Bearer $ADMIN_TOKEN"
curl -sS -X DELETE http://127.0.0.1:9161/admin/apps/<app_id> -H "Authorization: Bearer $ADMIN_TOKEN"
curl -sS http://127.0.0.1:9161/admin/sync/status -H "Authorization: Bearer $ADMIN_TOKEN"
curl -sS http://127.0.0.1:9161/admin/status      -H "Authorization: Bearer $ADMIN_TOKEN"
```

## 配置说明（`config.json`）

| 配置段 | 字段 | 说明 |
| --- | --- | --- |
| `server` | `host` / `port` / `max_body_bytes` | 默认 `0.0.0.0:9161`，请求体上限 64MB |
| `admin.token` | | 管理 API Bearer token；环境变量 `WKCLOUD_ADMIN_TOKEN` |
| `storage` | `driver`（`rpdsql`/`memory`）、`auto_migrate` | 启动时自动创建 `wk_cloud_*` 表（跳过已存在） |
| `rpdsql_cluster` | `aggregator.{host,port}` | **客户端唯一连接入口**（MySQL 协议，默认 `192.168.31.207:13316`） |
| | `leaves[]` | 拓扑清单（`name/host/port`），仅用于 `/admin/status` 展示与巡检，客户端不直连 leaf |
| | `database` / `user` / `password` / `charset` | 默认 `wkcloud` / `wkcloud` / 空；环境变量 `WKCLOUD_RPDSQL_*` 覆盖 |
| | `pool_size` / `connect_timeout_seconds` / `read_timeout_seconds` / `write_timeout_seconds` | 连接池与超时 |
| `signing` | `clock_skew_seconds`、`nonce_ttl_seconds` | 时间戳容忍窗口与 nonce 去重 TTL |
| `models.<cap>` | `upstream_url`、`upstream_model`、`api_key`、`timeout_seconds` | 上游 OpenAI 兼容完整 URL（如 `http://127.0.0.1:9150/g/<token>/v1/chat/completions`）；`upstream_model` 非空时把请求体 `model` 改写成上游模型名（应用侧云模型固定叫 chat/embedding/rerank/vlm）；留空 = 未开通，调用返回 503 |
| `docreader` | `upstream_url` | 可选：现有 docreader HTTP 服务的基址（POST `<url>/read`）；配置后复杂格式（pdf/doc/xls/ppt 等）交给它解析 |
| | `workers` / `max_file_bytes` / `max_url_bytes` / `url_fetch_timeout_seconds` / `upstream_timeout_seconds` | 解析 worker 数、大小上限与超时 |
| `sync` | 见下一节 | |

环境变量覆盖：`WKCLOUD_HOST`、`WKCLOUD_PORT`、`WKCLOUD_ADMIN_TOKEN`、`WKCLOUD_RPDSQL_HOST/PORT/DATABASE/USER/PASSWORD`、
`WKCLOUD_SYNC_PG_DSN`、`WKCLOUD_SYNC_ENABLED`。

## 内置文档解析范围

不配 `docreader.upstream_url` 时使用内置解析器（纯标准库）：

- 文本类：`md` `markdown` `txt` `json` `csv` `tsv` `yaml` `yml` `xml` `log` `toml` `ini` `cfg`
- 网页：`html` `htm`（去 script/style，heading/list 转 Markdown）
- Office Open XML：`docx`（段落文本）、`pptx`（每页文本）、`xlsx`（每 sheet 转 Markdown 表格）
- `pdf`：需要可选依赖 `pypdf`，否则请配置 `docreader.upstream_url`

上传内容（`file_content`，base64）或 `url` 二者其一；任务状态落库 `wk_cloud_doc_tasks`，原始内容只驻留内存队列，
进程重启后未完成任务标记为 failed，由调用方重新提交。

## PG → RPDSQL 自动同步

`sync.enabled=true` 时 `server.py` 启动后台线程（也可用 `sync_cli.py` 单独跑 / 由 cron 或 systemd timer 触发）。

```bash
python cloud/sync_cli.py --config cloud/config.json --once           # 首次自动全量，之后增量
python cloud/sync_cli.py --config cloud/config.json --once --full    # 强制全量 + 对账
python cloud/sync_cli.py --config cloud/config.json --once --table models --table users
```

| 字段 | 说明 |
| --- | --- |
| `sync.source.dsn` | 现有 PG 连接串，如 `postgresql://user:pass@192.168.31.206:5432/WellKnown?sslmode=disable`（PG 只在 Compose 内网，同步进程需部署在 206 上或能访问 5432） |
| `sync.tables` | 要同步的表清单；`["*"]` 或留空表示枚举 `public` 下全部表 |
| `sync.target_database` | 同步写入的 RPDSQL 库；留空 = 与 `rpdsql_cluster.database` 相同 |
| `sync.auto_create_tables` | 目标缺表时按 PG 列类型自动 `CREATE TABLE` |
| `sync.interval_seconds` / `sync.full_sync_interval_seconds` | 增量周期（默认 30s）/ 全量刷新周期（默认 24h） |
| `sync.batch_size` | 每批行数（默认 500） |
| `sync.watermark_column` | 增量水位列（默认 `updated_at`）；表无此列时每周期按主键游标全量刷新 |
| `sync.delete_missing` | 全量刷新后执行对账，删除目标端多出来的主键行（受 `max_reconcile_rows` 默认 200000 限制） |
| `sync.column_renames` | 如 `{"tenants": {"config": "config_json"}}`：RPDSQL 保留字列必须改名 |
| `sync.type_overrides` | 如 `{"tenants.name": "VARCHAR(128)"}`，覆盖自动类型映射 |

同步状态记录在 `wk_cloud_sync_state`（水位、主键游标、累计行数、状态、最后错误），`GET /admin/sync/status` 可查看。

### 同步语义与 RPDSQL 限制

对齐 `docs/rpdsql-mysql-compat-issues.md` 的实测结论，同步引擎只使用已验证可用的写法：

- **幂等写**：`DELETE FROM t WHERE <主键列> = ?` + 全列 `INSERT`，在事务内按批提交；不用 `ON DUPLICATE KEY` / `REPLACE INTO` / 多条件 WHERE。
- **无默认值**：每行显式写入全部列，时间戳由 Python 生成（UTC），不用 `NOW()` / `DEFAULT`。
- **单列主键**：多条件 DELETE 不受支持，复合主键表会被跳过并在状态里报错。
- **保留字**：`user` / `key` / `order` / `config` / `credentials` / `link` 列无法建表，必须 `column_renames`。
- **类型映射**：`uuid→VARCHAR(36)`、`boolean→TINYINT(1)`、`json/jsonb/数组/枚举→LONGTEXT`、`timestamp→DATETIME(6)`、
  `varchar(n)→VARCHAR(n)`（超长转 LONGTEXT）、`numeric→DOUBLE`、`bytea→LONGBLOB`、`date/time→VARCHAR(64)`。
- **增量边界**：按 `(watermark, pk)` 游标翻页；全量之后第一轮增量会重读一次最大水位边界行（幂等）。
- **删除**：默认只同步新增/更新；软删除（`deleted_at` 更新）能通过水位同步，硬删除需开启 `delete_missing` 加全量对账。

## 部署

见 `cloud/systemd/wellknown-cloud.service` 与 `cloud/nginx/wellknown-cloud.conf`：

1. 在 206 准备 venv 并安装 `requirements.txt`，`cloud/config.json` 填好 RPDSQL 与 PG DSN，`admin.token` 用随机值。
2. 在 RPDSQL 集群创建 `wkcloud` 库与账号（如 `CREATE DATABASE wkcloud;` / 现有 `wkuser` 账号可沿用 `wkagent` 时注意 `target_database` 隔离）。
3. `systemctl enable --now wellknown-cloud`（206 上监听 `:9161`）。
4. 208 网关加 `location /cloud/`（见 nginx 片段），`https://ai.boraydata.com/cloud/api/v1/...` 即 WellKnown Cloud 入口；
   SSE 必须关闭 `proxy_buffering` 并放宽 `proxy_read_timeout`。
5. `POST /admin/apps` 签发 APPID/APPSECRET，填到前端「设置 → WellKnown Cloud」。