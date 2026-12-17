# wellknown-agent（WellKnown）

> 前端与 agent 发现服务统一入口：`https://ai.boraydata.com/agent/`

## 定位

- **前端**：从 MetaHub 迁移来的完整 Vue SPA（登录、知识库、对话、Agent、Wiki、设置等），按 `/agent/` 重新构建。
- **发现文件**：`/.well-known/agent-card.json`、`llms.txt`、`robots.txt`、`sitemap.xml`。
- **命名**：对外统一 `WellKnown`；中文旧名「同心元」仅保留在文档叙述中。仓库内上游技术标识（`weknora` 模块、镜像、`WEKNORA_*` 环境变量）保留原名；`MetaHub` 仅保留在迁移记录、部署路径与容器名中。
- 旧 `/kb/` 入口保留并行，未做跳转。

## 目录

```
wellknown-agent/
├── server.py                    # 标准库 HTTP 服务：SPA + 发现文件 + 健康检查
├── config.json                  # 端口、对外基址、dist 路径
├── assets/                      # 发现文件（独立于前端构建产物）
│   ├── agent-card.json
│   ├── llms.txt
│   ├── robots.txt
│   └── sitemap.xml
├── frontend/                    # 迁移来的 Vue 3 + Vite 前端
│   ├── src/                     # 页面与组件（品牌已替换，移动端壳已加）
│   └── dist/                    # VITE_BASE_PATH=/agent/ 的构建产物
├── backend/                     # 迁移来的 MetaHub Go 后端（含 docreader、迁移脚本、Dockerfile）
│   ├── cmd/ internal/ config/   # 服务入口、业务代码、配置
│   ├── migrations/              # 数据库迁移
│   ├── docreader/               # 文档解析 gRPC 服务
│   └── docker/                  # 构建镜像用的 Dockerfile
├── cloud/                       # WellKnown Cloud：托管模型代理、文档解析、RPDSQL 存储与 PG 自动同步
│   ├── server.py  sync_cli.py   # 服务入口 / PG→RPDSQL 同步 CLI
│   └── wkcloud/                 # 签名、存储、模型代理、文档解析、同步引擎
├── bin/wellknown-agent          # 启动脚本
└── systemd/wellknown-agent.service
```

## 后端（Go）

`backend/` 是从 MetaHub v0.9.1 全量迁移的 Go 后端，详见 [backend/README.md](backend/README.md)。

- 运行端口：`192.168.31.206:18082`（容器名 `wellknown-agent-app`，`--restart unless-stopped`）
- 复用现有 Postgres / Redis / docreader 与 `weknora_data-files` 数据卷
- 网关 `/agent/api/`、`/agent/files`、`/agent/r/`、`/agent/mcp/` 均已指向该实例；`/kb/` 仍走旧栈
- 构建要求 Go 1.26 与 `libsqlite3-dev`；`go.mod` 的 protobuf 已对齐 `v1.36.12`

## 端点

| 路径（`https://ai.boraydata.com/agent` 前缀下） | 说明 |
| --- | --- |
| `/`（浏览器，`Accept` 含 `text/html`） | 前端入口；未登录由路由守卫跳 `/agent/login` |
| `/?lang=en`（浏览器） | 写入同源 `localStorage.locale` 后打开 `/agent/login` |
| `/`（API，`Accept` 不含 `text/html`） | 返回服务索引 JSON |
| `/login`、`/platform/*`、`/chat/*` 等 | SPA 路由，统一回 `index.html` 由前端接管 |
| `/api/*`、`/files`、`/r/*`、`/mcp/*` | 由 208 网关转发到迁移后的 Go 后端（206:18082） |
| `/healthz` | 健康检查 |
| `/.well-known/agent-card.json`、`/.well-known/agent.json`、`/agent-card.json` | Agent Card |
| `/llms.txt`、`/.well-known/llms.txt` | llms.txt |
| `/robots.txt` | 发现文件目录爬虫策略 |
| `/sitemap.xml` | 发现文件清单 |

## 构建前端

```bash
cd /opt/sefs/wellknown-agent/frontend
VITE_BASE_PATH=/agent/ NODE_OPTIONS=--max-old-space-size=4096 npm run build
```

- `node_modules` 以硬链接复用 `/opt/sefs/MetaHub/frontend/node_modules`；独立部署前改为 `npm ci`。
- 产物在 `frontend/dist/`，`server.py` 按 `dist_dir` 读取；改完前端只需重新构建，不用重启服务。
- 若改了 `server.py` 或 `config.json`：`sudo systemctl restart wellknown-agent`。

## 移动端

- 同 URL 自动识别：UA 含移动关键字或视口 ≤820px 时进入精简壳。
- 精简壳：隐藏常驻侧栏（左上角按钮打开抽屉菜单）、顶部固定 48px 工具栏、默认落点改为 `/platform/creatChat`（对话框，支持文字与语音输入）。
- PC 保持完整布局；复杂操作只在 PC web 上承担。

## 本地运行

```bash
/opt/sefs/wellknown-agent/bin/wellknown-agent
curl -s http://127.0.0.1:9140/healthz
curl -s -H 'Accept: text/html' http://127.0.0.1:9140/ | head
```

端口默认 `9140`，监听 `0.0.0.0`（与 206 其它服务一致）。

## 网关（208 `workbench-root.conf`）

```nginx
location = /agent { return 301 /agent/$is_args$args; }   # 必须保留 query，否则 ?lang= 丢失

location /agent/api/  { proxy_pass http://192.168.31.206:18082/api/;  ... }  # Go 后端容器，仅绑 31 网段
location = /agent/files { proxy_pass http://192.168.31.206:18082/files; ... }
location /agent/r/    { proxy_pass http://192.168.31.206:18082/r/;    ... }
location /agent/mcp/  { proxy_pass http://192.168.31.206:18082/mcp/;  ... }

location /agent/ {
    proxy_pass http://192.168.21.206:9140/;   # SPA + 发现文件，走 21 网段万兆
    ...                                        # gzip 已在 location 内开启
}

location /cloud/ { proxy_pass http://192.168.31.206:9160/; ... }  # WellKnown Cloud（关闭 proxy_buffering，见 cloud/nginx/）
```

API 路由必须关 `proxy_buffering` 并放宽 `proxy_read_timeout`，否则 SSE 对话流会被截断。

## 语言参数

1. 支持 `lang` / `language` / `locale` 三种键名（键名不区分大小写），值支持 `en`、`zh_CN`、`zh-Hant`、`ko`、`fr`、`de`、`es`、`pt`、`ar` 等写法。
2. 按 `frontend/src/i18n/index.ts` 的 `normalizeMainLocale()` 归一为 11 种语言：`zh-CN` / `zh-TW` / `en-US` / `ru-RU` / `ko-KR` / `ja-JP` / `fr-FR` / `de-DE` / `es-ES` / `pt-BR` / `ar-SA`，与 dotwellknown.io 的 11 种语言一致。
3. 语言优先级：URL 参数 > 本地已保存偏好 > 浏览器语言（`navigator.language`）> 部署默认。
4. 页面路径也能带参数，例如 `/agent/login?lang=en`：服务先写同源 `localStorage.locale`，再 302 回去掉参数的同一路径。
5. 返回同源 HTML，写入 `localStorage.locale` 后跳 `/agent/login`；前端 `initI18n()` 只读这个 key，不读 URL 参数。
6. 阿拉伯语自动设置 `<html dir="rtl">`；页面标题随语言切换。
7. 不认识的语言值不写偏好，返回服务索引 JSON。
8. 目前 `fr` / `de` / `es` / `pt` / `ar` 覆盖登录、注册、邀请与平台介绍文案，其余内部页面回退英文；后续再逐页补全。

## 待办

1. `public/docs/` 已把 `MetaHub` 措辞统一为 `WellKnown`，但正文仍是上游 WeKnora 产品文档，未做整体改写。
2. 移动端只做了壳层简化，未做逐页深度适配；复杂页面（设置、组织、沙箱）在手机上可能仍需回到桌面版。
3. 接入 WellKnown 内置 MCP Server 后，在 Agent Card 的 `supportedInterfaces` 声明真实接口。

## 品牌资产

- `frontend/src/assets/img/wellknown-agent.png`：浅色背景版（深蓝文字 + 珊瑚橙同心圆图标）。
- `frontend/src/assets/img/wellknown-agent-light.png`：深色背景版（白色文字），登录页与暗色主题使用。
- `frontend/src/assets/img/wellknown-agent-mark.png`：纯图标，供头像/分享卡使用。
- `frontend/public/favicon.ico`：由纯图标生成的多尺寸 favicon。
