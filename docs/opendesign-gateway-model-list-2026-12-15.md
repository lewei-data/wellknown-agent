# OpenDesign 网关进入对话模型列表

日期：2026-12-15。目标：聊天输入框右下角的模型下拉里，出现一段 OpenDesign 网关的模型，默认选中 DeepSeek V4.1 Flash。

## 改了什么

| 层 | 位置 | 内容 |
| --- | --- | --- |
| 前端 | `frontend/src/components/Input-field.vue` | 下拉按 `parameters.provider` 分组，段标题取厂商目录本地化名（`OpenDesign` → `OpenDesign 网关`），只有一段时不显示标题 |
| 前端 | `frontend/src/components/modelGatewayGroups.ts` | 分组逻辑（纯函数，便于测试） |
| 前端 | `frontend/src/i18n/locales/*/chat.ts` | `input.modelGatewayHeading` / `input.modelGatewayLocal` 六个语言 |
| 后端 | `backend/internal/models/providers/opendesign.go` | 已有：`opendesign` 厂商、`https://amr-link.open-design.ai/v1`、DeepSeek V4.1 Flash 目录条目 |
| 部署 | `backend/config/builtin_models.yaml` | 本次需要新增的模型行（见下），密钥走环境变量 |

厂商定义、目录条目在代码里都已存在，所以前端只要把同一 `provider` 的行收成一段就能列出来；真正决定“有没有这条模型”的是部署侧的 `builtin_models.yaml`。

## 部署步骤

1. 后端 `config/builtin_models.yaml`（没有就从 `builtin_models.yaml.example` 复制）加入：

```yaml
builtin_models:
  - id: builtin-opendesign-deepseek-flash
    type: KnowledgeQA
    source: remote
    is_default: true
    name: deepseek-v4.1-flash-1214   # 固定快照；写 deepseek-v4.1-flash 则跟随网关的 latest
    display_name: DeepSeek V4.1 Flash
    parameters:
      provider: opendesign
      base_url: https://amr-link.open-design.ai/v1
      api_key: ${OPENDESIGN_API_KEY}
      context_window: 1050000
```

2. `.env` 里加 `OPENDESIGN_API_KEY=<OpenDesign 控制台的 Cloud API key>`；`.env` 通过 compose 的 `env_file` 进入容器，不必再写 `environment:`。

3. `docker-compose.yml` 里确认挂载已打开：`- ./config/builtin_models.yaml:/app/config/builtin_models.yaml:ro`。

4. `docker compose up -d app`。启动日志出现 `[builtin-models] applied: 1 upserted` 即已写入；改这个文件后只需要重启，不需要重建镜像。

## 默认选中怎么生效

- `is_default: true` 让这一行成为 KnowledgeQA 的默认模型，`selectInitialModelId` 在没有本地选择记录时选中它。
- 已经手动选过模型的浏览器有 `lastPick`（localStorage），会继续用自己的选择——这是既定行为，不是没生效。
- 同一 `(空间, 类型)` 只允许一个默认：若原来的 Qwen3 行也是默认，两者的 `is_default` 需要只留一个，否则以最后写入为准。

## 验收

1. 打开对话页，右下角模型下拉应出现 `OpenDesign 网关` 分组，组内 `DeepSeek V4.1 Flash 1.0M`。
2. 清掉该站的 localStorage（或换浏览器）后刷新，默认应为 DeepSeek V4.1 Flash。
3. 发一句话验证链路：调用失败时先查 key 是否注入（`docker exec WellKnown-app printenv OPENDESIGN_API_KEY`）、以及网关侧是否允许该模型。

## 回滚

删掉该 YAML 条目并重启 app 即可（`managed_by: yaml` 的行会被漂移清理标记删除）；前端分组对单网关部署无视觉影响，也可整体 revert。

## 落地记录：192.168.31.206（2026-12-15 已执行）

- 部署目录 `/opt/sefs/MetaHub`，app 容器 `WellKnown-app`，镜像 `weknora-app:v0.9.1`（已含 `opendesign` 厂商，镜像内可查到 `open-design.ai`）。
- 该机是 snap 版 docker，不能把 `/opt/sefs` 当 bind source，配置文件副本放在 `/home/boray/metahub-binds/`。
- 实际改动：
  - `.env` 追加 `OPENDESIGN_API_KEY`（备份 `.env.bak-20261215`，权限 600）；
  - 新建 `/home/boray/metahub-binds/builtin_models.yaml`（单条 OpenDesign）；
  - `docker-compose.override.yml` 的 app.volumes 增加 `builtin_models.yaml` 挂载（备份 `docker-compose.override.yml.bak-20261215`）。
- 重启必须直接调插件二进制：`sudo` 之后 cwd 会被 snap 重置成 `/var/lib/snapd/void`，`docker compose` 找不到文件。

```bash
sudo /snap/docker/current/usr/libexec/docker/cli-plugins/docker-compose \
  -f /opt/sefs/MetaHub/docker-compose.yml \
  -f /opt/sefs/MetaHub/docker-compose.override.yml \
  up -d --no-deps app
```

- 验收结果：启动日志 `[builtin-models] applied: 1 upserted`；`models` 表出现 `builtin-opendesign-deepseek-flash`（`is_default=true`、`managed_by=yaml`、api_key 为 `enc:v1:` 密文），原默认 `local-qwen3.8-flash` 自动降为 `false`；用该 key 直连 `https://amr-link.open-design.ai/v1/chat/completions` 返回 200。
- 展示名：v0.9.1 的 YAML 加载器还不认 `display_name`，本次先用 SQL 把该行补成 `OpenDesign 网关 · DeepSeek V4.1 Flash`；仓库里的加载器已补上 `display_name` 支持，下次构建后端镜像后由 YAML 接管（值保持同一字符串）。
- 2026-12-15 22:53 按需求把默认模型换成固定快照 `deepseek-v4.1-flash-1214`（带日期后缀的 pin，`deepseek-v4.1-flash` 跟随 latest）：改 YAML 的 `name` 后 `docker restart WellKnown-app` 生效，日志 `upserted ... name=deepseek-v4.1-flash-1214`；`is_default` 与展示名保持不变。两个 model id 都直连验证过 200，`-1214` 返回的 `system_fingerprint` 与 latest 不同，确认是独立快照。
  - 注意：只改挂载文件不会触发重建，`compose up -d` 会报 Running 而跳过，必须 `docker restart`。
- 待办：`WellKnown-frontend` 仍是 v0.9.1 镜像，不含本次按网关分组的下拉，需要重新构建前端镜像后才会出现「OpenDesign 网关」分组标题；在那之前模型以「OpenDesign 网关 · DeepSeek V4.1 Flash」一行出现在原列表里。

## 前端镜像重建（2026-12-15 已执行）

镜像：`wellknown-ui:v0.9.1-odgrouping`（源码 `ddb5924`），容器 `WellKnown-frontend`；override 里 frontend 的 image 改成该本地 tag，`up -d --no-deps --force-recreate frontend`。

构建路径与坑（本机 snap docker + 国内网络）：

1. 源码包在宿主机上从仓库导出而非下拉：`git archive HEAD frontend` → scp 到 `/home/boray/`。仓库里 `frontend/dist-kb` 是入库的（861 个文件），所以离线也能打包。
2. 不要在容器里 `npm ci`：`package.json` 的 `xlsx` 依赖指向 `https://cdn.sheetjs.com/...`，构建容器里 DNS 解析该域名会 `EAI_AGAIN`。改为宿主机 `npm ci --registry=https://registry.npmmirror.com && npm run build`（主机 Node 22 + Vite 7 可用，`cdn.sheetjs.com` 从主机可达）。
3. Dockerfile 的 builder 阶段把 node 基础镜像钉成了 `node:24-bookworm-slim@sha256:ba84...`，本机只有 `sha256:115c...`，会触发拉取。既然 dist 已在宿主机产出，直接用运行时阶段重建即可（`Dockerfile.runtime`：`FROM nginx:1.30.3-alpine@sha256:0d3b8040...`，该摘要本机已有）。
4. `frontend/.dockerignore` 里有 `dist`，用它当上下文会把刚构建的产物排除掉 → 另建一个只放 `dist`、`dist-kb`、nginx 配置、`docker-entrypoint.sh` 的干净上下文再 build。
5. **行尾坑**：在 Windows 上 `git archive` 出来的 `docker-entrypoint.sh` 变成 CRLF，镜像启动直接 `exec /docker-entrypoint.sh: no such file or directory` 并无限重启。构建前对脚本与 nginx 配置做 `sed -i "s/\r$//"`；从 Linux 侧 clone 构建没有这个问题。

验收：`/` 与 `/kb/` 均 200，`/api/v1/models` 返回 401（代理正常，未登录），线上 `assets/*.js` 里能搜到 `modelGatewayHeading`。下拉此时分两段——`provider=openai` 的两行（本地 Qwen3 与 well known agent 网关）归到「OpenAI 网关」，OpenDesign 单独一段并默认选中。

回滚：`docker-compose.override.yml.bak-20261215-2` 恢复 frontend 的 image 后 `up -d --no-deps --force-recreate frontend`，旧镜像 `wechatopenai/wellknown-ui:v0.9.1` 仍在本地。