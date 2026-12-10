# WellKnownBot：亿级抓取与 GEO/AEO 监测方案

> 目标仓库：wellknown-agent
> 版本：v0.3（2026-12-11）
> 变更：底座确认——**SEFS 提供 POSIX 语义**、**RPDSQL 走 MySQL 协议且支持事务**；据此收敛写入路径、提交协议与租约 SQL，并把"待确认"压缩到 3 项。
> 前提：206 应用、208 公网出口、30.157 备用；单人 + 多主机并行维护；不引入 K8s / Kafka / ES 集群。

---

## 0. 一页结论

1. **抓取是独立产品，不是网关模块。** 新增 `wkbot/`（WellKnownBot），自有进程、配置、部署单元和 API；gateway 保持"薄"，只做 LLM 代理与检索编排。
2. **亿级不是吞吐问题**。1 亿页按 90 天一轮回扫 = 平均 12.9 QPS、1.5 Mbps；30 天一轮也只有 38.6 QPS、4.6 Mbps。一台 8C16G 足够，真正的成本是存储盘和出口 IP。
3. **难点是"抓谁、怎么去重、怎么排序、索引质量"**，这四件事决定系统是资产还是垃圾场。
4. **存储只用两套自研底座**：原始字节与派生文件全部落 SEFS；控制面、元数据、时间序列全部落 RPDSQL。为绕开"一页一文件"的元数据灾难，**页面按 WARC 段打包，1 万页一个段**，RPDSQL 只记 `(seg_id, offset, len)`。
5. **SEFS 是 POSIX，但跨客户端可见性不假设实时**：写入走 manifest + RPDSQL 提交点，提交后才对检索可见；崩溃可按 WARC 记录长度前缀安全截断。
6. **GEO 评分只用规则 + 小模型**，全量页面不过 LLM；LLM 只用于"答案引擎实测"（SoMV）抽样，每月 3–5 千次外部调用。

---

## 1. 命名与定位

### 1.1 名字

业界爬虫遵循 `厂商 + bot` 命名法：Googlebot、Bingbot、Baiduspider、YandexBot、GPTBot、ClaudeBot、CCBot、Bytespider、AhrefsBot。

本项目取 **WellKnownBot**（缩写 **WKB**，工程名 `wkbot`）：

| 用途 | 值 |
| --- | --- |
| 产品名 | WellKnownBot |
| User-Agent | `WellKnownBot/1.0 (+https://ai.boraydata.com/agent/bot; bot@boraydata.com)` |
| 工程目录 | `wkbot/` |
| 服务族 | `wkbot`（抓取）、`wkgeo`（GEO 审计）、`wksearch`（检索）、`wkctl`（运维 CLI） |
| 数据根 | SEFS `/wkbot`；RPDSQL 库 `wkbot` |

备选名（不推荐）：`Knowbot` 太泛；`TongxinBot` 品牌一致但拼写长；`WKSpider` 与 `spider` 语义重复。

选 `WellKnownBot` 的三个理由：与 `/.well-known/` 双关，暗示"让站点被 agent 发现"；域名可反查验证，符合 Googlebot 式身份可核验；UA 短，服务端日志好识别。

配套：在 `assets/robots.txt` 与站点说明页公开 WKB 的出口 IP 段和联系方式，减少被封——这是 Googlebot 的标准做法，成本几乎为零。

### 1.2 为什么不放在 gateway

| 维度 | 放 gateway | 独立 wkbot |
| --- | --- | --- |
| 资源画像 | 网关延迟敏感（p95 < 200ms），抓取是吞吐型、长连接 | 互不干扰 |
| 发布节奏 | 抓取策略一天改三次，改网关要停 LLM 代理 | 独立发版 |
| 故障域 | 抓取打满连接池/CPU，对话直接超时 | 隔离 |
| 安全 | 抓取要放开外网出站，网关只需内网 | 最小权限 |
| 多主机 | 抓取天然要水平扩展 | 网关只需 2 副本 |

结论：gateway 只保留"检索编排 + 热快照"，`wkbot` 承担"发现、抓取、归档、审计、索引构建"。

### 1.3 已确认的底座约束（2026-12-11）

| 底座 | 确认口径 | 对设计的影响 |
| --- | --- | --- |
| SEFS | POSIX 挂载，**挂载点 `/mnt/sefs`** | 可用 `open(O_CREAT\|O_EXCL)`、顺序 `write`、`fdatasync`、`rename`、`statfs`；WARC 段可预分配、可安全截断；部署脚本按 `/mnt/sefs` 做 `RequiresMountsFor` 与容量检查 |
| RPDSQL | MySQL 协议、支持事务，**库名 `wkbot`**；默认连接 `192.168.31.207:13316` | `mysql` crate（rustls，纯 Rust，无 OpenSSL 依赖）；DDL 走 MySQL 8 语法；租约更新用行锁 + 影响行数做 CAS；账号/密码部署时注入，不写进仓库 |

由此确定三条实现约束：

1. **文件按 Linux 本地盘的方式写**：单写者 + 顺序写 + 定期 `fdatasync`。不依赖跨客户端 `flock`（分布式锁语义不统一），互斥一律靠 RPDSQL 租约。
2. **事务只用于单分片小表**（manifest、租约、汇总表）。`page_version` 批量写入不做跨分片事务，可见性由 manifest 状态切换决定（见 10.4）。
3. **索引不在 SEFS 上做 mmap 查询**：SEFS 只存索引快照做冷备，工作副本始终在本地 NVMe（见 12.2）。

仍需 P0 实测才能定的四个实现细节：`fallocate` 是否支持、`rename` 跨客户端可见延迟、单目录文件数上限、`mmap` 行为。已收进 16.5 的验收门槛。

---

## 2. 起点：现有能力与复用边界

| 现有能力 | 位置 | 去向 |
| --- | --- | --- |
| 正文抽取（HTML→Markdown、meta、JSON-LD 日期） | `gateway/src/page.rs` | 抽成 `wkb-core` 模块，逻辑照搬，gateway 反向依赖 |
| 域名权威度、时效、rerank | `gateway/src/rank.rs` | 抽成 `wkb-core::rank`，GEO"权威"维度复用同一口径 |
| sitemap 抓取与缓存 | `gateway/src/search.rs` | 抽成 `wkb-core::sitemap`，供发现面使用 |
| 热快照（TTL + 配额 + `/snap/<id>`） | `gateway/src/snapshot.rs` | **保留不动**，作为在线快照；归档快照由 wkbot 提供 |
| 范围搜索 / 工具 API | `gateway/src/search.rs`、`tools_api.rs` | 新增 `local_index` 后端，其余契约不变 |
| 对话搜索 provider | backend `web_search*.go` | 新增 provider 类型 `wellknown_index` |

抽取层下沉到 `wkb-core` 后，gateway 通过同一仓库的 path 依赖引用（`path = "../wkbot/crates/wkb-core"`），避免两份 HTML 解析逻辑漂移。

---

## 3. 规模测算：亿级是什么量级

按 1 亿 URL、单页 15 KB（gzip 传输）、30 KB（归档，含正文与元数据）：

| 指标 | 90 天一轮 | 30 天一轮 |
| --- | --- | --- |
| 平均 QPS | 12.9 | 38.6 |
| 峰值 QPS（×5） | 65 | 193 |
| 出口带宽均值 | 1.5 Mbps | 4.6 Mbps |
| 峰值带宽（×10） | 15 Mbps | 46 Mbps |
| 单轮归档量 | ≈ 3.0 TB | ≈ 3.0 TB |
| 去重后（页级命中 20%） | ≈ 2.4 TB | ≈ 2.4 TB |
| 正文文本量 | ≈ 0.8 TB | ≈ 0.8 TB |
| 倒排索引 | ≈ 200–300 GB | 同 |
| RPDSQL 元数据 | ≈ 40–60 GB 行存（压缩后 15–20 GB） | 同 |

换个说法：**50 万个企业官网 × 平均 200 页 = 1 亿 URL**。这不是"全网"，是一个像样的企业官网池。第一阶段目标就该是这个，而不是"爬遍互联网"。

---

## 4. 总体架构

```
 种子源                         控制面（RPDSQL）
 sitemap / robots  ─┐          ┌──────────────────────────────────────┐
 Common Crawl CDX  ─┤          │ crawl_host / crawl_task（租约队列）   │
 CT 日志 / whois   ─┼─────────▶│ interest_event / geo_target          │
 行业名录/客户名单  ┤          │ page_version / segment_manifest      │
 用户提问中的 URL  ─┘          └───────┬───────────────────┬──────────┘
                                       │ 两级租约 claim     │ 提交点
                             ┌─────────▼───────────────────▼─────────┐
                             │ wkbot（抓取器，可多主机多实例）        │
                             │ frontier → robots → fetch → extract   │
                             │        → dedup → pack                 │
                             └───┬──────────────────────────┬────────┘
                     WARC 段 / Parquet│                      │ 元数据
                             ┌───────▼──────────┐    ┌──────▼─────────┐
                             │ SEFS（分布式 FS） │    │ RPDSQL          │
                             │ /wkbot/warc       │    │ 控制 + 分析     │
                             │ /wkbot/parquet    │    │ + manifest     │
                             │ /wkbot/index      │    └──────┬─────────┘
                             └───────┬───────────┘           │
                                     │ 发布/加载              │ 聚合
                             ┌───────▼───────────┐            │
                             │ wksearch（Tantivy）│◀───────────┘
                             │ 16 分片，本地 NVMe │
                             └───────┬───────────┘
                                     │ HTTP
                             ┌───────▼───────────┐
                             │ gateway（编排+热快照）│
                             └───────┬───────────┘
                                     │
                     ┌───────────────▼─────────────────┐
                     │ backend 对话/知识库 · frontend 看板 │
                     └─────────────────────────────────┘
```

三条硬约束：

1. **wkbot 与 gateway 不共享进程、不共享数据库连接**，只通过 HTTP 与 SEFS 路径协作。
2. **原始字节只存一份**，搜索和 GEO 从同一份派生；"再抓一遍拿更准数据"会毁掉时间序列可比性。
3. **控制面走 RPDSQL 行存，分析面走 RPDSQL 汇总表**，不要让一套 schema 同时干队列和 OLAP。

---

## 5. 仓库结构

```
wellknown-agent/
├── gateway/                     # 不变：LLM 代理 + 范围搜索 + 热快照
├── wkbot/                       # 新增：WellKnownBot（独立 workspace，不依赖 gateway 的 crate）
│   ├── Cargo.toml               # workspace + bin: wkbot / wkbench
│   ├── src/main.rs              # P0 采集入口：--url 单页 / --seeds 批量
│   ├── src/bin/wkbench.rs       # SEFS 底座基准（§16.5 六项）
│   ├── crates/
│   │   ├── wkb-core/            # url_canon / extract / robots / rank / simhash / timeutil
│   │   ├── wkb-store/           # layout / warc / manifest / mysql_db
│   │   └── wkb-crawl/           # fetch（ureq，P1 换 reqwest+h2）
│   ├── sql/0001_init.sql        # RPDSQL DDL（时间列统一 BIGINT epoch ms）
│   ├── deploy/                  # wkbot@.service + wkbot.env.example
│   └── seeds.example.txt
├── backend/  frontend/  server.py  assets/
```

P0 只落地上面这些目录。`wkb-api`、`wkgeo`、`wksearch`、`wkctl` 是 P2/P3 的事，不提前建空壳；
`wkb-core` 先与 `gateway/src/page.rs` 并存，P1 再把抽取收敛成共享 crate，由 gateway 单向依赖 `wkb-core`。
将来要拆成独立仓库，只需改 path。

---

## 6. 抓取分档：L0 / L1 / L2

| 档位 | 域名规模 | 频率 | 深度 | 渲染 | 用途 |
| --- | --- | --- | --- | --- | --- |
| **L0 关注域** | 1 千–1 万 | 每日 | 全站核心页 + 变化页 | 是（CDP） | 客户/重点企业 GEO 审计、竞品对比 |
| **L1 企业官网池** | 10 万–50 万 | 每周 | 首页 + 栏目 + 产品/关于/新闻 | 按需 | GEO 评分主样本、搜索召回 |
| **L2 广度池** | 100 万–1 亿 | 每季 | 首页 + sitemap 前 N 页 | 否 | 通用搜索、长尾召回 |

请求预算：L0 5%、L1 25%、L2 70%；业务价值几乎全在 L0+L1。

分档的工程意义在于渲染成本：静态抓取 650 ms/页、几乎零 CPU；CDP 渲染 3–8 s/页、单实例 4–8 并发。L0 全渲染（1 万域名 × 500 页 = 500 万页/月）需要 2–3 个渲染实例，L2 绝不渲染。

---

## 7. 发现：1 亿 URL 从哪来

| 来源 | 量级 | 成本 | 说明 |
| --- | --- | --- | --- |
| **sitemap 递推** | 单域名 10²–10⁵ | 极低 | 读 `robots.txt` 的 Sitemap 行，递归 sitemap index；复用现有 `sitemap_fallback` |
| **Common Crawl CDX 索引** | 每月 20–30 亿 URL | 极低 | 只查索引（URL/时间/状态），不下载 WARC；用于冷启动和补长尾 |
| **站内链接扩展** | 每页 20–100 条 | 低 | 广度优先，深度 ≤ 3，同域优先 |
| **Certificate Transparency** | 每天新增 10⁵ 域名 | 低 | 抓新站最快，适合 GEO 增量 |
| **行业名录 / 协会 / 黄页** | 10⁴–10⁶ | 中 | 中国企业官网最靠谱的批量来源 |
| **用户提问里的 URL/品牌词** | 每天 10³ | 零 | 最高优先级，直接进 L0 |

企业官网识别（决定 L1 质量）：页脚 ICP 备案号、`schema.org/Organization`、about 页、企业邮箱域名一致、whois 注册主体，规则为主 + 小模型兜底，准确率 90% 即可用。

明确不做：不追求"爬遍全网"。L2 种子只取 Tranco/Crux 前 100 万 + 已有索引外链，其余靠需求驱动。

---

## 8. 调度：两级租约队列（不依赖 SKIP LOCKED）

RPDSQL 已确认走 MySQL 协议并支持事务，但**跨分片的 `SKIP LOCKED` 仍不可依赖**。改用**租约 + 乐观锁**：先查候选，再按主键 `UPDATE ... WHERE state='queued'`，用 `affected_rows` 判断是否抢到；所有语句落在单分片，事务只包一层短提交。

### 8.1 两级租约

1. **域名租约**：先抢域名，保证同一站点同一时刻只有一个 worker 在抓，天然满足 politeness。
2. **任务租约**：域名到手后再领该域名下最多 N 条 URL。

```sql
-- ① 抢域名（每批 8 个）
SELECT id, host, crawl_delay_ms, max_concurrency
  FROM crawl_host
 WHERE status = 'active'
   AND next_fetch_at <= NOW(3)
   AND (lease_until IS NULL OR lease_until < NOW(3))
 ORDER BY priority DESC, next_fetch_at
 LIMIT 8;

UPDATE crawl_host
   SET lease_owner = ?, lease_until = NOW(3) + INTERVAL 120 SECOND
 WHERE id IN (?, ?, ...) AND (lease_until IS NULL OR lease_until < NOW(3));

-- ② 领该域名下的 URL
SELECT id, url, url_sha, depth, kind
  FROM crawl_task
 WHERE host_id = ? AND state = 'queued' AND next_at <= NOW(3)
 ORDER BY next_at LIMIT ?;

UPDATE crawl_task SET state = 'leased', lease_owner = ?,
       lease_until = NOW(3) + INTERVAL 120 SECOND
 WHERE id IN (...) AND state = 'queued';
```

- 心跳每 30 s 续租；进程崩溃后租约 120 s 自然过期，任务回 `queued`（`attempts + 1`）。
- `attempts > 3` 进 `failed`，域名 `error_streak` 累加；连续 3 次进 `blocked`，退避 24 h。
- 全流程幂等：同 URL 重复抓取只新增一条 `page_version`，`content_sha` 相同标 `unchanged`。
- `affected_rows = 0` 说明被别的 worker 抢先，直接跳过，不重试；只有 `= 1` 才算持有租约。

### 8.2 优先级

```
priority(d) = 0.45·I_tenant(d) + 0.20·I_global(d) + 0.15·A(d) + 0.10·F(d) + 0.10·G(d)
```

`I_tenant` 时间衰减（半衰期 14 天）、`I_global` 拉普拉斯平滑、`A` 取 `rank::authority/4`、`F` 时效需求、`G` GEO 价值（有 agent-card/schema.org/在监测集）。

强制 **10% 探索配额**（Thompson 采样），否则索引会被几个热门站锁死。

---

## 9. 抓取实现（wkbot）

```
wkbot/crates/wkb-crawl/
├── frontier.rs      # 两级租约、优先级、重试
├── fetcher.rs       # reqwest + rustls，HTTP/2，gzip/br，代理，超时
├── robots.rs        # 解析 + 24h 缓存 + Crawl-delay
├── politeness.rs    # 域名 AIMD 限速 + 全局 IP 令牌桶
├── render.rs        # CDP 渲染（仅 L0，可开关）
└── pipeline.rs      # fetch → extract → dedup → pack 流水线
```

关键实现点：

1. **流式截断**：读到 `max_bytes`（默认 2 MB）即停；`Content-Type` 白名单只放 `text/html`、`application/xhtml+xml`、`application/json`、`text/plain`、`application/xml`。
2. **抽取**：`wkb-core::extract` 产出 `PageDoc { title, text, markdown, jsonld[], links[], lang, published_at, ssr_ratio }`；`ssr_ratio` 是原始 HTML 文本长度 / 渲染后长度，GEO"SSR 可见"指标直接用它。
3. **渲染判定**：静态正文 < 200 字且含 `__NEXT_DATA__` / `window.__NUXT__` / 空 `#app` → 标 `needs_render`，进 L0 渲染队列，不当场渲染。
4. **去重**：URL 规范化 + sha256；正文 SimHash（64 bit，汉明 ≤ 3 归并）；站点模板指纹。
5. **打包**：每 256 MB 或 30 分钟封一个 WARC 段，写满后 `seal`，不再追加。
6. **背压**：pipeline 用有界 channel（容量 = 并发 × 4），写盘慢时自动降速，绝不无限堆内存。

`render.rs` 用 CDP（`chromium --headless=new --remote-debugging-port`），每实例串行、外层并发 4–8；只对 L0 与显式标记页启用，域名白名单控制。

---

## 10. 存储设计：SEFS + RPDSQL

### 10.1 页面不能一页一文件

1 亿个 30 KB 小文件，对任何分布式文件系统都是元数据灾难：inode/目录项、副本一致性、GC 扫描全部放大 3–4 个数量级。

**方案：WARC 段打包**。每段 256 MB，装约 8,000–10,000 页；SEFS 上只有上万个大文件/轮，RPDSQL 记每页在段内的 `(seg_id, offset, len)`。这是 Facebook Haystack、Common Crawl、Internet Archive 的共同做法。

1 亿页/轮 ≈ **12,000 个段**，一年 4.4 万个段文件——任何分布式 FS 都能轻松扛住。

### 10.2 SEFS 目录规划

```
/wkbot/
├── warc/2026/12/11/seg-01JQ8Z...warc.zst            # 原始响应（WARC 1.1，zstd）
├── parquet/page/dt=2026-12-11/shard=0037/*.parquet  # 派生字段（512 MB/文件）
├── parquet/audit/dt=2026-12-11/*.parquet            # GEO 审计证据
├── index/tantivy/shard=00/seg-*                     # 倒排分片（构建产物）
├── index/CURRENT                                    # 版本指针（内容是 manifest id）
├── blob/ab/cd/<sha256>                              # 仅大对象（PDF/图片/附件）
└── export/                                          # 对外导出、备份
```

约定（按 POSIX + 单写者）：

- **单写者**：段文件用 `open(O_CREAT|O_EXCL)` 创建，一个段只由一个 worker 写；`seal` 后 `chmod 0444` 转只读。互斥靠 RPDSQL 租约，不用 `flock`。
- **顺序写 + 预分配**：`fallocate` 预留 256 MB，避免分布式 FS 随机块分配；P0 探测到不支持时，降级为 1 MB 块顺序写（吞吐损失可接受）。
- **fsync 粒度**：每 1000 条或 4 MB 做一次 `fdatasync`，目标 p99 ≤ 50 ms；绝不每条 fsync。
- **rename 只用于指针**：POSIX 下同客户端 `rename` 原子，可用于 `index/CURRENT` 切换；跨客户端可见性仍以 RPDSQL manifest 为准。
- **容量靠 statfs**：每小时 `statfs("/mnt/sefs")` 上报使用率，> 85% 告警并暂停 L2 抓取。
- **blob 只放大对象**：HTML 正文一律进 WARC，不单独存 CAS 文件，避免重新引入小文件问题。

### 10.3 为什么还保留 CAS 语义

跨站转载（同一篇通稿出现在 500 个站）如果每站都存原始字节，3 TB 会翻几倍。做法：

- `page_version.content_sha` 相同 → 不重复写 WARC record，只写一条引用（`seg_id = NULL`, `ref_sha = ...`）。
- 真正的字节只保留第一次抓取的那份。
- 代价：回放时按 `ref_sha` 跳转一次，多一跳，但省 20–40% 空间。

### 10.4 提交协议（关键）

SEFS 是 POSIX 语义，但跨客户端的目录可见性可能有秒级延迟，因此**用 RPDSQL 的 manifest 状态做提交点**（类似 Iceberg/Delta），而不是靠 rename：

```
1. 创建段文件（O_EXCL），登记 segment_manifest(state='open')；顺序写，每 4 MB fdatasync
2. 段写满 → fdatasync → 计算 crc32 → close
3. UPDATE segment_manifest SET state='sealed', bytes=?, records=?, crc32=?   -- 提交点 A
4. 批量 INSERT page_version（幂等键：(seg_id, seq)），可跨分片
5. UPDATE segment_manifest SET state='committed'                            -- 可见性开关，提交点 B
```

- **只有第 3、5 步是提交点**，各为一条单行语句的短事务，不涉及跨分片事务。
- 第 4 步允许部分成功：重放时按 `(seg_id, seq)` 唯一键 `INSERT IGNORE` 补齐，最终一致。
- 崩在 1–3：SEFS 留孤儿段，`state='open'` 超时后 GC，按 WARC 长度前缀截断到最后完整记录，可回收 95% 数据。
- 崩在 4–5：manifest 停在 `sealed`，`wkbot` 启动时扫描补写，补齐后置 `committed`。
- 检索只读 `committed` 的段，永远看不到半截数据。

### 10.5 生命周期

| 层 | 内容 | 介质 | 保留 |
| --- | --- | --- | --- |
| 归档 | WARC 段 | SEFS（HDD 池） | 永久（支持域名级 purge） |
| 派生 | Parquet | SEFS | 24 个月 |
| 索引 | Tantivy 分片 | SEFS 发布 + 本地 NVMe 加载 | 最近 2 轮 |
| 热快照 | 单页 Markdown | gateway 本地盘 | 现有 TTL 策略不变 |

---

## 11. RPDSQL 数据模型

> **DDL 已落地：`wkbot/sql/0001_init.sql` 为准，本节保留设计意图与偏差说明。**
> 实际实现与下面草稿的差异：①所有时间列改为 `BIGINT` epoch 毫秒（避开驱动时区问题，跨语言一致）；
> ②`page_version` **不做分区**——MySQL 系要求分区表的每个唯一键都包含分区列，那会毁掉 `uk_seg_seq` 的幂等语义，
> 保留期改由「汇总 + 按段删除」处理；③`crawl_host` 以 `host` 为主键，省掉无用的自增 id；
> ④`geo_audit` 用 `JSON` 存明细，不支持时降级 `MEDIUMTEXT`（见 11.4）。

RPDSQL 已确认 MySQL 协议且支持事务，下面 DDL 按 MySQL 8 语法写。仍需实测的几个点：`AUTO_INCREMENT` 是否全局唯一、`PARTITION BY RANGE COLUMNS` 是否支持、跨分片事务代价——设计上已尽量规避（见 11.4）。

### 11.1 控制面

```sql
CREATE TABLE crawl_host (
  id              BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  host            VARCHAR(255) NOT NULL,
  registrable     VARCHAR(255) NOT NULL,          -- eTLD+1
  tier            TINYINT NOT NULL DEFAULT 2,
  priority        FLOAT NOT NULL DEFAULT 0,
  robots_json     JSON,
  crawl_delay_ms  INT NOT NULL DEFAULT 1000,
  max_concurrency TINYINT NOT NULL DEFAULT 1,
  next_fetch_at   DATETIME(3) NOT NULL,
  lease_owner     VARCHAR(64) NULL,
  lease_until     DATETIME(3) NULL,
  last_fetch_at   DATETIME(3) NULL,
  error_streak    INT NOT NULL DEFAULT 0,
  status          VARCHAR(16) NOT NULL DEFAULT 'active',
  UNIQUE KEY uk_host (host),
  KEY idx_due (status, next_fetch_at, priority)
);

CREATE TABLE crawl_task (
  id           BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  host_id      BIGINT UNSIGNED NOT NULL,
  url          VARCHAR(2048) NOT NULL,
  url_sha      BINARY(32) NOT NULL,
  kind         VARCHAR(16) NOT NULL DEFAULT 'page',   -- page/sitemap/robots/agent-card/llms
  depth        TINYINT NOT NULL DEFAULT 0,
  state        VARCHAR(16) NOT NULL DEFAULT 'queued',
  lease_owner  VARCHAR(64) NULL,
  lease_until  DATETIME(3) NULL,
  attempts     SMALLINT NOT NULL DEFAULT 0,
  next_at      DATETIME(3) NOT NULL,
  http_status  SMALLINT NULL,
  content_sha  CHAR(64) NULL,
  fetched_at   DATETIME(3) NULL,
  UNIQUE KEY uk_url (url_sha),
  KEY idx_claim (host_id, state, next_at)
);
```

### 11.2 归档与分析

```sql
CREATE TABLE segment_manifest (
  seg_id     CHAR(26) PRIMARY KEY,          -- ULID
  kind       VARCHAR(8) NOT NULL,           -- warc/parquet/index
  path       VARCHAR(512) NOT NULL,
  bytes      BIGINT NOT NULL,
  records    INT NOT NULL,
  crc32      BIGINT NOT NULL,
  first_at   DATETIME(3) NOT NULL,
  last_at    DATETIME(3) NOT NULL,
  state      VARCHAR(8) NOT NULL,           -- open/sealed/committed/gc
  owner      VARCHAR(64) NULL
);

CREATE TABLE page_version (
  id          BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  domain      VARCHAR(255) NOT NULL,
  url_hash    BIGINT UNSIGNED NOT NULL,
  url         VARCHAR(2048) NOT NULL,
  fetched_at  DATETIME(3) NOT NULL,
  http_status SMALLINT,
  mime        VARCHAR(64),
  bytes       INT,
  content_sha CHAR(64),
  ref_sha     CHAR(64),                     -- 命中去重时指向首份
  title       VARCHAR(512),
  lang        VARCHAR(16),
  text_len    INT,
  simhash     BIGINT UNSIGNED,
  flags       INT UNSIGNED,                 -- bit0 agent_card, bit1 llms, bit2 org_schema,
                                            -- bit3 faq_schema, bit4 ssr_visible, bit5 robots_ai
  seg_id      CHAR(26),
  seq         INT NOT NULL,                 -- 段内序号，幂等键
  seg_offset  BIGINT,
  seg_len     INT,
  KEY idx_domain_time (domain, fetched_at),
  KEY idx_sha (content_sha),
  KEY idx_flags (flags),
  UNIQUE KEY uk_seg_seq (seg_id, seq)
) PARTITION BY RANGE COLUMNS(fetched_at) (
  PARTITION p202612 VALUES LESS THAN ('2027-01-01'),
  PARTITION p202701 VALUES LESS THAN ('2027-02-01')
  -- 按月预建，保留 36 个月
);
```

```sql
CREATE TABLE geo_audit (
  id             BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  domain         VARCHAR(255) NOT NULL,
  url            VARCHAR(2048) NOT NULL,
  audited_at     DATETIME(3) NOT NULL,
  rubric_version SMALLINT NOT NULL,
  score_total    TINYINT UNSIGNED,
  s_discover     TINYINT UNSIGNED,
  s_agent        TINYINT UNSIGNED,
  s_schema       TINYINT UNSIGNED,
  s_extract      TINYINT UNSIGNED,
  s_authority    TINYINT UNSIGNED,
  s_aeo          TINYINT UNSIGNED,
  findings       MEDIUMTEXT,               -- JSON：逐项证据 + 位置
  agent_card     MEDIUMTEXT,               -- 原始 JSON，截断 64 KB
  KEY idx_domain_time (domain, audited_at)
) PARTITION BY RANGE COLUMNS(audited_at) ( ... );
```

### 11.3 预聚合（应对 RPDSQL 无列存的情况）

分析查询（"这个域名 90 天分数趋势""行业分位"）不要直接扫 `page_version`，用日粒度汇总表：

```sql
CREATE TABLE domain_stat_daily (
  domain        VARCHAR(255) NOT NULL,
  dt            DATE NOT NULL,
  pages_fetched INT,
  pages_new     INT,
  pages_changed INT,
  agent_card    TINYINT,      -- 0/1/2（2=合规）
  schema_org    TINYINT,
  llms_txt      TINYINT,
  robots_ai     TINYINT,      -- 0=封 1=放行
  avg_score     DECIMAL(5,2),
  PRIMARY KEY (domain, dt)
);

CREATE TABLE geo_score_daily (
  domain   VARCHAR(255) NOT NULL,
  dt       DATE NOT NULL,
  score    TINYINT UNSIGNED,
  rank_in_industry SMALLINT,
  PRIMARY KEY (domain, dt)
);
```

日汇总由 `wkgeo` 每天 03:00 跑增量聚合（按 `fetched_at` 水位线），复杂度 O(当天新增)，不随历史增长。

### 11.4 已确认、待探测与降级

| 项 | 状态 | 说明与对策 |
| --- | --- | --- |
| 协议 / 事务 | ✅ 已确认 MySQL + 事务 | `mysql` crate（rustls）；P0 单条语句即幂等，事务只包短提交 |
| `UPDATE ... LIMIT` | ⚠️ 不依赖 | 改按主键批量 UPDATE，用 `affected_rows` 判抢占 |
| 跨分片事务 | ⚠️ 不依赖 | 可见性靠 manifest 状态机；`page_version` 按段先删后插补写 |
| 自增主键全局唯一 | ❓ P0 探测 | 若只是分片内自增，改用 ULID/雪花 ID 作主键 |
| 按月分区 | ❌ 不用 | 唯一键必须含分区列，会破坏 `uk_seg_seq`；保留期用「汇总 + 删段」实现 |
| 1 亿行 `page_version` | ❓ P0 压测 | 超预期则热数据 90 天，冷数据下沉 Parquet |
| JSON 类型 | ✅ 可用 | `geo_audit.detail/improvement` 保留 JSON |

**先在 wkbot 里做一层 `MetaDb` trait**（claim/commit/query），实现 `RpdsqlDb` 与 `MysqlDb`（本地 docker，方言一致）两份。RPDSQL 出问题时有降级路径，开发机也不依赖内网。

### 11.5 RPDSQL 兼容性实测（2026-12-11，5.0.2-RPDSQL）

在 `192.168.31.207:13316` 的 `wkbot` 库上实跑 DDL、单页抓取和 3 URL 批量抓取，结论如下。这些是 SQL 层能力边界，不是配置问题：

| 项 | 实测结果 | 代码里的应对 |
| --- | --- | --- |
| 握手 / 文本协议 | ✅ 可用 | `mysql` crate 直连，DSN 不需额外参数 |
| prepared statement | ❌ `Packets out of sync` | 全部语句走文本协议，字符串用驱动 `Value::as_sql` 转义 |
| `SELECT @@max_allowed_packet` | ❌ 返回空 | 连接时显式设 64 MB，否则驱动报 "Could not setup connection" |
| PRIMARY KEY / UNIQUE | ❌ **解析但不强制**，重复插入产生多行 | 幂等改为「按 `seg_id` 先 DELETE 再 INSERT」，不依赖约束 |
| `ON DUPLICATE KEY` / `INSERT IGNORE` / `VALUES(col)` | ❌ 语法不支持 | DDL 与写入路径都不再使用 |
| UPDATE / DELETE 的 WHERE | 仅支持单个 `col OP value` | 复合条件（如 `state='open' AND first_at<?`）移到应用层过滤 |
| `BIGINT UNSIGNED` | 归一化为有符号 `BIGINT` | 64 位哈希按 `as i64` 位模式写入 |
| 前缀索引 `col(191)`、列名 `shard` | ❌ | 改全列索引；列名改 `shard_id` |
| JSON 列 | ✅ 可用 | 保留 |

影响：**幂等语义从"数据库唯一键"下移到"单写者 + 按段重放"**。这不是退步——段本来就是单写者，删除+重插比跨分片唯一约束更可控，也不依赖 RPDSQL 的约束实现。

---

## 12. 索引与检索

### 12.1 倒排选型

| 方案 | 1 亿文档 | 运维 | 结论 |
| --- | --- | --- | --- |
| **Tantivy 自建分片** | 是，200–300 GB | 低（同栈） | **采用** |
| Elasticsearch | 是（3 节点） | 高 | 不上，除非将来需要复杂聚合 |
| Quickwit | 是 | 低 | 被 Datadog 收购后路线图放缓，观望 |
| Meilisearch / Typesense | 否（内存态） | 低 | 只适合站点内搜索 |

### 12.2 分片与发布

- 按 `hash(domain) % 16` 分 16 片，每片独立 commit/merge。
- `wkbot` 构建 → 写 SEFS `index/tantivy/shard=NN/` → 提交 `index_manifest` → `wksearch` 拉取到本地 NVMe → 原子切换 reader。
- 查询并发 16 片 + 归并，1 亿文档规模 p95 约 50–80 ms。
- 索引字段：`domain, url, title, text, lang, published_at, fetched_at, authority, flags, content_sha, simhash`。

SEFS 的 `mmap` 行为未验证，索引工作副本一律放本地 NVMe；SEFS 只存 `index/tantivy/` 快照做冷备与二次加载，避免把查询延迟绑在分布式 FS 的页缓存上。`wksearch` 启动时校验 `index/CURRENT` 指向的 manifest 与本地副本一致，不一致就整片重新拉取。

### 12.3 检索链路

```
query
 ├─ Tantivy 16 片召回（top 80）
 ├─ RRF 融合（若启用向量：Qdrant top 80，k=60）
 ├─ rerank（authority + freshness + 词命中密度）
 ├─ 覆盖判定：top1 达标且在索引内 → 返回
 └─ 否则回落 SearXNG / DeepSeek → 合并二次排序
```

向量层可选，P3 再上；先纯 BM25 把链路跑通，避免过早引入第四套存储。若要上，Qdrant 放 30.157，只对 L1+L2 高质量页建索引（约 3,000–5,000 万条）。

---

## 13. 与对话、知识库、用户关注度结合

### 13.1 兴趣信号

| 信号 | 来源 | 权重 | 更新 |
| --- | --- | --- | --- |
| 显式关注 | 用户添加监测域名/主题 | 最高 | 即时 |
| 对话引用 | 回答引用的 `snapshot_id` 对应域名 | 高 | 实时 |
| 检索词与点击 | gateway search 日志 | 中 | 小时 |
| 知识库主题 | 企业 KB 文档 embedding 聚类 | 中 | 日 |
| 行业归属 | 官网分类器 | 低 | 周 |

### 13.2 反哺闭环

对话中引用的页面 → 写 `interest_event(domain, url, kind='cited')` → 该 URL `next_at = now() + 1h` 加急重抓。限速：单域名每小时最多 3 次，避免用户连续追问把站点打爆。

### 13.3 检索与引用

- `wksearch` 返回 `snapshot_id = "wk:" + content_sha`。
- gateway `/snap/<id>` 先查本地热快照，未命中且以 `wk:` 开头 → 反代 `wkbot /v1/doc/<sha>`，返回归档正文。
- 前端引用展示不变，用户体验上"点开就能看到当时的页面"。

### 13.4 知识库沉淀

GEO 周报（评分变化、新增/失效 agent-card、robots 封锁变化）以 Markdown 写入 `builtin_knowledge` 的"GEO 月报"库，用户可直接问"我们官网这周为什么掉分"。

---

## 14. GEO / AEO 监测

### 14.1 概念

- **GEO**：让内容更容易被生成式引擎（ChatGPT / Perplexity / AI 搜索）引用。
- **AEO**：让内容更容易成为直接答案（FAQ、结构化数据、精选摘要）。
- 二者检测项高度重叠，一套审计、两个评分视图即可。

### 14.2 检测项（全部来自一次抓取）

**A. 机器可发现性（20）**

| 检测项 | 判定 | 分 |
| --- | --- | --- |
| robots 放行 AI 爬虫 | GPTBot / OAI-SearchBot / ClaudeBot / Google-Extended / PerplexityBot / CCBot / Bytespider 的 Disallow | 8 |
| sitemap 有效且新鲜 | `<lastmod>` 90 天内，URL 数 > 10 | 5 |
| llms.txt / llms-full.txt | 存在且格式合规（H1 + 链接列表） | 4 |
| canonical / hreflang | 无自指错误，语言版本互链 | 3 |

**B. Agent 就绪度（20）**

| 检测项 | 判定 | 分 |
| --- | --- | --- |
| Agent Card 存在且合规 | `/.well-known/agent-card.json`（v0.3+），兼容旧路径 `/.well-known/agent.json`；校验 `name/description/version/supportedInterfaces/capabilities/defaultInputModes/defaultOutputModes/skills` | 10 |
| A2A 接口可达 | `supportedInterfaces[0].url` 探活（200/401/405 均算可达） | 4 |
| MCP / OpenAPI 声明 | `/.well-known/mcp.json`、`/.well-known/openapi.json`、`/openapi.json`（事实约定，只加分不扣分） | 3 |
| skills 完整度 | 每个 skill 有 `id/name/description/tags`，描述 ≥ 20 字 | 3 |

**C. 结构化语义（20）**

| 检测项 | 判定 | 分 |
| --- | --- | --- |
| Organization / LocalBusiness | JSON-LD 含 `name/url/logo/sameAs` | 6 |
| Product / Offer | 产品页有 `Product` + `offers` | 5 |
| FAQPage / HowTo | 问答结构可解析 | 5 |
| 实体消歧 | `sameAs` 指向维基/企查查/领英等权威实体 | 4 |

**D. 内容可抽取性（20）**

| 检测项 | 判定 | 分 |
| --- | --- | --- |
| SSR 可见正文 | 原始 HTML 正文 ≥ 500 字，`ssr_ratio` > 0.8 | 6 |
| 结构清晰 | H1 唯一、H2/H3 连续、段落 80–300 字 | 5 |
| 问答式结构 | 出现「是什么/为什么/如何」小标题或 FAQ 块 | 5 |
| 事实密度 | 含数字/年份/规格/表格的句子 ≥ 15% | 4 |

**E. 权威与信任（10）**

| 检测项 | 判定 | 分 |
| --- | --- | --- |
| 域名权威 | `rank::authority_for` 映射 0–4 → 0–6 | 6 |
| 主体可信 | ICP 备案 / 关于页 / 联系方式 / 隐私政策 | 4 |

**F. 答案引擎实测（10）**

| 检测项 | 判定 | 分 |
| --- | --- | --- |
| SoMV | 固定 query 集下品牌被提及/引用比例 | 10 |

总分 100，`rubric_version` 随规则变更递增。**规则一改就升版本号并重算历史**（用归档字节重跑，不重新抓网），否则趋势曲线出现假拐点。

### 14.3 SoMV 怎么跑不烧钱

- query 集：每行业 50–200 条，来自真实提问 + 竞品对比问法。
- 引擎：本地 qwen3-30b（免费，每周全量）+ 外部 API（GPT/Claude/Gemini/Perplexity，每月 3–5 千次）。
- 判定全用规则：品牌名/域名出现 → `mentioned`；带引用链接 → `cited`；首个提及位置 → `rank_position`。不调用 LLM 打分。
- 成本：约 ¥1,000–1,500/月。

### 14.4 趋势怎么做才可信

1. **同口径**：历史数据可追溯到同一 `rubric_version` 与同一抓取策略。
2. **只存变化**：每次抓取写一行 `page_version`，但 diff 只对 `content_sha` 变化页计算。
3. **关键事件流**：agent-card 新增/消失、schema 降级、robots 开始封 AI bot、llms.txt 上线——比分数更有故事。
4. **分位而非绝对值**："同行业 200 个站里第 38 位"比"72 分"更能被客户理解。

---

## 15. 接口与代码落位

### 15.1 服务接口

| 服务 | 端口 | 接口 |
| --- | --- | --- |
| `wkbot` | 9160 | `GET /healthz`、`POST /v1/seeds`、`GET /v1/status`、`GET /v1/doc/<sha>`、`POST /v1/purge` |
| `wkgeo` | — | 定时任务（systemd timer），无 HTTP |
| `wksearch` | 9161 | `POST /v1/search`（内部）、`GET /v1/stats` |
| `wkctl` | — | CLI：`seeds add/list`、`status`、`refetch`、`purge`、`audit run` |

鉴权：内部 Bearer token（`/etc/wkbot/wkbot.env` 的 `WKBOT_INTERNAL_TOKEN`），与 gateway 的 admin token 分离。

> P0 的 `wkbot` 是**纯 CLI**（`--url` / `--seeds`），没有 HTTP 服务；上表 9160 的接口属于 P1，
> 先有稳定归档，再有 daemon 与 API，避免把控制面绑在还没验证的存储语义上。

### 15.2 改动清单

| 模块 | 改动 |
| --- | --- |
| `wkbot/` | 全新 workspace（见第 5 节） |
| `gateway/src/search.rs` | 抽 `page.rs`/`rank.rs` 到 `wkb-core`，改依赖引用；新增 `local_index` 后端 |
| `gateway/src/http.rs` | `/snap/<id>` 增加 `wk:` 前缀反代到 wkbot |
| `backend/.../web_search_provider.go` | 新增 provider 类型 `wellknown_index` |
| `backend/.../geo_report.go` | 周报生成 → builtin knowledge |
| `backend/migrations/versioned/000144_*.up.sql` | PG 侧：`geo_target`、`interest_event`、`crawl_seed` |
| `frontend/src/views/geo/` | 域名列表、评分雷达、趋势、问题清单、竞品对比 |
| `wkbot/deploy/` | `wkbot@.service`、`wkbot.env.example`、`baseline.md`；P2 再加 `wksearch.service`、`wkgeo.timer` |

注意：**gateway 不新增任何抓取代码**，只增加一个后端和一个代理分支，保持"薄"。

---

## 16. 部署与运维

### 16.1 拓扑

| 主机 | 角色 | 说明 |
| --- | --- | --- |
| 208 | 抓取出口 | 有公网、tinyproxy；跑 `wkbot`（L1/L2 静态抓取） |
| 206 | 应用 + 控制面 | gateway、backend、`wksearch`、RPDSQL 客户端 |
| 30.157 | 渲染 + 备份 | CDP 渲染实例、`wkgeo`、SEFS 副本 |
| SEFS | 存储 | 挂载点 `/mnt/sefs`，wkbot 写 `/mnt/sefs/wkbot/` |

### 16.2 运行参数

```json
{
  "worker_id": "208-a",
  "fetch": { "concurrency": 128, "timeout_ms": 15000, "max_bytes": 2097152 },
  "host":  { "default_qps": 0.5, "max_qps": 2, "lease_sec": 120 },
  "warc":  { "segment_bytes": 268435456, "flush_records": 1000, "dir": "/mnt/sefs/wkbot/warc" },
  "rpdsql": { "dsn": "...", "pool": 32, "batch": 5000 },
  "render": { "enabled": true, "endpoint": "http://30.157:9222", "max_concurrency": 6 }
}
```

### 16.3 可观测性

| 指标 | 说明 |
| --- | --- |
| `wkb_fetch_total{status,tier}` | 抓取计数 |
| `wkb_fetch_latency_ms` | p50/p95/p99 |
| `wkb_active_hosts` | 当前持有域名租约数 |
| `wkb_queue_depth{state}` | 队列水位 |
| `wkb_warc_bytes_total` | 归档增量 |
| `wkb_commit_lag_sec` | 写盘到 RPDSQL 提交的延迟 |
| `wkb_orphan_segments` | 孤儿段数量（GC 健康度） |

告警阈值：`commit_lag > 300s`、`orphan_segments > 50`、`queued > 500 万`、`5xx 比例 > 5%`。

### 16.4 上线前必做的故障演练

| 场景 | 预期 | 验证方法 |
| --- | --- | --- |
| 抓取进程 kill -9 | 租约 120 s 后自动回收，无重复入库 | 抓取中 kill，观察 10 分钟 |
| SEFS 短暂不可写 | pipeline 背压，队列堆积，恢复后续写 | 临时卸载挂载点 |
| RPDSQL 主节点切换 | 事务失败重试，manifest 无半提交 | 主动切换 |
| 段文件损坏 | 按 WARC 长度前缀截断，保留完整记录 | 人为截断文件尾部 |

### 16.5 底座基准（P0 上线门槛）

这六项在 P0 第一周就要跑完，任何一项不达标都先改设计，不要往下写业务代码：

| 测试 | 方法 | 通过线 |
| --- | --- | --- |
| 顺序写吞吐 | 单线程 256 MB 顺序写 + 末尾 `fdatasync` | ≥ 150 MB/s |
| fsync 延迟 | 1000 次 4 MB 写入，统计 p99 | ≤ 50 ms |
| 大目录性能 | 单目录 5 万文件 `readdir` | ≤ 2 s |
| 跨客户端可见性 | A 机写/rename，B 机 `stat` 可见 | ≤ 1 s |
| 段截断恢复 | 人为截断 WARC 尾部后重启扫描 | 100% 完整记录可读 |
| 租约并发 | 8 进程并发 claim 10 万任务 | 零重复领取，≥ 200 次/s |

`fallocate`、`mmap`、`AUTO_INCREMENT` 全局唯一、`PARTITION` 支持四项在同一次基准里顺便探明，结论写进 `wkbot/deploy/baseline.md`。

---

## 17. 容量与成本

| 项 | 规格 | 成本 |
| --- | --- | --- |
| 抓取节点 | 8C16G / 200GB SSD（复用 208） | ¥0 |
| SEFS 存储 | 4×8TB HDD（RAID5，可用 24TB） | ≈ ¥6,000 一次性 |
| RPDSQL | 自有产品，4C16G × 2 | license 内部 |
| 渲染节点 | 8C16G（复用 30.157） | ¥0 |
| 出口带宽 | 峰值 20–50 Mbps | 现有专线 |
| 代理 IP | 企业官网可不用；境外另计 | ¥0 或 ¥2,000–5,000/月 |
| 模型调用 | 本地 qwen3-30b + 外部抽样 | ¥0–1,500/月 |

首年增量现金支出约 ¥1 万（主要是硬盘），主要投入是开发时间。

---

## 18. 合规与风险

| 风险 | 处置 |
| --- | --- |
| robots / 服务条款 | 默认遵守；商业站明确禁止则只保留"用户主动提交单页抓取" |
| 爬虫身份 | UA 带用途与联系方式，公开出口 IP 段，支持反查 |
| 个人信息 | 入索引前对手机号/身份证做正则脱敏；不做人物画像 |
| 著作权 | 对外只展示标题 + 摘要 + 跳转；全文仅内部检索 |
| 跨境数据 | 境外站点只存公开页面文本；涉敏 TLD 可关闭 |
| 删除请求 | `POST /v1/purge` 域名级 + 归档 tombstone，7 天内物理删除 |
| 反爬升级 | 不破解验证码、不伪造 UA；被封即退避 |
| 索引垃圾化 | 质量门：正文 < 200 字、模板重复、纯导航页、spam 黑名单不入索引 |
| **自研底座风险** | SEFS/RPDSQL 接口或性能不符预期时，`MetaDb`/`ObjectStore` trait 可切回 PG + 本地盘，上层不动 |
| 单人维护 | 全部单进程 + systemd，不引入需要专职运维的中间件 |

---

## 19. 路线图

| 阶段 | 周期 | 交付 | 验收 |
| --- | --- | --- | --- |
| **P0 底座打通** 🚧 | 2 周 | `wkbot` 骨架 + SEFS 写 WARC + RPDSQL manifest 提交；单机抓 10 万页 | 连续 7 天无丢页，随机回放 100 页一致，kill -9 可恢复；16.5 六项基准全过 |
| **P1 企业官网池** | 4 周 | 两级租约 + robots + 分档；3,000 家目标企业官网 | 日更成功率 ≥ 95%，单日 50 万页 |
| **P2 索引上线** | 4 周 | Tantivy 16 片 + `wksearch` + gateway `local_index` | 500 条真实 query，precision@5 ≥ 0.6，回落率 ≤ 30% |
| **P3 GEO 产品化** | 5 周 | 评分 v1 + 仪表盘 + 周报进知识库；监测集 1 万域名 | 评分可复算，趋势无假拐点 |
| **P4 规模化** | 6 周 | 50 万域名 / 1 亿 URL；多主机分片；SoMV 探测 | 90 天一轮全量，索引覆盖 3,000 万页 |

P0 与 P2 不并行：索引必须建在稳定的归档格式上。

**P0 当前进度（2026-12-11）**：代码骨架已落地并编译通过（`cargo test --workspace` 22 项全绿）。

- [x] `wkbot` workspace + `wkb-core`（URL 规范化/抽取/robots/simhash/时间/权威分）
- [x] `wkb-store`（WARC 1.1 + 每记录独立 zstd frame + sidecar idx + 截断 repair + manifest 状态机 + `mysql` 提交）
- [x] `wkb-crawl`（ureq 抓取、content-type 闸门）
- [x] `wkbot --url` / `--seeds`，多线程 + 每主机 robots 缓存 + 段满自动 seal→commit
- [x] `wkbench`（顺序写 / fsync p99 / 5 万文件 readdir / 段截断恢复）
- [x] `deploy/bootstrap.sh`（install / ddl / check / bench）与 `wkbot --check` 预检（SEFS 写探针 + RPDSQL `SELECT 1`）
- [x] RPDSQL 5.0.2 实测：11 张表 DDL、单页与 3 URL 批量 manifest 提交跑通；兼容性见 11.5
- [x] `sql/0001_init.sql`、`deploy/wkbot@.service`、README
- [ ] 在真实 SEFS 挂载点跑 `wkbench`，把六项数字填进 16.5
- [ ] 10 万页连续 7 天 + 两次 `kill -9` 恢复演练
- [ ] P1：`crawl_host`/`crawl_task` 两级租约、sitemap 发现、分档调度

---

## 20. 待你拍板

已确认，不再重复问：**SEFS = POSIX 挂载，挂载点 `/mnt/sefs`**；**RPDSQL = MySQL 协议 + 支持事务，库 `wkbot`，端点 `192.168.31.207:13316`**。方案已按此收敛到 1.3、8、10.4、11.4、11.5，代码默认值与 systemd 单元也按此写死。

剩下三件：

1. **首阶段目标**：先做 3,000 家能卖钱的企业官网（2 个月见产品），还是先铺 50 万域名广度（慢但护城河）？建议前者。
2. **存储盘位**：206/208 本地挂 4 块 HDD，还是 SEFS 集群已有可用容量？这决定 P0 要不要先做容量规划。
3. **GEO 是否对外售卖**：对外则评分口径、数据版权、SLA 要在 P3 前定；只对内可大幅简化。
