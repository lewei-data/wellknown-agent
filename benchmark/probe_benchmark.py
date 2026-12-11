#!/usr/bin/env python3
"""
批量探测基准域名，标注每个条目实际可命中的发现文件。

用法：
  python probe_benchmark.py                      # 探测全量池 data/geo_aeo_a2a_full.csv
  python probe_benchmark.py --input data/geo_aeo_a2a_3000.csv
  python probe_benchmark.py --workers 48 --timeout 10

输出：
  data/probe_results.jsonl    每行一个探测结果（可断点续跑）
  data/probe_results.csv      与输入合并后的结果，含 probe_status / probe_ok / probe_kind
"""
import argparse
import csv
import json
import pathlib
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


def probe(host: str, path: str, timeout: int) -> dict:
    url = f"https://{host}{path}"
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    t0 = time.time()
    rec = {"host": host, "path": path, "url": url, "status": None, "ctype": "",
           "final": None, "kind": "unknown", "ok": 0, "err": None, "ms": 0}
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
            body = r.read(8192)
            rec.update(status=r.status, ctype=(r.headers.get("Content-Type") or "").lower(),
                       final=r.geturl())
            text = body.decode("utf-8", "ignore").lstrip("\ufeff \r\n\t")
            ct = rec["ctype"]
            if "json" in ct or text.startswith("{"):
                rec["kind"] = "json" if text.startswith("{") else "other"
                rec["ok"] = int(text.startswith("{") and '"name"' in text[:4096])
            elif "html" in ct or text.lower().startswith(("<!doctype html", "<html")):
                rec["kind"] = "html-app-shell"
            elif text.startswith("#"):
                rec["kind"] = "markdown"
                rec["ok"] = int(200 <= r.status < 300)
            elif r.status == 200:
                rec["kind"] = "text"
                rec["ok"] = 1
    except urllib.error.HTTPError as e:
        rec.update(status=e.code, err=f"http_{e.code}")
    except urllib.error.URLError as e:
        reason = str(e.reason)
        rec["err"] = "cert" if "CERTIFICATE" in reason.upper() else (
            "dns" if ("NAME" in reason.upper() or "RESOLVE" in reason.upper()) else "conn")
    except Exception as e:
        rec["err"] = type(e).__name__
    rec["ms"] = int((time.time() - t0) * 1000)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(DATA / "geo_aeo_a2a_full.csv"))
    ap.add_argument("--workers", type=int, default=40)
    ap.add_argument("--timeout", type=int, default=10)
    args = ap.parse_args()

    rows = list(csv.DictReader(open(args.input, encoding="utf-8-sig")))
    jobs = []
    for r in rows:
        if r["expected_llms_txt"] == "1":
            jobs.append((r["host"], "/llms.txt"))
        if r["expected_agent_card"] == "1":
            jobs.append((r["host"], "/.well-known/agent-card.json"))
    print(f"targets: {len(rows)} rows, {len(jobs)} probes, workers={args.workers}")

    out_jsonl = DATA / "probe_results.jsonl"
    done = set()
    if out_jsonl.exists():
        for line in open(out_jsonl, encoding="utf-8"):
            try:
                d = json.loads(line)
                done.add((d["host"], d["path"]))
            except Exception:
                pass
        print(f"resume: {len(done)} already probed")

    todo = [j for j in jobs if j not in done]
    t0 = time.time()
    with open(out_jsonl, "a", encoding="utf-8") as f, ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(probe, h, p, args.timeout): (h, p) for h, p in todo}
        for i, fut in enumerate(as_completed(futs), 1):
            rec = fut.result()
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if i % 250 == 0:
                el = time.time() - t0
                print(f"  {i}/{len(todo)} {i/el:.1f}/s")

    results = {}
    for line in open(out_jsonl, encoding="utf-8"):
        d = json.loads(line)
        results[(d["host"], d["path"])] = d

    def summarize(key, label):
        rs = [v for (h, p), v in results.items() if p == key]
        ok = sum(v["ok"] for v in rs)
        print(f"{label}: n={len(rs)} ok={ok} ({ok/max(len(rs),1):.0%}) "
              f"status={Counter(str(v['status']) for v in rs).most_common(4)} "
              f"kind={Counter(v['kind'] for v in rs).most_common(4)} "
              f"err={Counter(v['err'] for v in rs if v['err']).most_common(4)}")

    summarize("/llms.txt", "llms.txt     ")
    summarize("/.well-known/agent-card.json", "agent-card   ")

    out_csv = DATA / "probe_results.csv"
    cols = list(rows[0].keys()) + ["probe_status", "probe_ok", "probe_kind", "probe_err",
                                   "probe_final_url", "probe_ms", "probe_checked"]
    now = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    with open(out_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writerow({c: c for c in cols})
        for r in rows:
            checks = [results[(r["host"], p)] for p in
                      ("/llms.txt", "/.well-known/agent-card.json") if (r["host"], p) in results]
            if not checks:
                continue
            best = next((c for c in checks if c["ok"]), checks[0])
            r.update(probe_status=best["status"], probe_ok=int(any(c["ok"] for c in checks)),
                     probe_kind=best["kind"], probe_err=best["err"] or "",
                     probe_final_url=best["final"] or "", probe_ms=best["ms"],
                     probe_checked=now)
            w.writerow(r)
    print(f"-> {out_csv}")


if __name__ == "__main__":
    main()
