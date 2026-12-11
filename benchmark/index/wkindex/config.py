"""全局配置：探针清单、爬虫名单、权重与路径。"""
from __future__ import annotations

import os
import pathlib

BASE = pathlib.Path(__file__).resolve().parent.parent          # benchmark/index
BENCH_DIR = BASE.parent                                        # benchmark
VAR = BASE / "var"
PUBLISH = BASE / "publish"
VAR.mkdir(parents=True, exist_ok=True)
PUBLISH.mkdir(parents=True, exist_ok=True)

DB_PATH = pathlib.Path(os.environ.get("WKINDEX_DB", str(VAR / "wkindex.db")))
BENCH_CSV = BENCH_DIR / "data" / "geo_aeo_a2a_3000.csv"
CN_CSV = BENCH_DIR / "cn_brands.csv"

UA = "WellKnownBot/1.0 (+https://dotwellknown.io/bot)"
ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"

# 每日探针：(路径, 代号, 单次读取上限, 是否每日)。
# 首页按 site 取模分片到一周七天，首轮全量。
ARTIFACTS = [
    ("/robots.txt", "robots", 64 * 1024, True),
    ("/llms.txt", "llms", 256 * 1024, True),
    ("/sitemap.xml", "sitemap", 256 * 1024, True),
    ("/.well-known/agent-card.json", "agentcard", 128 * 1024, True),
    ("/.well-known/agent.json", "agentjson", 128 * 1024, True),
    ("/.well-known/mcp.json", "mcp", 128 * 1024, True),
    ("/.well-known/ai-plugin.json", "aiplugin", 64 * 1024, False),
    ("/openapi.json", "openapi", 256 * 1024, False),
]
HOME_PAGE = ("/", "home", 1024 * 1024)

# 检索/答案类爬虫：被挡住就等于在 AI 答案里消失
ANSWER_BOTS = [
    "oai-searchbot", "chatgpt-user", "claude-searchbot", "claude-user",
    "perplexitybot", "googlebot", "bingbot", "baiduspider", "applebot",
    "youbot",
]
# 训练类爬虫：与「是否被引用」无直接关系，但反映站点的开放策略
TRAIN_BOTS = [
    "gptbot", "claudebot", "google-extended", "ccbot", "bytespider",
    "meta-externalagent", "amazonbot",
]

# 三层权重（每层内部合计 1.0）
W_L1 = {
    "V1_robots": 0.18,
    "V2_llms": 0.20,
    "V3_sitemap": 0.12,
    "V4_reach": 0.15,
    "V5_static": 0.15,
    "V6_schema": 0.12,
    "V7_fresh": 0.08,
}
W_L2 = {
    "C1_entity": 0.16,
    "C2_quotable": 0.18,
    "C3_structure": 0.12,
    "C4_source": 0.14,
    "C5_chunk": 0.14,
    "C6_alt": 0.10,
    "C7_consistency": 0.16,
}
W_L3 = {
    "T1_agentcard": 0.22,
    "T2_offer": 0.20,
    "T3_price_text": 0.14,
    "T4_api": 0.16,
    "T5_contact": 0.12,
    "T6_open": 0.10,
    "T7_pay": 0.06,
}

RULE_LABEL = {
    "V1_robots": "robots 放行检索爬虫",
    "V2_llms": "llms.txt 有效",
    "V3_sitemap": "sitemap 可解析",
    "V4_reach": "首页可达且 TTFB<2.5s",
    "V5_static": "无 JS 可读正文≥500字",
    "V6_schema": "首页含 JSON-LD",
    "V7_fresh": "180 天内有更新痕迹",
    "C1_entity": "Organization 实体标记完整",
    "C2_quotable": "可引用单元密度≥3/千字",
    "C3_structure": "FAQ/HowTo/表格结构",
    "C4_source": "发布/作者可溯",
    "C5_chunk": "语义分块（h2≥3 且短段落）",
    "C6_alt": "图片 alt 覆盖≥80%",
    "C7_consistency": "品牌名跨字段一致",
    "T1_agentcard": "A2A agent card 带技能",
    "T2_offer": "Product/Offer 含价格",
    "T3_price_text": "价格/库存文本可机读",
    "T4_api": "OpenAPI/MCP/A2A 端点声明",
    "T5_contact": "结构化询价入口",
    "T6_open": "免登录可达",
    "T7_pay": "支付协议声明（观察项）",
}

INDEXES = {
    "AVI": ("AI 可见性指数", "L1", "ADO"),
    "ACI": ("AI 可引用指数", "L2", "APO"),
    "ATI": ("AI 可交易指数", "L3", "ATO"),
}

RULE_VERSION = "0.1.0"
