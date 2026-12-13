# agent-gateway（Rust 上下文网关）

位于 WellKnown 与 LLM / 搜索上游之间的薄网关，补齐三层能力：LLM 前缀缓存路由（L1）、范围化搜索与快照（L2）、会话归档与导出（L3）。WellKnown 继续负责知识库、RAG、Agent、Wiki、MCP 等业务。

## 路由

| 路径 | 说明 | 鉴权 |
| --- | --- | --- |
| `GET /healthz` | 健康检查、模型列表、TTL | 无 |
| `GET /metrics` | Prometheus 文本指标 | admin Bearer |
| `/g/<llm_token>/v1/*` | OpenAI 兼容反向代理，注入 `prompt_cache_key`、粘性头，透传 SSE | 路径令牌 |
| `GET /s/<scope_token>/search` | 白名单范围搜索，返回 SearXNG 兼容 JSON，附 `snapshot_id` | 路径令牌 |
| `POST /v1/tools/search` | DeepSeek 兼容搜索：结构化结果 + Markdown 可选正文 | Bearer scope token |
| `POST /v1/tools/fetch` | 抓取单页并返回 Markdown 正文 | Bearer scope token |
| `POST /v1/tools/verify` | 多源检索 + 模型判定，返回 supported/refuted/conflicting/insufficient | Bearer scope token |
| `GET /snap/<id>`、`/snap/<id>/raw` | 搜索/网页快照读取 | 快照 ID |
| `GET /v1/sessions`、`/v1/sessions/<id>/export`、`DELETE /v1/sessions/<id>` | 会话归档 | admin Bearer |
| `POST /v1/sessions/<id>/warm` | 复用首轮 messages 发 `max_tokens=1` 预热，需 `session.warm_enabled=true` | admin Bearer |

## 配置与数据

配置与令牌不放在仓库内，当前部署在：

```
/home/boray/agent-gateway/config.json     # 监听 0.0.0.0:9150
/home/boray/agent-gateway/scopes.json     # 搜索白名单
/home/boray/agent-gateway/admin.token     # admin Bearer
/home/boray/agent-gateway/scope.token     # 搜索路径令牌
/home/boray/agent-gateway/data/           # SQLite + 快照
```

示例见 `config.example.json` 与 `scopes.example.json`，部署前必须替换 `admin_token` 与 `path_tokens` / `scope.token`。

## 构建与测试

```bash
cd /opt/sefs/wellknown-agent/gateway
cargo build --release --offline
cargo test --offline
```

## systemd

```bash
sudo cp systemd/agent-gateway.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now agent-gateway
systemctl status agent-gateway
```

服务以 `User=boray` 运行，`Restart=always`，监听 `0.0.0.0:9150`。

## 验证

```bash
curl -s http://127.0.0.1:9150/healthz
TOK=$(cat /home/boray/agent-gateway/admin.token)
curl -s -H "Authorization: Bearer $TOK" http://127.0.0.1:9150/metrics | head
curl -s -H "Authorization: Bearer $TOK" http://127.0.0.1:9150/v1/sessions
curl -s "http://127.0.0.1:9150/s/<scope_token>/search?q=boraydata&format=json"
```

无 admin token 访问 `/metrics`、`/v1/sessions` 返回 401；未知 scope 返回 404；SearXNG 不可达时搜索返回 502 并记录上游 URL。

## 会话清理

- 启动时按 `session.ttl_days` 清理一次过期会话；
- 进程内每 24 小时清理一次，并删除失去会话归属的轮次；
- `request_json` 保留首轮 messages，`POST /v1/sessions/<id>/warm` 可直接复用；
- 预热默认关闭，需在配置里设 `session.warm_enabled=true`。

## 接入 WellKnown

- 模型：`base_url = http://<网关主机>:9150/g/<llm_token>/v1`，Key 用上游 Key（`auth: passthrough`）。
- 搜索：新建 `searxng` provider，`base_url = http://<网关主机>:9150/s/<scope_token>`。
  - 通用网页检索用 `mode: open` 的 scope；站内白名单检索用 `mode: strict` 的 scope。
  - scope 的 `snapshot_depth` 控制页面快照抓取数量，设为 `0` 表示只返回搜索结果、不抓快照（适合只消费标题/摘要的调用方）。
- 联网搜索（Search + Fetch）：新建 `deepseek` provider，把 `base_url` 配成
  `http://192.168.31.206:9150`（设置页「Base URL」），API key 填对应 scope token。
  Search 与 Fetch 都会走网关的 `/v1/tools/*`，不再直连 `api.deepseek.com`。
- 需要把网关主机加入 WellKnown 的 SSRF 白名单（数据库 `system_settings` 的 `ssrf.whitelist`，或环境变量 `SSRF_WHITELIST`）。

## 自建联网服务（/v1/tools）

对齐 DeepSeek Search/Fetch 契约，鉴权统一用 `Authorization: Bearer <scope_token>`，
scope 的 `mode`/`domains` 决定检索范围。

```bash
TOK=<scope token>
curl -s -X POST http://127.0.0.1:9150/v1/tools/search \
  -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' \
  -d '{"query":"...","count":5,"need_content":false}'

curl -s -X POST http://127.0.0.1:9150/v1/tools/fetch \
  -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' \
  -d '{"url":"https://example.com/article"}'

curl -s -X POST http://127.0.0.1:9150/v1/tools/verify \
  -H "Authorization: Bearer $TOK" -H 'Content-Type: application/json' \
  -d '{"claim":"...","count":6}'
```

- Search 返回 `rerank_score`（0–3）、`snippet`、`summary`、`site_name`、`site_icon`、
  `date`、`authority`（0–4，-1 未知）；`need_content=true` 时附带 Markdown 正文。
- 默认抓取前 `tools.enrich_depth` 条结果用于摘要与打分；`need_content=true` 时抓取全部
  `count`（上限 8）。
- Fetch 返回 `{title, content}`，正文为 Markdown，并写入快照供 `/snap/<id>` 读取。
- Verify 先做多查询检索与抓页，再调用 `tools.verify.llm_model`（默认 `llm.default_model`）
  判定证据立场；模型不可用时降级为 `insufficient` 并返回原始证据。
- 限速：`tools.search_qps` / `fetch_qps` 按 scope 计数，`domain_qps` 按目标域名计数；
  429 使用 OpenAI 兼容错误结构。
- 缓存：搜索响应 `search_cache_ttl_seconds`，页面 `page_cache_ttl_seconds`。

## 部署依赖（生产）

本机（206）没有公网出口，搜索与网页快照依赖 208：

| 组件 | 位置 | 说明 |
| --- | --- | --- |
| SearXNG | `192.168.31.208:8888` | 容器 `searxng`，Bing 引擎可用，需开启 JSON 格式 |
| tinyproxy | `192.168.31.208:3128` | 只允许 `192.168.31.206`，供网关抓取快照页面 |
| 模型 | `192.168.31.208:8081/v1` | `qwen3-30b-a3b`，OpenAI 兼容 |

网关配置对应：`search.searxng_base_url = http://192.168.31.208:8888`，`search.snapshot_proxy = http://192.168.31.208:3128`。

部署步骤与配置示例见 [deploy/README.md](deploy/README.md)。

## 启动校验

启动时拒绝以下配置，直接退出并打印原因：

- `admin_token` 为空或仍是 `change-me-admin`；
- `llm.path_tokens` 为空或含 `change_me`；
- `llm.max_concurrent` 或 `search.max_concurrent` 为 0；
- 任一模型缺少 `base_url`；
- `search.enabled=true` 但 `searxng_base_url` 为空；
- `search.snapshot.max_bytes` 或 `search.max_site_clauses` 为 0；
- `search.enabled=true` 但 scopes 文件不存在、没有启用的 scope、或 token 为空/重复/仍是示例值。

## 生产加固

- **并发保护**：`llm.max_concurrent`（默认 64）与 `search.max_concurrent`（默认 32）限制同时处理的请求；饱和时最多等 250ms，仍无许可返回 `503` 并分别计入 `gateway_llm_rejected_total`、`gateway_search_rejected_total`。
- **请求 ID**：透传或生成 `x-request-id`，回写到响应头；LLM 与搜索日志都带 `request_id`、模型/范围、状态、耗时，便于跨服务排障。
- **搜索入参校验**：`q` 最长 512 字符，`language` 仅允许字母、数字、`-`、`_` 且不超过 16 字符，超限返回 `400`。
- **上游故障识别**：SearXNG 返回空结果且 `unresponsive_engines` 非空时，网关重试一次；仍失败返回 `502`，不再伪装成“0 条成功”。
- **快照治理**：启动时清理过期快照，运行中每小时按 TTL 与配额淘汰；`snapshot_depth: 0` 的 scope 不抓页面快照。
- **指标**：在原有计数基础上新增 LLM/搜索累计耗时、搜索结果数、快照页数与并发拒绝数。

## 当前状态与待办

已验证（2026-12-10）：

- `agent-gateway.service`（9150）运行中，health/metrics/sessions 鉴权、TTL 清理正常；
- LLM 代理：非流式 200、流式 SSE 正常，会话与 token 统计入库；带 `x-request-id` 请求可在日志中检索到对应记录；
- 范围搜索：`/s/<token>/search` 200，严格模式正确过滤站外结果，页面快照与读取正常；
- 预热：`POST /v1/sessions/<id>/warm` 200；
- WellKnown 后台接入（2026-12-10）：模型 `local-qwen3-gateway` debug 成功（约 3.3s，`cache_status=hit`）；默认搜索 provider 指向 `mode: open` 的通用范围，连接测试 200；通用查询 10 条结果、约 140ms；
- 生产加固验证：空/超长查询返回 `400`，请求 ID 回写正常，新增指标可见，25 项单元测试通过。

待办：

- 严格范围（`geo`）已增加 sitemap 兜底：SearXNG 过滤后为 0 条时，直接读取白名单域名的 `/sitemap.xml`，抓取前 3 个候选页按关键词打分返回，并复用抓取结果生成快照；sitemap 列表进程内缓存 10 分钟。2026-12-10 实测 `dotwellknown.io` 可返回 2–3 条站内结果（冷启动约 13s，缓存后约 6s）。
- 设置页（网络搜索 → 编辑 SearXNG provider）的「域名白名单」会以 `domains=a.com,*.b.com` 参数随请求下发。严格范围直接覆盖 `scopes.json`；通用范围把它当作自有站点：查询提到域名/品牌词或上游为空时，sitemap 结果会置顶加入候选，即使 `snapshot_depth=0` 也会为注入结果生成快照。保存即生效，无需重启网关。
- 上游 SearXNG 整体超时时不再直接返回 `502`，会先尝试自有站点 sitemap；只有 sitemap 也无结果时才返回上游错误。
- CN Bing 会忽略 `site:` 指令且对新域名收录滞后；sitemap 兜底不依赖上游索引，但只覆盖提供 sitemap 的白名单域名。
- SearXNG 仅依赖 Bing 时偶发解析错误；网关已重试并映射为 `502`，建议后续在 SearXNG 侧增加可用引擎提升成功率。

## 回滚

```bash
sudo systemctl disable --now agent-gateway
```

把 WellKnown 的模型 `base_url` 与搜索 `base_url` 改回原地址即可；网关不写入 WellKnown 数据库，回滚无数据影响。
