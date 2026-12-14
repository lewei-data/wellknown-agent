# GEO 资产与服务

GEO（Generative Engine Optimization）配套服务维护一组公开的机器可读资产，让搜索引擎与 AI Agent 正确发现、理解并引用「同心元 · AI 知识库」。

## 品牌口径

- 对外品牌：**同心元 · AI 知识库**（不要写成 WellKnown）。
- WellKnown 只是内部项目名与代码名，不出现在对外站点与资产描述中。
- 中文「元枢」已被其他项目占用，**不要使用**。

## 资产清单

项目内目录：`/opt/sefs/MetaHub/geo/assets/`，共 7 个文件：

| 文件 | 用途 |
| --- | --- |
| `robots.txt` | 抓取规则与 sitemap 入口 |
| `llms.txt` | 面向 LLM 的站点说明与关键链接 |
| `sitemap.xml` | 页面清单 |
| `ontology.ttl` | 实体、关系与术语本体 |
| `ontology-shacl.ttl` | 本体约束 |
| `offer.json` | 产品/服务结构化描述 |
| `audit-log.txt` | 资产变更审计记录 |

快照来源为 `/opt/sefs/opc-workbench/prototype/`，更新时以那份为准再复制。

## 本地自检

`geo/serve.py` 是零依赖的静态服务，用于验证资产可访问：

```bash
python3 /opt/sefs/MetaHub/geo/serve.py --port 8899
```

应返回 200 的路径包括：`/robots.txt`、`/llms.txt`、`/sitemap.xml`、`/ontology.ttl`、`/ontology-shacl.ttl`、`/offer.json`、`/audit-log.txt`、`/.well-known/llms.txt`。

## 发布注意

- 生产 nginx 用 **`alias`** 指向资产目录，不要用 `proxy_pass`；`proxy_pass` 的路径拼接会让 `/.well-known/*` 等路径错位。
- 验收一律用 `GET`，不要用 `HEAD`；部分静态处理器对 HEAD 的行为与 GET 不一致。
- 品牌名、产品描述变更时，需同步更新 `llms.txt`、`offer.json`、`ontology.ttl` 与 `audit-log.txt`。
