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
- 任一模型缺少 `base_url`；
- `search.enabled=true` 但 `searxng_base_url` 为空。

## 当前状态与待办

已验证（2026-12-10）：

- `agent-gateway.service`（9150）运行中，health/metrics/sessions 鉴权、TTL 清理正常；
- LLM 代理：非流式 200（约 1.7s）、流式 10 个 `data:` 事件 + `[DONE]`，会话与 token 统计入库；
- 范围搜索：`/s/<token>/search` 200，严格模式过滤 8 条站外结果，保留 2 条 `rust-lang.org`，并行抓取 2 个页面快照，耗时约 1.1s；
- 快照读取：`/snap/<id>` 200，`/snap/<id>/raw?url=...` 200；
- 预热：`POST /v1/sessions/conv-test-1/warm` 200，`latency_ms=76`；
- MetaHub 后台接入（2026-12-10）：模型 `local-qwen3-gateway` debug 成功（约 3.3s，`cache_status=hit`）；默认搜索 provider 指向 `mode: open` 的通用范围，连接测试 200；通用查询 10 条结果、约 140ms。

待办：

- 严格范围（`geo`）依赖搜索引擎收录目标域名；当前 `boraydata.com` 在 CN Bing 未收录，返回 0 条属上游索引问题。

## 回滚

```bash
sudo systemctl disable --now agent-gateway
```

把 MetaHub 的模型 `base_url` 与搜索 `base_url` 改回原地址即可；网关不写入 MetaHub 数据库，回滚无数据影响。
