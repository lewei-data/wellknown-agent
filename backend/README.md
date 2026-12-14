# 后端（WellKnown Go 服务，迁移版）

从 `/opt/sefs/MetaHub`（v0.9.1）完整迁移的 Go 后端，包含服务入口、业务代码、数据库迁移、docreader 与 Docker 构建文件。

## 目录

```
backend/
├── cmd/                 # 服务入口（server 等）
├── internal/            # 业务代码
├── config/              # 默认配置与提示词模板
├── migrations/          # Postgres 数据库迁移
├── docreader/           # 文档解析 gRPC 服务（Python）
├── docker/              # Dockerfile.app / Dockerfile.docreader
├── scripts/             # 启动与构建脚本
├── client/ packages/    # 客户端与公共包
├── mcp-server/          # MCP 服务端
├── docs/                # Swagger 文档（Go embed）
├── website-docs/        # 产品文档 Markdown（Go embed）
├── go.mod / go.sum
├── docker-compose.yml   # 上游编排参考
└── bin/WeKnora          # 本地构建产物（不入库）
```

未迁移：`frontend/`（已在项目根）、`cli/`、`miniprogram/`、`geo/`、`examples/`、站点整站资源。
`.env` 含数据库与 Redis 口令，未入库；运行时通过外部文件注入。

## 构建

要求 Go 1.26（`go.mod` 的 `go 1.26.0`）。本机 `snap` 版 Docker 不能把 `/opt/sefs` 作为 bind source，构建前先复制到 `$HOME`：

```bash
rsync -a --delete /opt/sefs/wellknown-agent/backend/ ~/wka-build/
docker run --rm -v ~/wka-build:/src -v wka-go-mod:/go/pkg/mod -w /src \
  -e GOPROXY=https://goproxy.cn,direct \
  docker.1panel.live/library/golang:1.26-bookworm bash -c '
    apt-get update -qq && apt-get install -y -qq libsqlite3-dev &&
    go build -o bin/WeKnora ./cmd/server'
```

注意两点：

- `docreader/proto/docreader.pb.go` 由 protoc-gen-go v1.36.12 生成，`go.mod` 已把运行时对齐到 `google.golang.org/protobuf v1.36.12`；若升级生成器，需同步升级运行时，否则启动时会在 proto 初始化阶段 panic。
- 需要 `libsqlite3-dev`（`sqlite-vec` 走 CGO）。

## 运行

当前部署为独立容器，复用现有 Postgres / Redis / docreader 与 `weknora_data-files` 数据卷。内置智能体配置、提示词模板、迁移目录和 Obsidian 目录均以 bind mount 方式挂入，改完配置只需重启容器，不必重建镜像：

```bash
docker run -d --restart unless-stopped --name wellknown-agent-app \
  --network weknora_metahub-network \
  --env-file ~/wka-build/.env \
  -p 192.168.31.206:18082:8080 \
  -v ~/wka-runtime/WeKnora:/app/WeKnora \
  -v ~/wka-runtime/migrations:/app/migrations:ro \
  -v /home/boray/metahub-binds/config.yaml:/app/config/config.yaml \
  -v ~/wka-runtime/config/builtin_agents.yaml:/app/config/builtin_agents.yaml:ro \
  -v ~/wka-runtime/config/prompt_templates:/app/config/prompt_templates:ro \
  -v /mnt/sefs/conring/users/18911789286/obsidian:/data/obsidian \
  -v weknora_data-files:/data/files \
  -v weknora_docreader-auth:/run/docreader-auth:ro \
  docker.1panel.live/wechatopenai/weknora-app:v0.9.1
```

- 宿主机是 Ubuntu 24.04（glibc 2.39），运行镜像是 Debian bookworm（glibc 2.36）。二进制必须在 `golang:1.26-bookworm` 内构建，否则启动时报 `GLIBC_2.38 not found`。
- `/data/obsidian` 是内置「Obsidian 笔记」智能体的默认 vault 路径；写入权限跟随宿主机目录权限，容器内以 root 运行。
- 同步/知识库结构依赖 `migrations/versioned`，挂载后启动日志不再出现 `no migration found for version ...`。

验证：

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18082/api/v1/auth/config
curl -s -o /dev/null -w '%{http_code}\n' https://ai.boraydata.com/agent/api/v1/auth/config
```

208 网关 `/agent/api/`、`/agent/files`、`/agent/r/`、`/agent/mcp/` 均已指向 `192.168.31.206:18082`；`/kb/` 继续使用旧栈。

## 与旧栈的关系

- 旧栈（`WellKnown-app` / `WellKnown-frontend`）保持不变，`/kb/` 继续使用。
- 新旧后端共用同一套 Postgres 与 `weknora_data-files`，数据一致。
- 回滚：把 208 上 `/agent/api/` 的 `proxy_pass` 改回 `18080`，`nginx -s reload` 即可。
