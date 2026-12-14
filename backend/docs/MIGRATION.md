# WeKnora → MetaHub 迁移记录

日期：2026-12-08
源：`/home/boray/WeKnora`（未改动，作为回退基准）
目标：`/opt/sefs/MetaHub`

## 做了什么

1. 全量复制 6,705 个文件（`cp -a`，隐藏文件与权限保留）。
2. Go module 与代码内导入路径：`github.com/Tencent/WeKnora` → `github.com/sefs/metahub`，覆盖根模块、`cli`、`client`、`docs/poc/docker-sandbox` 四个 `go.mod`、2,882 个 `.go` 文件、protobuf `go_package` 及生成的 swagger / `_pb2.py`。
3. 用户可见标识：前端标题改为 `MetaHub · AI 知识库`、description 说明项目定位、localStorage/sessionStorage 键改为 `metahub_*`、`frontend/package.json` 包名改为 `metahub-frontend`、compose 容器名 `WeKnora-*` → `WellKnown-*`、网络名 → `metahub-network`、`scripts/dev.sh` 的日志提示同步更新。
4. README 前置 MetaHub 定位说明；`.env` 增加项目头注释。
5. 新增 `geo/`：从 `/opt/sefs/opc-workbench/prototype/` 复制 7 个 GEO 资产快照，并提供本地自检服务 `geo/serve.py`。

## 刻意没有改

- **功能环境变量**仍为 `WEKNORA_*`（代码与配置中 245 处引用），DB 用户/库名、镜像 `wechatopenai/weknora-ui` 保持上游值，避免配置漂移、便于合并上游升级。
- 上游文档链接、官网/npm/ClawHub 等外部 URL 原样保留；全局替换会破坏这些链接。
- 对外品牌仍为「同心元 · AI 知识库」，MetaHub 仅作内部项目名。
- Go 代码中的历史注释与内部标识符（如 `BuiltinWeKnoraAssistantID`）保持不变，避免不必要的重构风险。

## 回退

`/home/boray/WeKnora` 完整保留。若需恢复，直接重新复制：

```bash
rm -rf /opt/sefs/MetaHub
cp -a /home/boray/WeKnora /opt/sefs/MetaHub
```

## 切换（停旧启新）

`.env` 中已固定 `COMPOSE_PROJECT_NAME=weknora`， MetaHub 会复用旧的 `weknora_*` 数据卷（compose 卷名未显式声明，默认按项目名加前缀）。**必须先在旧目录执行 down 释放 18080/18081，再启动新目录，否则端口冲突。** 在宿主机终端（非沙箱）执行：

**注意**：本机 `docker` 是 snap 包，只接了 `home` 接口，读不到 `/opt/sefs` 下的 compose 文件（直接 `cd /opt/sefs/MetaHub && sudo docker compose up -d --build` 会报 `no configuration file provided: not found`）。启动时改用 snap 自带的 compose 插件二进制，绕过 snap 的路径限制：

```bash
cd /home/boray/WeKnora && sudo docker compose down    # 不加 -v，保留数据卷；home 路径 snap 可读
sudo /snap/docker/current/usr/libexec/docker/cli-plugins/docker-compose \
  -f /opt/sefs/MetaHub/docker-compose.yml \
  -f /opt/sefs/MetaHub/docker-compose.override.yml \
  up -d
sudo docker ps --format '{{.Names}}\t{{.Status}}' | grep -E 'MetaHub|WeKnora'
curl -s -o /dev/null -w '%{http_code}\n' http://192.168.31.206:18080/
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18081/
```

**必须同时传两个 `-f`**：显式指定单个 compose 文件会禁用 override 的自动加载，导致镜像走 docker.io（本机不可达，报 `failed to resolve reference ... connection refused`）。override 把镜像改到 `docker.1panel.live` / `docker.m.daocloud.io`，两处均实测可达。

`up -d` 不加 `--build`：优先复用旧镜像把服务先恢复；`--build` 需要拉取 `golang:1.26` / `node:24` / `python:3.10` 等基础镜像，当前网络下拉不到，会失败。因此本次启动的前端仍是旧 WeKnora 标题，等 registry 可用后再单独构建前端镜像。

插件用 `-f` 时会从 compose 文件所在目录读取 `.env`（已验证 project name = `weknora`、`COMPOSE_PROJECT_NAME` 生效），因此数据卷仍然复用旧卷。

**bind mount 也要挪出 `/opt/sefs`**：snap dockerd 无法把 `/opt/sefs` 当挂载源（报 `error while creating mount source path ... mkdir /opt/sefs: read-only file system`），已把 4 个被 bind 的文件复制到 `/home/boray/metahub-binds/`（config.yaml / settings.yml / dex-config.yaml / init_token.py），并在 `docker-compose.override.yml` 中把 app、docreader-auth-init、searxng-init、dex 的挂载源改到该目录。**这里只能用普通 `volumes:` 合并（按目标路径覆盖同名项），不能用 `!override`**——`!override` 会整表替换，丢掉基础文件里的 `docreader-auth`、`data-files` 等具名卷，导致 init 容器找不到 `/run/docreader-auth` 而退出 1。项目源码仍在 `/opt/sefs/MetaHub`，这只是 Docker 运行时副本；修改源文件后需同步复制到 `metahub-binds/`。已用 `docker-compose config` 验证合并结果：app 保留 `data-files`/`docreader-auth`，bind source 全为 `/home/boray/metahub-binds/*`。

回退：先 `docker compose down`（在 MetaHub 目录），再回 `/home/boray/WeKnora && docker compose up -d`。两边共用同一批数据卷，不要同时运行。

## 验证

- 文件数一致：6,705 / 6,705。
- 代码内旧 module 路径残留：0。
- 前端标题、localStorage 键、compose 容器名已核对。
- GEO 自检：`python3 geo/serve.py --port 8899` 后 GET 各端点返回 200。
- Go 构建：**通过**。本机 Go 1.22.2 不满足 `go.mod` 的 1.26.0，用 `GOPROXY=https://goproxy.cn,direct GOTOOLCHAIN=auto` 拉到 1.26.0；系统缺 `sqlite3.h`，用现成的 vendored 头文件完成编译：
  ```bash
  env GOPROXY=https://goproxy.cn,direct GOTOOLCHAIN=auto \
      CGO_CFLAGS="-I/opt/sefs/hermes/hermes-agent/native/fts5_cjk/vendor" \
      go build ./...
  ```
- 前端构建：**通过**（2026-12-08）。`npm ci` 392 个包成功；`npm run type-check`（vue-tsc）0 错误；`npm run build` 成功；`npx tsx src/i18n/localeKeyAudit.test.ts` 17/17 通过。

## 品牌与前端改动（2026-12-08）

品牌口径：**中文=同心元，英文=MetaHub**（对外站点仍是「同心元 · AI 知识库」）。

- 新增 `frontend/scripts/gen_brand_assets.py` 生成品牌资源，可重复执行：
  - `src/assets/img/metahub.png`（深色字标，浅色背景用：侧栏）
  - `src/assets/img/metahub-light.png`（白字标，深绿登录背景用）
  - `src/assets/img/metahub-mark.png`、`public/favicon.ico`
- `views/auth/Login.vue`：改用 light 字标；移除指向 Tencent GitHub / weknora.weixin.qq.com 的两个外链。
- `components/menu.vue`：侧栏字标改 `metahub.png`，高度锁 30px 防溢出。
- `index.html`：标题 `同心元 · 内部知识库与 GEO`、keywords/description 重写、favicon 路径由 `./public/favicon.ico` 修正为 `/favicon.ico`（原路径在 Vite 构建下 404）。
- i18n：6 个 locale 共 ~365 处品牌替换（zh 用「同心元」，其余用 MetaHub）；`WeKnora Cloud` 作为腾讯托管服务名保留未改；`agentStream.tools.search/readWeKnoraDoc(s)` 的 key 统一改为 `…MetaHubDoc(s)` 并同步 `catalogToolDisplay.ts` / `AgentStreamDisplay.vue` / 测试。
- 平台文案：`platform.subtitle` 改为「内部知识库管理 · GEO 配套服务」，`platform.description` 按「统一知识源 + 机器可读资产」重写。
- `UserMenu.vue` 移除 GitHub star 入口（指向上游仓库）；`SystemInfo.vue` 移除「报告问题」链接（会带着内部迁移错误文本跳转到公开仓库）。

## 部署前端

容器内静态文件来自镜像，改了前端需要重新构建镜像，或不重建直接覆盖容器内文件：

```bash
# 方式一：重建前端镜像（需能拉取 node:24 / nginx 基础镜像）
sudo /snap/docker/current/usr/libexec/docker/cli-plugins/docker-compose \
  -f /opt/sefs/MetaHub/docker-compose.yml \
  -f /opt/sefs/MetaHub/docker-compose.override.yml \
  up -d --build frontend

# 方式二：不重建，热更新静态文件（容器重建后失效）
cd /opt/sefs/MetaHub/frontend && npm ci && npm run build

# snap 版 docker CLI 读不到 /opt/sefs，必须先拷到 home 再 docker cp
rm -rf /home/boray/metahub-dist
cp -a /opt/sefs/MetaHub/frontend/dist /home/boray/metahub-dist
cp -a /opt/sefs/MetaHub/frontend/nginx.conf /home/boray/metahub-nginx.conf
sudo docker cp /home/boray/metahub-dist/. WellKnown-frontend:/usr/share/nginx/html/
sudo docker cp /home/boray/metahub-nginx.conf \
  WellKnown-frontend:/etc/nginx/templates/default.conf.template

# 重启容器：entrypoint 会用容器原有 env 重建 config.js 与 nginx 配置，
# 不会把 MAX_FILE_SIZE_MB=100 / DEFAULT_LOCALE=zh-CN 等运行时配置冲掉
sudo docker restart WellKnown-frontend
rm -rf /home/boray/metahub-dist /home/boray/metahub-nginx.conf
```

注意：**不要**直接从 `/opt/sefs/...` 执行 `docker cp`，snap confinement 会报 `lstat /opt/sefs: no such file or directory`；也不要用默认值手动 `envsubst`，那会把容器里的 `MAX_FILE_SIZE_MB=100`、`DEFAULT_LOCALE=zh-CN` 改成默认 500 / 空值。

## 内部文档站（2026-12-08）

- 所有应用内帮助入口已改为同站 `/docs/`，不再跳转 `weknora.weixin.qq.com/docs/` 或上游 GitHub：
  - `frontend/src/utils/docsUrl.ts`：`DOCS_BASE_URL='/docs/'`，`docsUrl()` 输出 `.html` 路径。
  - `CliIntegrationLanding.vue`：安装步骤改为 `/opt/sefs/MetaHub/cli`，文档按钮指站内 CLI 文档。
  - `BrowserConnectionSettings.vue`：GitHub 链接改为站内本地浏览器文档。
  - `chunkingSamples.ts`：示例启动命令改为内部项目目录。
- 文档源码在 `website-docs/`，新增 `08-internal/` 四个页面（总览、部署、GEO、前端维护）；VitePress 标题改为「同心元 · MetaHub」，移除 GitHub 社交链接和「在 GitHub 上编辑此页」。
- 构建产物复制到 `frontend/public/docs/`，随前端一起进入 `dist/docs/` 和镜像；`frontend/nginx.conf` 增加 `^~ /docs/` 的 `try_files $uri $uri.html` 回退。
- 详细维护说明见站内文档 `website-docs/08-internal/04-frontend-maintenance.md`。

## 公网知识库入口 `/kb/`（2026-12-08）

- 208 nginx：`/etc/nginx/snippets/kb-public.conf` 把 `https://ai.boraydata.com/kb/` 反代到 `http://192.168.31.206:18080/kb/`；`/etc/nginx/conf.d/kb-upgrade-map.conf` 提供 WebSocket/SSE 的 `$kb_connection_upgrade` 映射；`proxy_8001.conf` 在 `workbench-root.conf` 之前 include 该 snippet。
  - **上游必须用 `192.168.31.206:18080`**：208 到 `192.168.21.206:18080` 是 connection refused（前端容器只绑定 31 网段地址）。
  - reload 后旧 worker 退出需要几秒，期间可能短暂 502；等 `ps -C nginx` 里旧 worker 消失后再验收。
- 206 前端容器：`/usr/share/nginx/html/kb/` 放置按 `VITE_BASE_PATH=/kb/` 构建的产物；`nginx.conf` 新增 `/kb/api/`、`/kb/mcp/`、`/kb/files`、`/kb/r/` 代理到 `app:8080` 对应路径，静态 `^~ /kb/` 用 `try_files $uri $uri.html $uri/ /kb/index.html`。`nginx-http.conf` 增加 `kb_connection_upgrade` map。重启容器后 entrypoint 重建根 `config.js`，需 `cp /usr/share/nginx/html/config.js /usr/share/nginx/html/kb/config.js` 同步到 kb 目录。
- 内部文档按 `VITE_DOCS_BASE=/kb/docs/` 构建后放入 `dist-kb/docs/`，帮助链接随 `docsUrl()` 的 `BASE_URL` 自动变成 `/kb/docs/...`。
- 重新构建命令：
  ```bash
  cd /opt/sefs/MetaHub/website-docs && VITE_DOCS_BASE=/kb/docs/ npm run build:docs
  cd ../frontend && rm -rf dist-kb && VITE_BASE_PATH=/kb/ npx vite build --outDir dist-kb
  rm -rf dist-kb/docs && cp -a ../website-docs/.vitepress/dist dist-kb/docs
  ```
  之后按 snap docker 的 home 中转方式把 `dist-kb/.` 复制到容器 `/usr/share/nginx/html/kb/`。
- 验收：`https://ai.boraydata.com/kb/` 200 且跳到 `/kb/login`；`/kb/config.js`、`/kb/docs/08-internal/01-overview`、`/kb/api/v1/auth/config` 均 200；内部 `http://192.168.31.206:18080/` 与 `/docs/` 不受影响。
