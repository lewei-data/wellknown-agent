# WellKnown 文档索引

产品对外名称统一为 **WellKnown**；中文旧名「同心元」只在文档叙述里出现，不再作为界面或其他对外名称。仓库内上游技术标识（`weknora` 模块、镜像、`WEKNORA_*` 环境变量）保留原名，不作为界面或文档中的产品名。

## 从哪里开始

| 文档 | 内容 |
| --- | --- |
| [产品介绍](../backend/website-docs/01-getting-started/01-introduction.md) | 定位、核心能力、系统组件与适用场景 |
| [总体架构](../backend/website-docs/02-architecture/01-overview.md) | 分层结构、请求链路与技术选型 |
| [智能体设计思路](../backend/website-docs/08-internal/05-agent-design.md) | 设计目标、五条原则、编排与工具机制、边界与取舍 |
| [建设规划](../backend/website-docs/08-internal/06-roadmap.md) | 三阶段路线、里程碑、验收指标与风险 |
| [部署情况](../backend/website-docs/08-internal/07-deployment-status.md) | 线上拓扑、容器清单、入口、数据卷、发布与回退 |
| [WellKnown Cloud](../backend/website-docs/08-internal/08-wellknown-cloud.md) | 托管模型与文档解析云服务、RPDSQL 集群与 PG 自动同步（实现见 `cloud/README.md`） |
| [部署与容器运维](../backend/website-docs/08-internal/02-deployment.md) | Compose、构建、挂载与常见运维操作 |
| [GEO 资产与服务](../backend/website-docs/08-internal/03-geo.md) | `llms.txt`、`agent-card.json`、ontology 等发现资产 |
| [前端品牌与文档维护](../backend/website-docs/08-internal/04-frontend-maintenance.md) | 品牌资源、文案位置、文档链接与发布 |

## 在线站点

- 内部文档：`https://ai.boraydata.com/docs/`
- 知识库入口文档：`https://ai.boraydata.com/kb/docs/`
- 智能体入口文档：`https://ai.boraydata.com/agent/docs/`

## 其他规划文件

- [GEO 与内容建设计划](./crawl-and-geo-plan.md)
- [RPDSQL / MySQL 兼容问题记录](./rpdsql-mysql-compat-issues.md)

> 文档源在 `backend/website-docs/`，脚手架（`.vitepress`、`public`、`scripts`）随仓库维护，本地可直接构建：
>
> ```bash
> cd backend/website-docs && npm ci && npm run build:docs
> rm -rf ../frontend/public/docs ../frontend/dist-kb/docs
> cp -a .vitepress/dist ../frontend/public/docs
> cp -a .vitepress/dist ../frontend/dist-kb/docs
> ```
>
> 新增页面放入对应编号目录即可自动进入侧栏；产物需随前端镜像一起重建才会进线上。
