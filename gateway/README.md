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
- `request_json` 保留首轮 messages，供后续预热接口使用。

## 接入 MetaHub

- 模型：`base_url = http://<网关主机>:9150/g/<llm_token>/v1`，Key 用上游 Key（`auth: passthrough`）。
- 搜索：新建 `searxng` provider，`base_url = http://<网关主机>:9150/s/<scope_token>`。
- 需要把网关主机加入 MetaHub 的 SSRF 白名单。

## 当前状态与待办

- 已上线：`agent-gateway.service`（9150），health/metrics/sessions 鉴权与 TTL 清理均验证通过。
- 搜索链路代码就绪，但本机 SearXNG 未启动（`127.0.0.1:8888`），`/s/*/search` 返回 502。
- 待办：启动 SearXNG、在 MetaHub 新建模型/搜索 provider 做端到端验证、`POST /v1/sessions/<id>/warm`（`request_json` 已具备）。

## 回滚

```bash
sudo systemctl disable --now agent-gateway
```

把 MetaHub 的模型 `base_url` 与搜索 `base_url` 改回原地址即可；网关不写入 MetaHub 数据库，回滚无数据影响。
