# agent-gateway（Rust 上下文网关）

位于 MetaHub 与 LLM / 搜索上游之间的薄网关，补齐三层能力：LLM 前缀缓存路由（L1）、范围化搜索与快照（L2）、会话归档与导出（L3）。MetaHub 继续负责知识库、RAG、Agent、Wiki、MCP 等业务。

## 路由

| 路径 | 说明 | 鉴权 |
| --- | --- | --- |
| `GET /healthz` | 健康检查、模型列表、TTL | 无 |
| `GET /metrics` | Prometheus 文本指标 | admin Bearer |
| `/g/<llm_token>/v1/*` | OpenAI 兼容反向代理，注入 `prompt_cache_key`、粘性头，透传 SSE | 路径令牌 |
| `GET /s/<scope_token>/search` | 白名单范围搜索，返回 SearXNG 兼容 JSON，附 `snapshot_id` | 路径令牌 |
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

## 接入 MetaHub

- 模型：`base_url = http://<网关主机>:9150/g/<llm_token>/v1`，Key 用上游 Key（`auth: passthrough`）。
- 搜索：新建 `searxng` provider，`base_url = http://<网关主机>:9150/s/<scope_token>`。
  - 通用网页检索用 `mode: open` 的 scope；站内白名单检索用 `mode: strict` 的 scope。
  - scope 的 `snapshot_depth` 控制页面快照抓取数量，设为 `0` 表示只返回搜索结果、不抓快照（适合只消费标题/摘要的调用方）。
- 需要把网关主机加入 MetaHub 的 SSRF 白名单（数据库 `system_settings` 的 `ssrf.whitelist`，或环境变量 `SSRF_WHITELIST`）。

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
- MetaHub 后台接入（2026-12-10）：模型 `local-qwen3-gateway` debug 成功（约 3.3s，`cache_status=hit`）；默认搜索 provider 指向 `mode: open` 的通用范围，连接测试 200；通用查询 10 条结果、约 140ms；
- 生产加固验证：空/超长查询返回 `400`，请求 ID 回写正常，新增指标可见，19 项单元测试通过。

待办：

- 严格范围（`geo`）依赖搜索引擎收录目标域名；当前 `boraydata.com` 在 CN Bing 未收录，返回 0 条属上游索引问题。
- SearXNG 仅依赖 Bing 时偶发解析错误；网关已重试并映射为 `502`，建议后续在 SearXNG 侧增加可用引擎提升成功率。

## 回滚

```bash
sudo systemctl disable --now agent-gateway
```

把 MetaHub 的模型 `base_url` 与搜索 `base_url` 改回原地址即可；网关不写入 MetaHub 数据库，回滚无数据影响。
