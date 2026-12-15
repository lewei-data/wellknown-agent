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
    name: deepseek-v4.1-flash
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