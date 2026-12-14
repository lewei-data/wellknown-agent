# 前端品牌与文档维护

## 品牌资源

| 资源 | 路径 | 用途 |
| --- | --- | --- |
| 深色字标 | `frontend/src/assets/img/wellknown-agent.png` | 浅色背景，侧栏与文档站 |
| 浅色字标 | `frontend/src/assets/img/wellknown-agent-light.png` | 登录页深色背景、文档站深色模式 |
| 方形标记 | `frontend/src/assets/img/wellknown-agent-mark.png` | 登录页、侧栏与设置页方形场景 |
| 旧字标 | `frontend/src/assets/img/weknora.png` | 上游遗留，仅作兼容，不再新增引用 |
| 站点图标 | `frontend/public/favicon.ico` | 浏览器标签页 |

生成脚本：`frontend/scripts/gen_brand_assets.py`。修改品牌文字或配色后运行 `python3 scripts/gen_brand_assets.py` 重新生成，并把字标复制到文档站的 `public/` 目录供页头使用。

## 文案位置

- 页面标题与 meta：`frontend/index.html`
- 平台定位与能力标签：`frontend/src/i18n/locales/{zh-CN,en-US,...}/common.ts` 的 `platform`
- 登录页副标题：`frontend/src/i18n/locales/{zh-CN,en-US,...}/auth.ts`
- 侧栏 logo：`frontend/src/components/menu.vue`
- 登录页 logo 与外链：`frontend/src/views/auth/Login.vue`
- 帮助与文档链接：`frontend/src/utils/docsUrl.ts`

统一口径：产品英文名一律 `WellKnown`（首字母大写，不写成 well known / WeKnora），中文副标「同心元」。`WeKnora Cloud` 是外部托管服务名，保留原名；`WEKNORA_*`、镜像名、容器名和 Go 模块属于技术标识，不在界面文案中改写。

## 文档链接

应用内所有帮助入口都通过 `docsUrl()` 生成，统一指向同站 `/docs/`：

```ts
import { docsUrl } from '@/utils/docsUrl'

window.open(docsUrl('home'), '_blank') // /docs/
```

新增帮助页面时：在 `docsUrl.ts` 的 `DOC_PAGES` 增加条目，在 `website-docs/` 下补对应 Markdown，再更新 `docsUrl.test.ts` 的断言。

## 构建与校验

```bash
# 1. 构建文档站，并把产物放入前端 public 目录（每次前端构建会自动带上）
cd /opt/sefs/MetaHub/website-docs && npm ci && npm run build:docs
rm -rf ../frontend/public/docs && cp -a .vitepress/dist ../frontend/public/docs

# 2. 构建前端
cd ../frontend && npm ci && npm run build

# 3. 校验
npm run type-check
npx tsx src/i18n/localeKeyAudit.test.ts
```

前端 `public/docs/` 会原样进入 `dist/docs/`，因此 Dockerfile 无需额外阶段，镜像构建出的静态根同时包含应用和 `/docs/`。若只更新了源码未重建镜像，用[部署与容器运维](/08-internal/02-deployment)中的 `docker cp` 方式热更新。
