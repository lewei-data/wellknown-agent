#!/usr/bin/env python3
"""
国内品牌厂商站专项探测：抓首页标题校验域名真实性，并检查 GEO/AEO/A2A 发现文件。

用法：python cn_brands_probe.py [--input cn_brands.csv] [--workers 32]

输出：
  data/cn_brands_probe.csv   每个品牌一行：标题、title 是否匹配、llms.txt / agent-card 命中
"""
import argparse
import csv
import pathlib
import re
import socket
import ssl
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

BASE = pathlib.Path(__file__).resolve().parent
DATA = BASE / "data"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE


def get(url, timeout=12, limit=65536):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    })
    with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
        return r.status, (r.headers.get("Content-Type") or "").lower(), r.read(limit)


def probe(rec):
    host = rec["host"]
    out = dict(rec)
    out.update(dns_ok="0", home_status="", title="", title_match="",
               llms_status="", llms_ok="0", llms_kind="", card_status="", card_ok="0",
               checked=time.strftime("%Y-%m-%dT%H:%M:%S"))

    # 0) 本地 DNS 是否可解析（区分「域名错」和「本机网络到不了」）
    try:
        socket.getaddrinfo(host, 443)
        out["dns_ok"] = "1"
    except Exception:
        pass

    # 1) 首页拿 title
    try:
        st, ct, body = get(f"https://{host}/")
        out["home_status"] = st
        html = body.decode("utf-8", "ignore")
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        title = re.sub(r"\s+", " ", m.group(1)).strip() if m else ""
        out["title"] = title[:120]
        hay = (title + " " + html[:8000]).lower()
        names = [rec["brand_en"].lower().replace(" ", ""), rec["brand_en"].lower()]
        hit = any(n and n in hay.replace(" ", "") for n in names) or rec["brand"] in hay
        out["title_match"] = "1" if hit else "0"
    except urllib.error.HTTPError as e:
        out["home_status"] = e.code
    except Exception as e:
        out["home_status"] = type(e).__name__

    # 2) llms.txt
    try:
        st, ct, body = get(f"https://{host}/llms.txt", timeout=10)
        out["llms_status"] = st
        text = body.decode("utf-8", "ignore").lstrip("\ufeff \r\n\t")
        if 200 <= st < 300 and text.startswith("#"):
            out["llms_ok"], out["llms_kind"] = "1", "markdown"
        elif 200 <= st < 300 and "html" in ct:
            out["llms_kind"] = "html-app-shell"
        elif 200 <= st < 300:
            out["llms_kind"] = "text"
    except urllib.error.HTTPError as e:
        out["llms_status"] = e.code
    except Exception as e:
        out["llms_status"] = type(e).__name__

    # 3) agent-card.json
    try:
        st, ct, body = get(f"https://{host}/.well-known/agent-card.json", timeout=10)
        out["card_status"] = st
        text = body.decode("utf-8", "ignore").lstrip("\ufeff \r\n\t")
        out["card_ok"] = "1" if 200 <= st < 300 and text.startswith("{") and '"name"' in text[:4096] else "0"
    except urllib.error.HTTPError as e:
        out["card_status"] = e.code
    except Exception as e:
        out["card_status"] = type(e).__name__
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(BASE / "cn_brands.csv"))
    ap.add_argument("--workers", type=int, default=32)
    a = ap.parse_args()

    rows = list(csv.DictReader(open(a.input, encoding="utf-8-sig")))
    print(f"brands: {len(rows)}")

    t0 = time.time()
    res = []
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(probe, r) for r in rows]
        for f in as_completed(futs):
            res.append(f.result())
    order = {r["host"]: i for i, r in enumerate(rows)}
    res.sort(key=lambda r: order[r["host"]])
    print(f"done in {time.time()-t0:.0f}s")

    cols = ["brand", "brand_en", "industry", "host", "dns_ok", "home_status", "title",
            "title_match", "llms_status", "llms_ok", "llms_kind", "card_status", "card_ok", "checked"]
    out = DATA / "cn_brands_probe.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writerow({c: c for c in cols})
        for r in res:
            w.writerow(r)
    print(f"-> {out}")

    ok_t = [r for r in res if r["title_match"] == "1"]
    dns_ok = [r for r in res if r["dns_ok"] == "1"]
    print(f"dns resolvable: {len(dns_ok)}/{len(res)}")
    print(f"title matched: {len(ok_t)}/{len(res)}")
    print("dns fail:", [(r["brand"], r["host"]) for r in res if r["dns_ok"] != "1"])
    print("unmatched:", [(r["brand"], r["host"], r["title"][:30], r["home_status"])
                         for r in res if r["title_match"] != "1"][:20])
    print("llms.txt hit:", [(r["brand"], r["host"]) for r in res if r["llms_ok"] == "1"])
    print("agent-card hit:", [(r["brand"], r["host"]) for r in res if r["card_ok"] == "1"])
    print("llms status:", Counter(r["llms_status"] for r in res).most_common(6))
    print("card status:", Counter(r["card_status"] for r in res).most_common(6))


if __name__ == "__main__":
    main()
