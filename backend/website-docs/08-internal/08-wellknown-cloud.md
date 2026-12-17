# WellKnown Cloud

WellKnown Cloud 是配套 WellKnown 的托管云服务：托管模型（chat / embedding / rerank / vlm）、异步文档解析，
以及把现有 PostgreSQL 的表自动同步到 RPDSQL 集群。应用设置页的「WellKnown Cloud」配置（APPID / APPSECRET）
就是对接这个服务。

## 结构

- 服务代码在仓库 `cloud/`，入口 `cloud/server.py`（默认监听 `0.0.0.0:9161`），运维说明见仓库 `cloud/README.md`。
- 数据面：RPDSQL 集群 aggregator（MySQL 协议）作为元数据库（`wk_cloud_*` 表）；`sync` 段配置 PG 源库后，
  后台线程按水位（`updated_at` + 主键游标）把配置的表增量同步到 RPDSQL，全量周期默认 24h，可开启删除对账。
- 网关入口：`https://ai.boraydata.com/cloud/`（208 `location /cloud/` 反代到 206:9161）。
- 应用侧配置：前端「设置 → WellKnown Cloud」填 APPID / APPSECRET（由 `POST /admin/apps` 签发）；
  服务基址默认 `https://ai.boraydata.com/cloud`，后端可用 `WELLKNOWN_CLOUD_BASE_URL` 覆盖，
  前端可用 `public/config.js` 的 `WELLKNOWN_CLOUD_BASE_URL` 或构建变量 `VITE_WELLKNOWN_CLOUD_BASE_URL` 覆盖。

## 协议

与原有 WeKnoraCloud 协议保持兼容（应用侧技术标识 `weknoracloud` 不变）：

| 端点 | 说明 |
| --- | --- |
| `GET /api/v1/health` | 签名校验，用于凭证验证 |
| `POST /api/v1/chat/completions` | 透传上游模型网关（支持 SSE） |
| `POST /api/v1/embeddings` | 透传上游 embedding |
| `POST /api/v1/rerank` | 透传上游 rerank |
| `POST /api/v1/doc/reader` | 创建异步解析任务，返回 202 + task_id |
| `GET /api/v1/doc/reader/<task_id>` | 查询解析任务状态与 Markdown 结果 |

## 已知限制

- RPDSQL 5.0.2 不支持多条件 WHERE 的 UPDATE/DELETE，自动同步只处理单列主键表；保留字列需 `column_renames`。
- 内置文档解析覆盖 md/txt/json/csv/html、docx、pptx、xlsx；pdf 需要 `pypdf` 或配置 `docreader.upstream_url`
  委托给现有 docreader HTTP 服务。
- 文档解析任务的上传内容只驻留内存队列，服务重启后未完成任务会标记 failed，需要重新提交。