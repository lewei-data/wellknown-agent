# 结构化数据与 llms.txt 实践

## 结论前置

- 结构化数据（JSON-LD）解决的是「机器能否准确理解这个实体和这段内容」，它服务于传统搜索的富媒体结果，同时是生成式引擎抽取事实的辅助信号，但不是被引用的保证。
- robots.txt 才是控制「谁能抓」的开关；llms.txt 不是抓取协议，替代不了 robots.txt，也不被主流爬虫普遍承诺遵守。
- sitemap 决定「发现效率」，canonical 决定「权重归谁」，JSON-LD 决定「理解是否准确」——三件不同的事，不要混为一谈。
- 最低成本的正确顺序：先保证页面内容与结构化数据一致，再决定放行哪些 AI 爬虫，最后才考虑 llms.txt。

## 一、JSON-LD 常用类型与最小字段

JSON-LD 以 `<script type="application/ld+json">` 嵌入页面，是 schema.org 词汇表推荐的序列化方式。以下为「最小可用字段」，生产环境请按 schema.org 规范补全。

### Organization（组织）

说明站点背后的公司/机构实体，通常全站出现一次即可。

```json
{
  "@context": "https://schema.org",
  "@type": "Organization",
  "name": "示例科技有限公司",
  "url": "https://www.example.com/",
  "logo": "https://www.example.com/logo.png",
  "sameAs": ["https://www.linkedin.com/company/example"]
}
```

要点：`name` 必须与页面可见的公司名完全一致；`sameAs` 把多个平台账号指向同一实体，是「实体消歧」的关键。

### WebSite（站点）

`name`、`url`、`inLanguage` 三个字段即可覆盖主要用途。`potentialAction`（SearchAction）只在站内搜索真实可用时才加，否则属于虚假声明。

### Article（文章）

```json
{
  "@context": "https://schema.org",
  "@type": "Article",
  "headline": "与 H1 一致的标题",
  "datePublished": "2025-03-01",
  "dateModified": "2025-06-10",
  "author": {"@type": "Person", "name": "作者名"},
  "publisher": {"@type": "Organization", "name": "示例科技有限公司"},
  "image": ["https://www.example.com/cover.jpg"]
}
```

`dateModified` 是时效性判断的重要信号，内容有实质更新才改，不要为了「看起来新」刷日期。

### FAQPage（问答）

`mainEntity` 数组内每项为 `Question`，含 `name`（问题原文）与 `acceptedAnswer`（内嵌 `Answer`，含 `text`）。注意：主流搜索引擎已收缩 FAQ 富媒体结果的展示范围，FAQPage 更多作为语义标注发挥作用；答案文本必须是页面上真实可见的内容。

### HowTo（步骤）

用 `name` 描述操作目标，`step` 数组内每项为 `HowToStep`，含 `name` 与 `text`。步骤必须与页面上的步骤列表一一对应，数量一致，不能标注页面没写的步骤。

### Product（产品）

最小字段：`name`、`sku`、`brand`（内嵌 `Brand`）、`offers`。`offers` 至少含 `price`、`priceCurrency`、`availability`（如 `https://schema.org/InStock`）。价格与库存必须与页面实时一致，这是最容易被判定「不一致」的字段。

### BreadcrumbList（面包屑）

`itemListElement` 数组内每项为 `ListItem`，含 `position`（从 1 开始，必须连续）、`name`、`item`（该层 URL）。层级要与页面可见的面包屑完全一致，不要多一层或少一层。

## 二、robots.txt 与主流 AI 爬虫

robots.txt 是「君子协定」：是否遵守取决于爬虫方，不遵守不违法，但主流厂商通常会声明遵守。

| User-Agent | 运营方 | 主要用途 | 常见取舍 |
| --- | --- | --- | --- |
| GPTBot | OpenAI | 训练数据抓取 | 内容公开且希望被学习→放行；不希望被训练→拒绝 |
| OAI-SearchBot | OpenAI | 搜索类产品抓取 | 希望出现在 ChatGPT 结果→放行 |
| ChatGPT-User | OpenAI | 用户主动触发的访问 | 一般放行 |
| ClaudeBot | Anthropic | 训练与产品抓取 | 与 GPTBot 同一决策逻辑 |
| PerplexityBot | Perplexity | 检索与引用 | 希望被引用→放行 |
| Google-Extended | Google | 控制内容是否用于 Gemini/Vertex AI 训练，**不影响 Googlebot 收录** | 与 SEO 解耦，可单独拒绝 |
| CCBot | Common Crawl | 公共语料库 | 拒绝可减少被二次分发 |

写法示例：

```
User-agent: GPTBot
Disallow: /private/
Allow: /

User-agent: *
Disallow: /admin/
Disallow: /api/
```

取舍要点：

1. 「拒绝训练」不等于「拒绝被引用」。训练抓取与检索抓取是不同的 UA，必须分开配置。
2. Google-Extended 与 Applebot-Extended 属于「用途开关」，不影响普通搜索收录与排名。
3. UA 清单会变，需定期核对各厂商官方文档；后台、用户数据、内部接口一律 Disallow，但同时必须有鉴权。

## 三、llms.txt 的定位与格式

llms.txt 是**社区提案**，由 Jeremy Howard（Answer.AI）在 2024 年提出，目的是给大模型一份「站点内容导航」，把最重要的页面与说明以 Markdown 形式集中提供。

必须明确三点：

- 它**不是** W3C 或 IETF 标准，没有规范约束力。
- 它**不是**抓取控制协议，主流爬虫没有普遍承诺读取，替代不了 robots.txt。
- 它目前更像「对愿意配合的引擎的友好提示」，收益完全取决于引擎是否采纳。

最小格式示例（放在站点根目录 `/llms.txt`）：

```markdown
# 示例科技

> 工业传感器选型与故障诊断资料站。

## 核心文档
- [选型指南](https://www.example.com/guide): 按工况选择传感器型号
- [常见故障排查](https://www.example.com/faq): 现场问题定位步骤

## 可选
- [公司介绍](https://www.example.com/about)
```

结构约定为：`# 项目名`、`> 一句话说明`、`## 分节 + 链接列表`。另有 `llms-full.txt` 变体，用于提供整站正文纯文本。

适用边界：

- 适合：内容型站点、文档站、希望被准确概括的品牌站。
- 不适合：把它当作唯一入口、指望它解决收录问题；也不适合把私密内容塞进去。
- 维护成本：改版后要同步更新，长期不更新反而会误导引擎。

## 四、sitemap 与 canonical 的作用

- **sitemap.xml**：告诉引擎「有哪些 URL 值得抓」，解决发现效率。至少包含 `loc` 与 `lastmod`；`lastmod` 必须真实，批量伪造会降低可信度。
- **canonical**：告诉引擎「多个相似 URL 中哪个是正本」，解决重复内容与权重分散。参数页、打印版、分页都应指向主版本（分页需指向自身或按规范处理，切勿全部指向第一页）。
- 三者关系：sitemap 管发现，canonical 管合并，JSON-LD 管理解，互相不可替代。

## 五、常见错误

1. **结构化数据与页面内容不一致**：标注了 FAQ 但页面没有对应问答，标注价格与页面不符。这是最严重的错误，可能触发人工惩罚。
2. **把 llms.txt 当 robots.txt 用**：在 llms.txt 里写 `Disallow`，没有任何爬虫会执行。
3. **重复标注同一实体**：一个页面出现多个 Organization 且信息冲突。
4. **dateModified 无意义刷新**：只改日期不改内容。
5. **canonical 指向错误版本**：分页全部指向第一页，导致后续页不被收录。
6. **robots.txt 误封 CSS/JS**：影响渲染，间接影响内容理解。
7. **只做首页结构化数据**：文章页、产品页才是主要入口。

## 六、上线检查清单

- [ ] 用官方校验工具（Rich Results Test、schema.org Validator）验证 JSON-LD 可解析
- [ ] 逐项核对结构化字段与页面可见内容一致
- [ ] robots.txt 中训练类与检索类 UA 分别决策，并记录决策原因
- [ ] sitemap 已提交，`lastmod` 真实；canonical 全站自洽
- [ ] llms.txt 若上线，明确标注为「社区提案，非标准」，并纳入更新流程

> 说明：AI 爬虫 UA 清单与各厂商政策会调整，实施前请以厂商官方文档为准；本文相关条目建议定期核实最新版本。
