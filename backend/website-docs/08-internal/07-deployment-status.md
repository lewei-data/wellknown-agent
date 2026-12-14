# 部署情况

本页记录当前实际在跑的部署：机器角色、容器、入口、数据和已知问题。命令与挂载细节见[部署与容器运维](/08-internal/02-deployment)。

## 拓扑

```mermaid
flowchart LR
    U["浏览器 / 外部 Agent"] -->|"HTTPS ai.boraydata.com"| GW["208 网关 + TLS"]
    GW -->|"/"| FE["206:18080 WellKnown-frontend"]
    GW -->|"/docs/"| FE
    GW -->|"/kb/"| FE
    GW -->|"/agent/"| AG["206:9140 wellknown-agent 静态服务"]
    GW -->|"/agent/api/*"| API["206:18082 wellknown-agent-app"]
    FE -->|"/api 反代"| APP["206:18081 WellKnown-app"]
    APP --> PG[("PostgreSQL / ParadeDB")]
    APP --> RD[("Redis")]
    APP -->|"gRPC 50051"| DR["docreader"]
    API --> PG
    API --> RD
    API -->|"gRPC 50051"| DR
```

## 机器与职责

| 机器 | 角色 | 说明 |
| --- | --- | --- |
| 192.168.31.206 | 应用与文档主机 | Docker Compose 跑主应用；独立 Go 实例提供 `/agent/api`；systemd 跑 `/agent/` 静态与发现文件服务 |
| 192.168.31.208 | 公网网关 | Nginx 终止 TLS，按路径把 `/`、`/kb/`、`/agent/`、`/docs/` 分发到 206；对外域名为 `ai.boraydata.com` |

## 运行中的服务（206）

| 名称 | 镜像 | 端口 | 状态 |
| --- | --- | --- | --- |
| `WellKnown-frontend` | `wechatopenai/wellknown-ui:v0.9.1` | `192.168.31.206:18080->80` | 运行中，托管 SPA、`/docs/` 与 `/kb/` 子站 |
| `WellKnown-app` | `wechatopenai/weknora-app:v0.9.1` | `127.0.0.1:18081->8080` | healthy |
| `WellKnown-docreader` | `wechatopenai/weknora-docreader:v0.9.1` | `50051`（仅容器网络） | healthy |
| `WellKnown-postgres` | `paradedb/paradedb:v0.25.11-pg17` | `5432`（仅容器网络） | healthy |
| `WellKnown-redis` | `redis:7.0-alpine` | `6379`（仅容器网络） | 运行中 |
| `WellKnown-searxng` | `searxng/searxng:latest` | `127.0.0.1:8888->8080` | 运行中 |
| `wellknown-agent-app` | `wechatopenai/weknora-app:v0.9.1` | `192.168.31.206:18082->8080` | 运行中，`--restart unless-stopped` |
| `wellknown-agent`（systemd） | 本机 Python 静态服务 | `0.0.0.0:9140` | active，托管 `/agent/` 前端与发现文件 |

`wellknown-agent-app` 复用同一套 PostgreSQL、Redis、docreader 和 `weknora_data-files` 卷，因此 `/agent/` 与 `/kb/` 看到的是同一份知识数据。

## 入口与预期状态

| 入口 | 地址 | 预期 |
| --- | --- | --- |
| 主应用 | `https://ai.boraydata.com/` | 200，登录页 / 工作台 |
| 旧知识库入口 | `https://ai.boraydata.com/kb/` | 200，与主应用并行 |
| 智能体入口 | `https://ai.boraydata.com/agent/` | 200（浏览器），未登录跳转登录 |
| 智能体 API | `https://ai.boraydata.com/agent/api/` | 未带认证返回 401 |
| 内部文档 | `https://ai.boraydata.com/docs/` | 200，本文所在站点 |
| 智能体文档 | `https://ai.boraydata.com/agent/docs/` | 200 |
| Agent Card | `https://ai.boraydata.com/agent/.well-known/agent-card.json` | 200，`application/json` |
| 健康检查 | `https://ai.boraydata.com/agent/healthz` | 200 |

内网直连检查：`http://192.168.31.206:18080/` 返回 200，`http://127.0.0.1:18081/` 返回 401 属于正常的未认证响应。

## 数据与挂载

| 数据 | 位置 | 说明 |
| --- | --- | --- |
| 主数据库 | 卷 `weknora_postgres-data` | PostgreSQL / ParadeDB |
| 文件存储 | 卷 `weknora_data-files` | 上传文档与派生文件 |
| docreader 认证 | 卷 `weknora_docreader-auth` | 一次性初始化容器写入 token |
| 配置挂载 | `/home/boray/metahub-binds/` | `config.yaml`、`settings.yml`、`dex-config.yaml`、`init_token.py`；修改源文件后必须同步复制 |
| 源码与静态产物 | `/opt/sefs/MetaHub/`、`/opt/sefs/wellknown-agent/` | 主应用与智能体入口各自独立目录 |

## 发布流程

### 文档站

文档源在 `/opt/sefs/MetaHub/website-docs/`，构建时用 `VITE_DOCS_BASE` 区分挂载基路径：

```bash
cd /opt/sefs/MetaHub/website-docs

# /docs/ 基路径
VITE_DOCS_BASE=/docs/ npm run build:docs

# /kb/docs/ 与 /agent/docs/ 分别重建
VITE_DOCS_BASE=/kb/docs/ npm run build:docs
VITE_DOCS_BASE=/agent/docs/ npm run build:docs
```

产物分别替换到前端容器的 `/usr/share/nginx/html/docs`、`/kb/docs`，以及 `/opt/sefs/wellknown-agent/frontend/dist/docs`。整目录替换前先备份，避免误删同级静态目录。

### 前端

`/agent/` 的前端源码在 `/opt/sefs/wellknown-agent/frontend/`，构建前确认 `VITE_BASE_PATH=/agent/`，构建后整目录替换 `dist/`，保留 `dist/docs/`（文档单独发布）。主应用前端热更新方式见[部署与容器运维](/08-internal/02-deployment)。

## 当前状态与已知问题

| 问题 | 影响 | 处理建议 |
| --- | --- | --- |
| 主应用仍为 v0.9.1 | 新能力靠外围服务叠加 | 升级前先跑解析、检索、Agent 回归 |
| 生产克隆的前端基路径可能与 `/agent/` 不一致 | 直接 `npm run build` 会把资源路径打回根路径 | 统一用发布脚本传 `VITE_BASE_PATH`，构建后检查 `index.html` |
| `/kb/` SPA 外壳与主应用版本可能不同步 | 旧入口样式或路由异常 | 与主应用同批重建，或明确只保留跳转 |
| 文档重建会覆盖手工修补 | 首页 meta 等手工改动丢失 | 手工改动回写到源项目，不直接改构建产物 |
| 网关模型密钥未配置完整 | 部分云模型不可用 | 在网关或应用设置中补齐后重启对应服务 |
| 视频上传依赖后端与 docreader 新镜像 | 线上暂不能解析视频 | 重建后端与 docreader 镜像后再开放入口 |

## 巡检清单

```bash
# 容器与健康
sudo docker ps --format '{{.Names}}\t{{.Status}}' | grep -E 'MetaHub|wellknown'
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.31.206:18080/
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18081/
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.31.206:18082/healthz

# 文档与发现文件
curl -s -o /dev/null -w '%{http_code}\n' https://ai.boraydata.com/docs/08-internal/01-overview.html
curl -s -o /dev/null -w '%{http_code}\n' https://ai.boraydata.com/agent/docs/
curl -s -o /dev/null -w '%{http_code}\n' https://ai.boraydata.com/agent/.well-known/agent-card.json

# 静态服务
systemctl status wellknown-agent --no-pager | head -5
```

## 回退

- 文档：恢复替换前的 `docs` 备份目录，再 `docker restart WellKnown-frontend`。
- 前端：恢复备份的 `dist/` 后重启 `wellknown-agent`；主应用恢复 `frontend` 容器静态目录后重启容器。
- 应用：`down` 当前 compose 项目后，回到 `/home/boray/WellKnown` 启动原栈；数据卷不加 `-v`，保留数据。

## 相关页面

- [部署与容器运维](/08-internal/02-deployment)
- [前端品牌与文档维护](/08-internal/04-frontend-maintenance)
- [建设规划](/08-internal/06-roadmap)
