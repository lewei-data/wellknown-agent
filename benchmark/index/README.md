# wkindex — GEO / AEO / A2A 每日扫描与三层指数

给 `benchmark/` 加一条**每天自动跑的采集与指数流水线**：对 3,211 个已经提供 `llms.txt` 或 A2A agent card 的站点，每天取证它们「向 AI 开放到什么程度」，把每次变化留痕，按月发布三层指数。

指数的口径写在 [METHODOLOGY.md](METHODOLOGY.md)，这里只讲怎么跑、数据长什么样、坏了怎么修。

---

## 1. 每天到底扫什么

每个站点每天最多 9 个请求，全部是公开、无需登录的机器可读入口：

| 路径 | 代号 | 频率 | 说明 |
|---|---|---|---|
| `/robots.txt` | robots | 每日 | 逐 bot 判定是否放行；解析 `Content-Signal` |
| `/llms.txt` | llms | 每日 | 有效性、链接数、章节数、是否声明 llms-full |
| `/sitemap.xml` | sitemap | 每日 | urlset / sitemapindex、条目数、最新 lastmod |
| `/.well-known/agent-card.json` | agentcard | 每日 | A2A 卡片：技能数、协议版本、传输方式、签名 |
| `/.well-known/agent.json` | agentjson | 每日 | 旧版 A2A 位置，兼容用 |
| `/.well-known/mcp.json` | mcp | 每日 | MCP server 清单 |
| `/.well-known/ai-plugin.json` | aiplugin | 每周 | 插件清单（存量指标） |
| `/openapi.json` | openapi | 每周 | 接口声明 |
| `/` | home | 每周（按 site 分片） | 首页：静态正文、JSON-LD、表单、价格、登录墙 |

条件请求：带 `If-None-Match` / `If-Modified-Since`，304 只落一行观测，不重复存正文。首页按 `crc32(host) % 7` 分片到一周七天，首轮全量。

**抓取礼仪：** UA 为 `WellKnownBot/1.0 (+https://dotwellknown.io/bot)`；同一站点串行、跨站点并发 32；robots 明确禁止我们抓 HTML 时，首页跳过并记 `blocked`，但声明文件（robots / llms / agent card / sitemap）仍按公开元数据读取——这些文件本身就是写给机器看的。该例外写进了 METHODOLOGY 的局限章节。

---

## 2. 五条命令

```powershell
cd E:\src2026\wellknown-agent\benchmark\index

python -m wkindex seed                       # 导入基准站（3000 + 211 品牌），幂等
python -m wkindex scan --workers 32          # 当日扫描
python -m wkindex score                      # 按特征打分（不联网，可反复重算）
python -m wkindex index                      # 聚合成指数（定基 100）
python -m wkindex report                     # 出日报 md + publish/index_latest.json
python -m wkindex status                     # 运行状态与新鲜度
```

一条龙：

```powershell
python -m wkindex pipeline --cohort all --workers 32 --timeout 8
```

常用参数：`--cohort global|cn|all`、`--limit N`（试跑）、`--date YYYY-MM-DD`（补算/回放，仅对已有观测有意义）、`--base`（指定基期）。

`score` / `index` / `report` 全部只读本地库，**改规则后可以直接重算历史，不用重新抓站**。这是把「特征」和「原始响应」分开存的原因。

---

## 3. 首日基线（2026-12-11）

3,211 站一次跑完，27,840 次探针，失败 1,628 次（5.8%，DNS/TLS/超时，未计入得分）：

| 指标 | 全样本 | global（3000） | 国内品牌（211） |
|---|---|---|---|
| AVI 均值 | 74.7 | — | — |
| ACI 均值 | 39.2 | — | — |
| ATI 均值 | 25.6 | — | — |
| 有效 llms.txt | 69.1% | 73.4% | 8.1% |
| 有效 A2A agent card | 17.2% | 18.4% | 0% |
| 首页有 JSON-LD | 67.1% | 71.2% | 9.5% |
| Offer 带价格 | 8.4% | 8.9% | 0% |
| 屏蔽检索爬虫 | 1.6% | 1.2% | 7.6% |
| 开放悖论（声明 llms 却屏蔽） | 0.8% | 0.8% | 0% |

基期定基 100，95% CI 分别落在 98.8–101.2 / 98.1–101.8 / 97.2–102.8。首日只确立基线，变化从第二个采集日开始可读。

---

## 4. 每天自动跑

Windows（本机，开发/采集节点）：

```powershell
.\register_task.ps1          # 每天 03:10 运行 run_daily.ps1，错过则开机后补跑
.\unregister_task.ps1        # 卸载
```

日志在 `var\daily.log`，每次运行追加；`status` 会打印 `freshness: OK / STALE Nd`。

Linux（生产建议跑在常开机器上，`deploy/wkindex.service` + `wkindex.timer`）：

```bash
sudo cp deploy/wkindex.service deploy/wkindex.timer /etc/systemd/system/
sudo systemctl enable --now wkindex.timer
```

**注意：** 计划任务只在机器开着的时候跑。笔记本合盖休眠会断采，因此指数的可信度依赖采集节点的连续性——生产环境的采集应放在 206/208 这类常开节点，本地只做开发与回放。

---

## 5. 数据长什么样

本地 SQLite（`var/wkindex.db`，WAL）。五张主表：

| 表 | 粒度 | 写入方式 | 用途 |
|---|---|---|---|
| `obs` | 站 × 日 × 路径 | 只追加，同日重跑覆盖当日行 | 可达性、状态码、TTFB、内容哈希 |
| `artifact_state` | 站 × 路径 | 覆盖（当前状态） | 条件请求的 ETag / Last-Modified |
| `feature` | 站 × 日 × 类型 | 仅内容变化时写 | 解析后的结构化特征，打分输入 |
| `score` | 站 × 日 | 覆盖当日 | 三层分数 + 每条规则取值 + 规则版本 |
| `change_event` | 事件 | 只追加 | appear / disappear / modify，带新旧哈希 |
| `index_daily` / `breadth` | 指数 × 日 × 分层 | 覆盖当日 | 指数值与广度指标 |

**为什么 `feature` 只在变化时写：** 一个站一年 365 天，若每天全量存特征，3,211 站约 20 GB/年；按变化写通常只占 3–5%。而 `obs` 每天照写，因为「今天还是 304」本身就是数据。

RPDSQL：`sql/schema_rpdsql.sql` 是等价 DDL，`tools/export_rpdsql.py` 把指数与广度推送到 `192.168.31.207:13316/wkbot`，按日期先删后插，可重放。

---

## 6. 什么算失败（这条决定指数是否可信）

| 情况 | 归类 | 是否计 0 分 |
|---|---|---|
| DNS 不存在、TLS 证书错误、连接超时 | 测量失败 | 否，单独出可达性 |
| 403 / 429 / 5xx | 站点拒绝 | 是（AI 拿到的也是拒绝） |
| 404 | 站点未提供该文件 | 是（结构性缺失） |
| 200 + HTML 套壳（SPA） | 有文件但读不到内容 | 按规则给低分 |

扫描器自己的故障绝不能算成站点的缺陷。所以每天 `status` 里 `failed` 的比例要和指数一起看：`failed` 超过 20% 的日期，指数标记 provisional，不对外发布。

---

## 7. 扩容路径

当前 3,211 站 × 9 请求 ≈ 2.9 万请求/天，按 12 小时窗口摊开只要 0.7 QPS，单机足够。

| 规模 | 日请求 | 需要的改动 |
|---|---|---|
| 3 千 | 3 万 | 现状 |
| 10 万 | 90 万 | 首页降到月频；`obs` 按日分区到 ClickHouse/ Doris；扫描进程多实例 + 租约 |
| 100 万 | 900 万 | 调度改用 `wkbot` 的两级租约；声明文件走 HEAD/条件请求为主；存储转 SEFS + WARC 归档 |

调度与存储的长期方案在 `docs/crawl-and-geo-plan.md`（wkbot）里，本目录只负责「指数这一条产品线」的最小闭环：**先把基线跑起来，再谈亿级。**

---

## 8. 与 wkbot 的分工

- `wkbot`：通用抓取与归档栈（SEFS + RPDSQL，WARC，亿级 URL）。
- `wkindex`：站在 wkbot 之上的**固定面板 + 规则打分 + 指数发布**。

两者的接口是「一批 URL + 一份解析结果」。现在 wkindex 自带轻量探针，等 wkbot 的 `wkgeo` 可用后，把 `fetch.get` 换成 wkbot 的队列消费即可，特征与打分代码不需要动。

---

## 9. 还没做的

1. Tranco 随机负样本（全网对照），当前面板只能代表「先行者」。
2. 行为面抽样（固定问题集 × 3 引擎），ACI 目前只有结构面 `ACI-S`。
3. 品类标注：只有国内 211 个品牌有人工行业字段，海外站点暂无。
4. 页面级采样：目前只看首页，`/about`、商品页、FAQ 页未纳入。
5. RPDSQL 导出尚未接入定时任务，先手动跑。

---

*规则版本 0.1.0 · 基线 2026-12-11 · 代码无第三方依赖（仅标准库；RPDSQL 导出需要 pymysql）*
