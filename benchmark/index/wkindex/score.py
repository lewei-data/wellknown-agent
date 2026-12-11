"""规则打分。输入是特征字典，输出 0-100 的三层得分与逐条证据。

设计约束：纯确定性规则，不调用模型；同一特征在任何时间重跑，结果必须一致。
规则版本写在 score.rule_version，改口径必须升版本，历史可按版本重算。
"""
from __future__ import annotations

from .config import RULE_VERSION, W_L1, W_L2, W_L3


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def _weighted(detail: dict, weights: dict) -> float:
    return round(100.0 * sum(_clip(detail[k]) * w for k, w in weights.items()), 2)


def score_l1(f: dict) -> tuple[float, dict, dict]:
    robots = f.get("robots") or {}
    llms = f.get("llms") or {}
    sm = f.get("sitemap") or {}
    home = f.get("home") or {}

    d: dict[str, float] = {}
    ans = robots.get("answer") or {}
    if robots.get("err"):
        d["V1_robots"] = 0.0          # 测不到 robots，不能默认给放行分
    elif ans:
        # 逐 bot 记录里没出现的视为未限制；不用存下来的比例，避免口径变更后历史不可复算
        d["V1_robots"] = sum(1 for v in ans.values() if v is not False) / len(ans)
    elif robots.get("exists"):
        d["V1_robots"] = float(robots.get("answer_ratio", 1.0))
    else:
        d["V1_robots"] = 1.0          # 无 robots.txt = 不设限
    d["V2_llms"] = 1.0 if llms.get("valid") else (0.45 if llms.get("weak") else 0.0)
    d["V3_sitemap"] = 1.0 if sm.get("valid") else (0.4 if sm.get("status") == 200 else 0.0)

    status = home.get("status") or 0
    ttfb = home.get("ttfb_ms") or 99999
    if status == 200 and not home.get("blocked"):
        base = 1.0 if ttfb < 2500 else (0.6 if ttfb < 5000 else 0.3)
        if home.get("noindex"):
            base *= 0.2
        d["V4_reach"] = base
    elif 300 <= status < 400:
        d["V4_reach"] = 0.2
    else:
        d["V4_reach"] = 0.0

    tlen = home.get("text_len") or 0
    d["V5_static"] = 1.0 if tlen >= 500 else (0.6 if tlen >= 200 else (0.3 if tlen >= 50 else 0.0))
    d["V6_schema"] = 1.0 if (home.get("jsonld") or {}).get("nodes") else 0.0
    d["V7_fresh"] = 1.0 if home.get("fresh_days", 9999) <= 180 else (
        0.5 if home.get("fresh_days", 9999) <= 365 else 0.0)

    ev = {
        "robots_answer_ratio": robots.get("answer_ratio"),
        "robots_blocked": (robots.get("answer_blocked") or [])[:6],
        "llms_valid": llms.get("valid"), "llms_links": llms.get("links"),
        "sitemap_urls": sm.get("urls"),
        "home_status": status, "ttfb_ms": ttfb, "noindex": bool(home.get("noindex")),
        "text_len": tlen, "jsonld_nodes": (home.get("jsonld") or {}).get("nodes", 0),
        "fresh_days": home.get("fresh_days"),
    }
    return _weighted(d, W_L1), d, ev


def score_l2(f: dict) -> tuple[float, dict, dict]:
    home = f.get("home") or {}
    j = home.get("jsonld") or {}
    org = j.get("org") or {}

    d: dict[str, float] = {}
    c1 = 0.0
    if org:
        c1 = (0.4 if org.get("name") else 0.0) + (0.3 if org.get("url") else 0.0) + (
            0.3 if (org.get("logo") or (org.get("sameAs") or 0) >= 1) else 0.0)
    d["C1_entity"] = c1

    tlen = max(home.get("text_len") or 0, 1)
    k = tlen / 1000.0
    digits_per_k = (home.get("digits") or 0) / k
    li_per_k = (home.get("lis") or 0) / k
    d["C2_quotable"] = 0.5 * _clip(digits_per_k / 3.0) + 0.5 * _clip(li_per_k / 3.0)

    d["C3_structure"] = (0.6 if (j.get("faq") or j.get("howto")) else 0.0) + (
        0.4 if (home.get("tables") or 0) >= 1 else 0.0)

    d["C4_source"] = (0.5 if j.get("dates") else 0.0) + (0.5 if (j.get("author_signals") or 0) else 0.0)

    h2 = (home.get("h") or {}).get(2, 0)
    med = home.get("median_block") or 999
    d["C5_chunk"] = (0.5 if h2 >= 3 else 0.0) + (0.5 if med <= 120 else 0.0)

    imgs = home.get("imgs") or 0
    d["C6_alt"] = 0.5 if imgs == 0 else _clip((home.get("img_alt") or 0) / imgs)

    brand = (f.get("brand") or "").lower()
    if not brand:
        d["C7_consistency"] = 0.0
    else:
        hits = 0
        if brand in (home.get("title") or "").lower():
            hits += 1
        desc = (home.get("description") or "").lower()
        site_name = (j.get("name") or "").lower()
        if brand in desc or brand in site_name or brand in (home.get("og_site") or "").lower():
            hits += 1
        if brand in (j.get("url") or "").lower() or brand in (home.get("canonical") or "").lower():
            hits += 1
        d["C7_consistency"] = hits / 3.0

    ev = {
        "org": org or None,
        "digits_per_k": round(digits_per_k, 2), "li_per_k": round(li_per_k, 2),
        "faq": j.get("faq", 0), "howto": j.get("howto", 0), "tables": home.get("tables", 0),
        "dates": (j.get("dates") or [])[:3], "author_signals": j.get("author_signals", 0),
        "h2": h2, "median_block": med, "imgs": imgs, "img_alt": home.get("img_alt", 0),
        "brand_hits": round(d["C7_consistency"] * 3), "brand": brand,
    }
    return _weighted(d, W_L2), d, ev


def score_l3(f: dict) -> tuple[float, dict, dict]:
    home = f.get("home") or {}
    j = home.get("jsonld") or {}
    card = f.get("agentcard") or {}
    card2 = f.get("agentjson") or {}
    mcp = f.get("mcp") or {}
    oapi = f.get("openapi") or {}
    llms = f.get("llms") or {}

    d: dict[str, float] = {}
    best_card = card if card.get("valid") else (card2 if card2.get("valid") else {})
    if best_card:
        d["T1_agentcard"] = 1.0 if (best_card.get("skills") or 0) >= 1 else 0.5
    else:
        d["T1_agentcard"] = 0.0

    prod = j.get("product") or {}
    if prod and prod.get("price") and prod.get("currency"):
        d["T2_offer"] = 1.0
    elif prod:
        d["T2_offer"] = 0.4
    else:
        d["T2_offer"] = 0.0

    ph = home.get("price_hits") or 0
    d["T3_price_text"] = 1.0 if ph >= 2 else (0.5 if ph == 1 else 0.0)
    d["T4_api"] = 1.0 if (oapi.get("valid") or mcp.get("valid")) else (
        0.5 if best_card else 0.0)

    forms = home.get("forms") or 0
    has_contact = bool(home.get("mailto") or any(
        ("email" in i or "tel" in i) for i in (home.get("inputs") or [])))
    d["T5_contact"] = 1.0 if (forms and has_contact) else (0.6 if forms else 0.0)

    status = home.get("status") or 0
    d["T6_open"] = 1.0 if (status == 200 and not home.get("login_redirect") and not home.get("blocked")) else 0.0

    pay = bool(best_card.get("pay_hint") or llms.get("pay_hint"))
    d["T7_pay"] = 1.0 if pay else 0.0

    ev = {
        "agent_card": {k: best_card.get(k) for k in ("name", "skills", "protocol", "transport")} if best_card else None,
        "product": prod or None,
        "price_hits": ph, "openapi": oapi.get("valid"), "mcp": mcp.get("valid"),
        "forms": forms, "contact_input": has_contact,
        "home_status": status, "login_redirect": home.get("login_redirect"),
        "pay_hint": pay,
    }
    return _weighted(d, W_L3), d, ev


def score_site(f: dict) -> dict:
    l1, d1, e1 = score_l1(f)
    l2, d2, e2 = score_l2(f)
    l3, d3, e3 = score_l3(f)
    return {
        "l1": l1, "l2": l2, "l3": l3,
        "l1_detail": {k: round(v, 3) for k, v in d1.items()},
        "l2_detail": {k: round(v, 3) for k, v in d2.items()},
        "l3_detail": {k: round(v, 3) for k, v in d3.items()},
        "l1_ev": e1, "l2_ev": e2, "l3_ev": e3,
        "rule_version": RULE_VERSION,
    }
