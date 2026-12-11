#!/usr/bin/env python3
"""
构建 GEO / AEO / A2A 网站扫描基准。

数据来源（均为公开目录）：
  1. https://directory.llmstxt.cloud/directory   —— 采用 llms.txt 的网站目录（GEO/AEO 正样本）
  2. https://a2aregistry.org/                     —— A2A Agent Card 注册中心（A2A 正样本）

用法：
  python fetch_benchmark.py fetch   # 抓取两个目录页面到 data/raw/
  python fetch_benchmark.py build   # 清洗去重，输出主基准 3000 条 + 全量池
  python fetch_benchmark.py all     # 两者都做

输出：
  data/geo_aeo_a2a_3000.csv   主基准，3000 条（分层抽样，固定随机种子）
  data/geo_aeo_a2a_full.csv   全量去重池（约 4900 条）
  data/sources.json           每个域名的来源与抓取时间
"""
import argparse
import csv
import json
import pathlib
import random
import re
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

BASE = pathlib.Path(__file__).resolve().parent
DATA = BASE / "data"
RAW = DATA / "raw"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
SEED = 20261211
TARGET = 3000

LLMS_BASE = "https://directory.llmstxt.cloud/directory"
A2A_URL = "https://a2aregistry.org/"

# 目录自身与明显非站点条目
BAD_HOSTS = {
    "llmstxt.org", "llmstxt.cloud", "directory.llmstxt.cloud",
    "a2aregistry.org", "localhost", "example.com",
}
HOST_RE = re.compile(r"^(?=.{4,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
# 托管平台的临时子域：有效但稳定性差，单独标注
PLATFORM_SUFFIXES = (
    ".workers.dev", ".pages.dev", ".vercel.app", ".netlify.app", ".web.app",
    ".tailscale.net", ".ts.net", ".ngrok.app", ".ngrok-free.app", ".onrender.com",
    ".fly.dev", ".herokuapp.com", ".glitch.me", ".repl.co", ".replit.app",
    ".deno.dev", ".github.io", ".gitbook.io", ".readthedocs.io",
)


def http_get(url: str, timeout: int = 45) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch():
    RAW.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    def get_page(n: int):
        out = RAW / f"llmstxt_page{n}.html"
        if out.exists() and out.stat().st_size > 1000:
            return n, out.stat().st_size
        url = LLMS_BASE if n == 1 else f"{LLMS_BASE}?page={n}"
        out.write_bytes(http_get(url))
        return n, out.stat().st_size

    n, size = get_page(1)
    html = (RAW / "llmstxt_page1.html").read_text("utf-8", "ignore")
    pages = [int(x) for x in re.findall(r"directory\?page=(\d+)", html)]
    total = max(pages) if pages else 1
    print(f"llmstxt.cloud: page1 {size/1024:.0f}KB, total pages = {total}")

    sizes = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        for n, s in ex.map(get_page, range(2, total + 1)):
            sizes.append(s)
    print(f"  downloaded {len(sizes)+1} pages, {sum(sizes)/1e6:.1f}MB, {time.time()-t0:.0f}s")

    a2a_out = RAW / "a2aregistry.html"
    if not (a2a_out.exists() and a2a_out.stat().st_size > 1e6):
        a2a_out.write_bytes(http_get(A2A_URL, timeout=90))
    print(f"  a2aregistry.org: {a2a_out.stat().st_size/1e6:.1f}MB")


def norm_host(raw: str) -> str:
    h = raw.strip().lower().strip(".")
    h = re.sub(r"^https?://", "", h)
    h = h.split("/")[0].split(":")[0]
    return h[4:] if h.startswith("www.") else h


def host_type(h: str) -> str:
    return "platform-subdomain" if h.endswith(PLATFORM_SUFFIXES) else "site"


def build():
    DATA.mkdir(parents=True, exist_ok=True)
    captured = time.strftime("%Y-%m-%d")

    # ---- llmstxt.cloud ----
    llms = []
    for f in sorted(RAW.glob("llmstxt_page*.html"), key=lambda p: int(re.search(r"(\d+)", p.stem).group(1))):
        html = f.read_text("utf-8", "ignore")
        llms += [norm_host(d) for d in re.findall(r"s2/favicons\?domain=([^&\"]+)", html)]

    # ---- a2aregistry ----
    a2a_html = (RAW / "a2aregistry.html").read_text("utf-8", "ignore")
    a2a = re.findall(r"https?://([^/\"\s<>&\\]+)/[^\"\s<>&\\]*?agent-card\.json", a2a_html, re.I)
    a2a += re.findall(r"https?://([^/\"\s<>&\\]+)/[^\"\s<>&\\]*?agent\.json", a2a_html, re.I)
    a2a = [norm_host(h) for h in a2a]

    def clean(items, source):
        seen, out, dropped = set(), [], Counter()
        for h in items:
            if not h or h in seen:
                continue
            if h in BAD_HOSTS:
                dropped["directory-self"] += 1
                continue
            if not HOST_RE.match(h) or re.search(r"\.(png|jpe?g|svg|css|js|json|txt|xml|pdf|ico|webp)$", h):
                dropped["invalid"] += 1
                continue
            seen.add(h)
            out.append({"host": h, "source": source, "captured": captured})
        return out, dropped

    L, d1 = clean(llms, "llmstxt.cloud")
    A, d2 = clean(a2a, "a2aregistry.org")
    lset, aset = {x["host"] for x in L}, {x["host"] for x in A}

    # 合并：同一 host 保留两条来源
    pool = {}
    for rec in L + A:
        e = pool.setdefault(rec["host"], {"host": rec["host"], "sources": [], "captured": captured,
                                          "expected_llms_txt": 0, "expected_agent_card": 0})
        if rec["source"] not in e["sources"]:
            e["sources"].append(rec["source"])
        if rec["source"] == "llmstxt.cloud":
            e["expected_llms_txt"] = 1
        else:
            e["expected_agent_card"] = 1
    for e in pool.values():
        e["host_type"] = host_type(e["host"])
        e["sources"] = ";".join(e["sources"])

    rows = sorted(pool.values(), key=lambda r: r["host"])
    print(f"llmstxt.cloud {len(L)} (dropped {dict(d1)}) | a2a {len(A)} (dropped {dict(d2)})")
    print(f"unique pool {len(rows)} | overlap {len(lset & aset)}")

    # ---- 分层抽样 3000 条 ----
    llms_only = [r for r in rows if r["expected_llms_txt"] and not r["expected_agent_card"]]
    a2a_only = [r for r in rows if r["expected_agent_card"] and not r["expected_llms_txt"]]
    both = [r for r in rows if r["expected_agent_card"] and r["expected_llms_txt"]]

    rng = random.Random(SEED)
    n_both = min(len(both), 20)
    pick_both = rng.sample(both, n_both)
    rest = TARGET - n_both
    # 按池子大小分配剩余名额（2:1 偏好 llms 因为它是 GEO/AEO 主信号）
    n_a2a = min(len(a2a_only), rest // 4)
    n_llms = min(len(llms_only), rest - n_a2a)
    if n_llms + n_a2a < rest:  # llms 不够时用 a2a 补
        n_a2a = min(len(a2a_only), rest - n_llms)
    pick = rng.sample(llms_only, n_llms) + rng.sample(a2a_only, n_a2a) + pick_both
    pick.sort(key=lambda r: (r["sources"], r["host"]))

    def write_csv(path, records, with_id=True):
        cols = ["id", "host", "url", "sources", "expected_llms_txt", "expected_agent_card",
                "host_type", "captured"]
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow([c for c in cols if with_id or c != "id"])
            for i, r in enumerate(records, 1):
                row = [i, r["host"], f"https://{r['host']}", r["sources"],
                       r["expected_llms_txt"], r["expected_agent_card"], r["host_type"], r["captured"]]
                w.writerow(row if with_id else row[1:])

    write_csv(DATA / "geo_aeo_a2a_3000.csv", pick)
    write_csv(DATA / "geo_aeo_a2a_full.csv", rows)
    json.dump({"generated": captured, "seed": SEED, "target": TARGET,
               "sources": {"llmstxt.cloud": LLMS_BASE, "a2aregistry.org": A2A_URL},
               "pool_size": len(rows), "main_size": len(pick),
               "by_source": {"llmstxt.cloud": len(L), "a2aregistry.org": len(A)}},
              open(DATA / "sources.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)

    print(f"main {len(pick)} -> data/geo_aeo_a2a_3000.csv")
    print(f"  llms-only {n_llms} | a2a-only {n_a2a} | both {n_both}")
    print(f"full {len(rows)} -> data/geo_aeo_a2a_full.csv")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["fetch", "build", "all"])
    a = ap.parse_args()
    if a.cmd in ("fetch", "all"):
        fetch()
    if a.cmd in ("build", "all"):
        build()
