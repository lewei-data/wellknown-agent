# GEO / AEO / A2A 网站扫描基准

给 `wellknown-agent` 的发现文件扫描器用的验证集：**3000 个实测能命中** `.well-known/agent-card.json` 或 `/llms.txt` 的站点，外加完整候选池、探测结果与复现脚本。

## 交付文件

| 文件 | 条数 | 说明 |
| --- | --- | --- |
| `data/geo_aeo_a2a_3000.csv` | 3000 | 主基准。全部实测命中（HTTP 200 且内容形态正确），可直接拿来跑扫描器 |
| `data/geo_aeo_a2a_full.csv` | 4903 | 候选全量池，按来源去重，带目录声明的预期标签 |
| `data/probe_results.csv` | 4903 | 全量池 + 每个域名的实测状态（status / 内容类型 / 最终 URL / 耗时） |
| `cn_brands.csv` | 211 | 国内品牌厂商清单，按行业分组，可编辑扩充 |
| `data/cn_brands_probe.csv` | 211 | 国内品牌检测结果：DNS / 首页标题 / llms.txt / agent-card |
| `cn_brands_report.md` | — | 国内品牌专项报告（命中名单、行业分布、未命中原因） |
| `data/sources.json` | — | 生成元信息：抓取时间、随机种子、各源条数 |

主基准字段：

- `host` / `url`：扫描目标（已归一，去掉 `www.`、端口、路径）
- `sources`：目录来源，`;` 分隔
- `expected_llms_txt` / `expected_agent_card`：应命中的文件（1/0）
- `probe_kind`：实测内容形态，`markdown`（llms.txt 标准形态）/ `json`（合法 Agent Card）/ `text`（200 但无 H1 的纯文本）
- `probe_status` / `probe_ms`：实测状态码与耗时
- `captured` / `verified_at`：目录抓取日期、实测时间

## 数据来源

两个公开目录，无需登录、无官方 API，走页面解析：

| 来源 | 入口 | 规模 | 抓取方式 |
| --- | --- | --- | --- |
| llms.txt Directory | `https://directory.llmstxt.cloud/directory` | 4,086 个站 | 服务端渲染 HTML，分页 `?page=1..41`，每页 200 条；域名藏在 favicon 的 `domain=` 参数里 |
| A2A Registry | `https://a2aregistry.org/` | 1,600+ 个 agent | 单页 SSR，Agent Card 地址全部内联在 HTML 里，正则提取 `...agent-card.json` 的 origin |

两源去重后 4,903 个主机，重叠只有 2 个——两个生态基本不交叉。

## 实测结果（2026-12-11）

对每个候选各发一次 GET（UA 伪装桌面 Chrome，6–10 秒超时，120 并发）：

| 层 | 候选 | 命中 | 命中率 | 形态 |
| --- | --- | --- | --- | --- |
| `/llms.txt` | 4020 | 2570 | 64% | markdown 2436、text 134 |
| `/.well-known/agent-card.json` | 885 | 537 | 61% | JSON 538 |

合计 3,105 个唯一主机命中，其中 3,074 个是正常站点（其余是 `*.workers.dev`、`*.vercel.app` 等临时托管子域）。主基准从中抽 3,000 条，规则：只取实测命中且非临时托管子域；同一根域最多 5 条，避免 `getvda.ai` 这类多租户平台占满样本；双命中优先。最终构成 2,515 个 llms.txt 站点 + 483 个 A2A agent + 2 个双命中，内容形态为 markdown 2,386 / JSON 483 / text 131。

未命中的原因分布：连接失败 1,396（DNS 不存在或被网络拦截）、403 反爬 179、404 文件已撤 144、超时 15、证书错误 11。

> 这个 64%/61% 的衰减率本身就是有用的基准数据：公开目录里的条目有约四成长时间未维护。做 CI 回归时，建议把「命中率不低于 55%」设为目录健康度的下限。

## 复现

```bash
python fetch_benchmark.py all    # 抓两个目录 + 构建候选池（约 15 秒）
python probe_benchmark.py       # 全量探测（约 8 分钟，断点续跑）
python make_main.py             # 导出 3000 条实测基准
```

只依赖 Python 3 标准库。原始 HTML 缓存在 `data/raw/`（已 gitignore），改版时只需调整两个正则。

## 怎么用它验证扫描器

1. **召回率**：用扫描器跑这 3000 个 host，`llms.txt` 和 `agent-card.json` 的检出率应接近 100%（实测刚验证过）。低于 95% 说明扫描器有解析或超时策略问题。
2. **误报率**：另取 Tranco 热门域名做负样本（见下），正确结果应是「未发现」。把 `workers.dev` 这类平台子域计入正样本会虚高召回。
3. **稳定性**：同一天重复跑两遍，对比 `probe_status` 变化，可区分「扫描器不稳定」和「站点本身抖动」。

## 每日指数（`index/`）

`benchmark/index/` 是本基准之上的一条**每日采集与指数流水线**：每天对这批站点取一次「机器可读面」的证据，变更留痕，按月发布三层指数（ADO/APO/ATO → AVI/ACI/ATI）。

```bash
cd index
python -m wkindex seed
python -m wkindex pipeline --cohort all --workers 48 --timeout 6
```

口径见 `index/METHODOLOGY.md`，运行手册见 `index/README.md`。

## 国内品牌厂商专项

`cn_brands.csv` 是 211 个国内品牌，覆盖 16 个行业（消费电子、家电、汽车、新能源、食品饮料、美妆、服装、互联网、金融、地产、医药、物流、零售、制造）。跑法：

```bash
python cn_brands_probe.py    # 约 100 秒
```

除了两个发现文件，脚本还会抓首页 `<title>` 校验域名——域名记错或品牌名对不上时 `title_match=0`，便于发现清单里的错误。

2026-12-11 实测结论：22 个品牌有 `/llms.txt`（可解析样本的 13.3%），**0 个有 A2A Agent Card**；美妆、医药、家电、新能源领先，银行、地产、物流、零售为零。详见 `cn_brands_report.md`。

注意：这批站点有 45 个在本机网络无法解析（konka.com、moutai.com.cn 等已用外部通道确认域名有效），属于网络可达性问题，不要当成「不支持」。做国内基线时建议单独成组统计，它们的命中率和海外目录池不是一个量级。

## 其他可用公开源

按需叠加，用途不同：

**正样本目录**

- **llmstxt.site**：`https://llmstxt.site/`，首页 SSR 直出约 1,600 个域名，与 llmstxt.cloud 交叉度低，可扩充 llms.txt 层。
- **llmtxt.info 观测面板**：`https://llmtxt.info/llms-txt-directory/`，固定 219 个 host 每周复检，适合高置信度小样本。
- **MCP 官方 Registry API**：`GET https://registry.modelcontextprotocol.io/v0/servers?limit=100`，游标翻页（`metadata.nextCursor`），每条带 `websiteUrl`，可补充 MCP/A2A 生态站点。

**负样本 / 全网对照**

- **Tranco**：`https://tranco-list.eu/api/lists/date/latest` 返回 JSON，`download` 字段是 `rank,domain` 的 CSV（当前 100 万条，2026-12-09 版）。
- **Cisco Umbrella Top 1M**：`http://s3-us-west-1.amazonaws.com/umbrella-static/top-1m.csv.zip`
- **Majestic Million**：`https://downloads.majestic.com/majestic_million.csv`

## 局限

- 目录是站点自报的，下线、改版、迁移都会让条目失效，所以主基准只保留本次实测命中的条目。
- 不是随机网络样本，**不能**用来推断全网 GEO/AEO/A2A 采用率；只适合验证扫描器的检出能力。
- 只测了 HTTPS 443。部分站点可能只在 HTTP 或非标准端口提供文件。
- 从北京网络环境实测，少量海外站点可能因网络可达性问题被判为未命中。
