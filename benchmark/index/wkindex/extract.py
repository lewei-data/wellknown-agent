"""把原始响应解析成可复算的特征（features）。解析器不依赖第三方库。"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import urlparse

CJK = re.compile(r"[\u4e00-\u9fff]")
NUM = re.compile(r"\d[\d,.]*")
SPACE = re.compile(r"\s+")

BLOCK_TAGS = {"p", "li", "td", "th", "h1", "h2", "h3", "h4", "blockquote", "dd", "dt"}
SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
        "param", "source", "track", "wbr"}
ORG_TYPES = {"organization", "localbusiness", "corporation", "brand", "ngo", "store",
             "restaurant", "professionalservice", "medicalorganization"}
ARTICLE_TYPES = {"article", "blogposting", "newsarticle", "techarticle", "report",
                 "scholarlyarticle", "webpage"}
PRODUCT_TYPES = {"product", "offer", "service", "aggregateoffer"}


def _types(node) -> list[str]:
    out: list[str] = []

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "@type":
                    if isinstance(v, str):
                        out.append(v)
                    elif isinstance(v, list):
                        out.extend([str(i) for i in v])
                else:
                    walk(v)
        elif isinstance(x, list):
            for i in x:
                walk(i)

    walk(node)
    return out


class Doc(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title: list[str] = []
        self.in_title = False
        self.metas: list[dict] = []
        self.jsonld_raw: list[str] = []
        self._jsonld_buf: list[str] | None = None
        self.text_parts: list[str] = []
        self.h = {1: 0, 2: 0, 3: 0, 4: 0}
        self.imgs = 0
        self.img_alt = 0
        self.links: list[str] = []
        self.forms = 0
        self.form_actions: list[str] = []
        self.inputs: list[str] = []
        self.tables = 0
        self.lis = 0
        self.blocks: list[str] = []
        self._buf: list[str] | None = None
        self._depth = 0
        self.lang = None
        self._skip = 0
        self._link_buf: list[str] | None = None
        self.canonical = ""
        self.mailto = 0

    # ---- 入口 ----
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.lang = (a.get("lang") or "").strip().lower() or None
        if tag in SKIP_TAGS:
            if tag == "script" and "ld+json" in (a.get("type") or "").lower():
                self._jsonld_buf = []
                return
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "title":
            self.in_title = True
        elif tag == "meta":
            self.metas.append({k.lower(): (v or "") for k, v in a.items()})
        elif tag in ("h1", "h2", "h3", "h4"):
            self.h[int(tag[1])] += 1
        elif tag == "img":
            self.imgs += 1
            if (a.get("alt") or "").strip():
                self.img_alt += 1
        elif tag == "a":
            href = (a.get("href") or "").strip()
            if href:
                self.links.append(href)
                if href.lower().startswith("mailto:"):
                    self.mailto += 1
            self._link_buf = []
        elif tag == "link":
            if "canonical" in (a.get("rel") or "").lower() and not self.canonical:
                self.canonical = (a.get("href") or "").strip()[:300]
        elif tag == "form":
            self.forms += 1
            self.form_actions.append((a.get("action") or "").strip())
        elif tag == "input":
            self.inputs.append(((a.get("type") or "").lower(), (a.get("name") or "").lower()))
        elif tag == "table":
            self.tables += 1
        elif tag == "li":
            self.lis += 1
        if tag in BLOCK_TAGS:
            if self._depth == 0:
                self._buf = []
            self._depth += 1
        if tag == "br":
            self.text_parts.append(" ")

    def handle_endtag(self, tag):
        if tag == "script" and self._jsonld_buf is not None:
            self.jsonld_raw.append("".join(self._jsonld_buf))
            self._jsonld_buf = None
            return
        if tag in SKIP_TAGS:
            if self._skip:
                self._skip -= 1
            return
        if self._skip:
            return
        if tag == "title":
            self.in_title = False
        elif tag == "a":
            self._link_buf = None
        if tag in BLOCK_TAGS and self._depth:
            self._depth -= 1
            if self._depth == 0 and self._buf is not None:
                txt = SPACE.sub(" ", "".join(self._buf)).strip()
                if txt:
                    self.blocks.append(txt)
                self._buf = None

    def handle_data(self, data):
        if self._jsonld_buf is not None:
            self._jsonld_buf.append(data)
            return
        if self._skip:
            return
        if self.in_title:
            self.title.append(data)
        self.text_parts.append(data)
        if self._buf is not None:
            self._buf.append(data)

    # ---- 汇总 ----
    def result(self) -> dict:
        text = SPACE.sub(" ", "".join(self.text_parts)).strip()
        tlen = len(text)
        blens = sorted(len(b) for b in self.blocks)
        median_block = blens[len(blens) // 2] if blens else 0
        metas = {}
        for m in self.metas:
            key = (m.get("name") or m.get("property") or m.get("http-equiv") or "").lower()
            if key and key not in metas:
                metas[key] = m.get("content", "")
        return {
            "title": SPACE.sub(" ", "".join(self.title)).strip()[:300],
            "lang": self.lang,
            "description": metas.get("description", "")[:500],
            "robots_meta": metas.get("robots", ""),
            "og_site": metas.get("og:site_name", ""),
            "h": self.h,
            "text_len": tlen,
            "digits": len(NUM.findall(text)),
            "cjk": len(CJK.findall(text)),
            "tables": self.tables,
            "lis": self.lis,
            "blocks": len(self.blocks),
            "median_block": median_block,
            "imgs": self.imgs,
            "img_alt": self.img_alt,
            "links": len(self.links),
            "forms": self.forms,
            "form_actions": self.form_actions[:5],
            "inputs": [f"{t}:{n}" for t, n in self.inputs[:20]],
            "canonical": self.canonical,
            "mailto": self.mailto,
            "price_hits": len(PRICE_RE.findall(text)),
            "jsonld": self._parse_jsonld(),
        }

    def _parse_jsonld(self) -> dict:
        nodes = []
        for raw in self.jsonld_raw:
            raw = raw.strip()
            if not raw:
                continue
            try:
                nodes.append(json.loads(raw))
            except Exception:
                try:
                    nodes.append(json.loads(re.sub(r",\s*([}\]])", r"\1", raw)))
                except Exception:
                    continue
        types: list[str] = []
        org = None
        product = None
        articles = 0
        faq = 0
        howto = 0
        name = ""
        url = ""
        same_as: list[str] = []
        dates: list[str] = []
        authors = 0
        for n in nodes:
            ts = _types(n)
            types.extend(ts)
            low = {t.lower() for t in ts}
            if isinstance(n, dict):
                for key in ("datePublished", "dateModified", "lastReviewed"):
                    if n.get(key):
                        dates.append(str(n[key]))
                if n.get("author"):
                    authors += 1
                if n.get("publisher"):
                    authors += 1
                if not name and isinstance(n.get("name"), str):
                    name = n["name"][:200]
                if not url and isinstance(n.get("url"), str):
                    url = n["url"][:300]
                sa = n.get("sameAs")
                if isinstance(sa, str):
                    same_as.append(sa)
                elif isinstance(sa, list):
                    same_as.extend([str(i) for i in sa if isinstance(i, str)])
            if low & ORG_TYPES and org is None and isinstance(n, dict):
                org = {
                    "name": str(n.get("name") or "")[:200],
                    "url": str(n.get("url") or "")[:300],
                    "logo": bool(n.get("logo")),
                    "sameAs": len(n.get("sameAs") or []) if isinstance(n.get("sameAs"), list)
                    else (1 if n.get("sameAs") else 0),
                    "address": bool(n.get("address")),
                }
            if low & PRODUCT_TYPES and product is None and isinstance(n, dict):
                offers = n.get("offers") or {}
                if isinstance(offers, list):
                    offers = offers[0] if offers else {}
                if not isinstance(offers, dict):
                    offers = {}
                product = {
                    "name": str(n.get("name") or "")[:200],
                    "price": str(offers.get("price") or n.get("price") or "")[:40],
                    "currency": str(offers.get("priceCurrency") or n.get("priceCurrency") or "")[:10],
                    "availability": str(offers.get("availability") or "")[:80],
                    "brand": bool(n.get("brand")),
                    "sku": bool(n.get("sku") or n.get("gtin") or n.get("mpn")),
                }
            if low & ARTICLE_TYPES:
                articles += 1
            if "faqpage" in low or "qapage" in low:
                faq += 1
            if "howto" in low:
                howto += 1
        return {
            "nodes": len(nodes),
            "types": sorted(set(t.lower() for t in types))[:40],
            "org": org,
            "product": product,
            "articles": articles,
            "faq": faq,
            "howto": howto,
            "name": name,
            "url": url,
            "sameAs": len(set(same_as)),
            "dates": sorted(set(dates))[:10],
            "author_signals": authors,
        }


def parse_html(body: bytes) -> dict:
    charset = "utf-8"
    head = body[:2048].decode("latin-1", "ignore").lower()
    m = re.search(r'charset=["\']?([a-z0-9\-_]+)', head)
    if m:
        charset = m.group(1)
    try:
        text = body.decode(charset, "ignore")
    except LookupError:
        text = body.decode("utf-8", "ignore")
    d = Doc()
    try:
        d.feed(text)
        d.close()
    except Exception:
        pass
    return d.result()


def _signature(body: bytes, ctype: str) -> str:
    c = (ctype or "").lower()
    head = body[:2048].decode("utf-8", "ignore").lstrip("\ufeff \r\n\t")
    if "json" in c or head.startswith("{"):
        return "json"
    if "html" in c or head.lower().startswith(("<!doctype html", "<html", "<!doctype")):
        return "html"
    return "text"


# ---------------- robots ----------------
def parse_robots(body: bytes) -> dict:
    text = body.decode("utf-8", "ignore")
    groups: list[dict] = []
    cur: dict | None = None
    last_was_agent = False
    signals: dict[str, str] = {}
    sitemaps: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip().lower(), v.strip()
        if k == "user-agent":
            if cur is None or not last_was_agent:
                cur = {"agents": [], "rules": []}
                groups.append(cur)
            cur["agents"].append(v.lower())
            last_was_agent = True
            continue
        last_was_agent = False
        if k in ("allow", "disallow"):
            if cur is not None and v:
                cur["rules"].append((k, v))
        elif k == "sitemap":
            sitemaps.append(v)
        elif k == "content-signal":
            for part in v.split(","):
                if "=" in part:
                    sk, sv = part.split("=", 1)
                    signals[sk.strip().lower()] = sv.strip().lower()
    if not groups and not sitemaps:
        return {"exists": bool(text.strip()), "empty": True, "groups": [],
                "answer": {}, "train": {}, "signals": signals, "sitemaps": sitemaps}

    def allowed(bot: str, path: str = "/") -> bool | None:
        rules: list[tuple[str, str]] = []
        matched = False
        for g in groups:
            for a in g["agents"]:
                a2 = a.strip()
                if a2 == "*" or a2 == bot or (len(a2) >= 4 and (a2 in bot or bot in a2)):
                    rules.extend(g["rules"])
                    matched = True
                    break
        if not matched:
            return None

        def hit(pattern: str) -> int:
            if not pattern:
                return -1
            p = pattern.replace("*", "")
            if p.endswith("$"):
                p = p[:-1]
            if not p.startswith("/"):
                p = "/" + p
            return len(p) if path.startswith(p) else -1

        best = -1
        verdict = True
        for kind, pattern in rules:
            score = hit(pattern)
            if score < 0 or score < best:
                continue
            if score == best and verdict and kind == "disallow":
                continue          # 同长度 allow 优先
            best = score
            verdict = kind == "allow"
        return verdict if best >= 0 else True

    from . import config as cfg
    answer = {b: allowed(b) for b in cfg.ANSWER_BOTS}
    train = {b: allowed(b) for b in cfg.TRAIN_BOTS}
    # 未在 robots 中出现的 bot 视为未限制（None -> 放行）
    a_ratio = sum(1 for v in answer.values() if v is not False) / len(answer)
    t_ratio = sum(1 for v in train.values() if v is not False) / len(train)
    return {
        "exists": True,
        "empty": False,
        "groups": len(groups),
        "answer": answer,
        "train": train,
        "answer_ratio": a_ratio,
        "train_ratio": t_ratio,
        "answer_blocked": [b for b, v in answer.items() if v is False],
        "train_blocked": [b for b, v in train.items() if v is False],
        "self_allowed": allowed("wellknownbot") is not False,
        "signals": signals,
        "sitemaps": sitemaps,
    }


# ---------------- llms.txt ----------------
def parse_llms(body: bytes, status: int, ctype: str) -> dict:
    text = body.decode("utf-8", "ignore")
    sig = _signature(body, ctype)
    links = re.findall(r"\[[^\]]+\]\((https?://[^)\s]+)\)", text)
    headings = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("#")]
    h1 = next((h for h in headings if h.startswith("# ")), "")
    valid = status == 200 and sig != "html" and len(text) >= 100 and len(links) >= 1
    return {
        "status": status,
        "sig": sig,
        "bytes": len(body),
        "chars": len(text),
        "links": len(links),
        "headings": len(headings),
        "h1": h1[:200],
        "valid": bool(valid),
        "weak": bool(status == 200 and sig != "html" and not valid),
        "has_full": "llms-full" in text[:4000],
        "pay_hint": any(w in text[:20000].lower() for w in ("x402", "agent-pay", "ap2 ")),
    }


# ---------------- agent card ----------------
def parse_agent_card(body: bytes, status: int) -> dict:
    if status != 200:
        return {"status": status, "valid": False, "skills": 0}
    try:
        doc = json.loads(body.decode("utf-8", "ignore"))
    except Exception:
        return {"status": status, "valid": False, "skills": 0, "json_error": True}
    if not isinstance(doc, dict):
        return {"status": status, "valid": False, "skills": 0}
    has_name = bool(doc.get("name"))
    skills = doc.get("skills") or []
    skills_n = len(skills) if isinstance(skills, list) else 1 if skills else 0
    caps = doc.get("capabilities") or {}
    return {
        "status": status,
        "valid": bool(has_name and (doc.get("url") or doc.get("description") or skills_n)),
        "name": str(doc.get("name") or "")[:200],
        "url": str(doc.get("url") or "")[:300],
        "description": str(doc.get("description") or "")[:300],
        "skills": skills_n,
        "skill_names": [str(s.get("name") or s.get("id") or "")[:60]
                        for s in (skills[:5] if isinstance(skills, list) else []) if isinstance(s, dict)],
        "protocol": str(doc.get("protocolVersion") or "")[:20],
        "transport": str(doc.get("preferredTransport") or "")[:40],
        "capabilities": [k for k, v in (caps.items() if isinstance(caps, dict) else []) if v],
        "security": list((doc.get("securitySchemes") or {}).keys())[:5]
        if isinstance(doc.get("securitySchemes"), dict) else [],
        "signed": bool(doc.get("signatures")),
        "pay_hint": any(w in json.dumps(doc, ensure_ascii=False).lower()
                        for w in ("x402", "agent-pay", "ap2 ")),
    }


def parse_json_api(body: bytes, status: int, kind: str) -> dict:
    if status != 200:
        return {"status": status, "valid": False, "kind": kind}
    try:
        doc = json.loads(body.decode("utf-8", "ignore"))
    except Exception:
        return {"status": status, "valid": False, "kind": kind}
    if not isinstance(doc, dict):
        return {"status": status, "valid": False, "kind": kind}
    if kind == "mcp":
        servers = doc.get("servers") or doc.get("mcpServers") or []
        valid = bool(servers or doc.get("name") or doc.get("tools"))
        return {"status": status, "valid": valid, "kind": kind,
                "servers": len(servers) if isinstance(servers, list) else 0,
                "tools": len(doc.get("tools") or []) if isinstance(doc.get("tools"), list) else 0}
    if kind == "openapi":
        valid = bool(doc.get("openapi") or doc.get("swagger"))
        paths = doc.get("paths") or {}
        return {"status": status, "valid": valid, "kind": kind,
                "paths": len(paths) if isinstance(paths, dict) else 0}
    if kind == "aiplugin":
        return {"status": status, "valid": bool(doc.get("api") and doc.get("name_for_human")),
                "kind": kind}
    return {"status": status, "valid": False, "kind": kind}


# ---------------- sitemap ----------------
def parse_sitemap(body: bytes, status: int) -> dict:
    if status != 200:
        return {"status": status, "valid": False, "urls": 0}
    try:
        root = ET.fromstring(body)
    except Exception:
        return {"status": status, "valid": False, "urls": 0, "xml_error": True}
    tag = root.tag.split("}")[-1].lower()
    urls = 0
    subs = 0
    lastmods: list[str] = []
    for el in root.iter():
        t = el.tag.split("}")[-1].lower()
        if t == "url":
            urls += 1
        elif t == "sitemap":
            subs += 1
        elif t == "lastmod" and el.text:
            lastmods.append(el.text.strip())
    return {
        "status": status,
        "valid": tag in ("urlset", "sitemapindex") and (urls + subs) > 0,
        "kind": tag,
        "urls": urls,
        "submaps": subs,
        "lastmod": max(lastmods) if lastmods else "",
    }


# ---------------- 价格文本 ----------------
PRICE_RE = re.compile(r"(?:[¥￥$€£]\s?\d[\d,]*(?:\.\d+)?)|(?:\d[\d,]*(?:\.\d+)?\s?(?:元|美元|欧元|日元|港元))")
LOGIN_RE = re.compile(r"(登录|登陆|sign\s?in|log\s?in|account/login)", re.I)


def login_redirect(final_url: str, start_url: str) -> bool:
    if not final_url or final_url == start_url:
        return False
    p = urlparse(final_url)
    return bool(LOGIN_RE.search(p.path or "") or LOGIN_RE.search(p.query or ""))
