#!/usr/bin/env python3
"""
从全量探测结果中导出主基准：3000 个实测命中的站点。

规则：
  - 只保留 probe_ok=1（实测 200 且内容形态正确）
  - 只保留 host_type=site（排除 workers.dev / vercel.app 等临时托管子域）
  - 双命中（llms.txt + agent-card）全部优先入选
  - 其余按来源分层随机抽满 3000，固定种子可复现

用法：python make_main.py [--target 3000]
输出：data/geo_aeo_a2a_3000.csv
"""
import argparse
import csv
import pathlib
import random

BASE = pathlib.Path(__file__).resolve().parent
DATA = BASE / "data"
SEED = 20261211

# 两段式公共后缀，避免把 *.co.uk 误当成同一根域
SLD = {"co.uk", "com.au", "com.br", "co.za", "co.il", "com.ua", "co.jp", "com.cn",
       "co.nz", "com.mx", "com.tr", "com.sg", "com.hk", "com.tw", "co.kr", "com.ar",
       "co.in", "com.my", "com.ph", "com.vn", "co.id", "com.sa", "com.eg", "com.ng"}


def root_domain(host: str) -> str:
    p = host.split(".")
    if len(p) >= 3 and ".".join(p[-2:]) in SLD:
        return ".".join(p[-3:])
    return ".".join(p[-2:])


def take(items, n, rng, max_per_root):
    """随机抽取 n 个，同一根域最多 max_per_root 个。"""
    items = list(items)
    rng.shuffle(items)
    seen, out = {}, []
    for r in items:
        k = root_domain(r["host"])
        if seen.get(k, 0) >= max_per_root:
            continue
        seen[k] = seen.get(k, 0) + 1
        out.append(r)
        if len(out) >= n:
            break
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=3000)
    ap.add_argument("--max-per-root", type=int, default=5, help="同一根域最多入选几条")
    ap.add_argument("--input", default=str(DATA / "probe_results.csv"))
    args = ap.parse_args()

    rows = list(csv.DictReader(open(args.input, encoding="utf-8-sig")))
    ok = [r for r in rows if r["probe_ok"] == "1" and r["host_type"] == "site"]
    both = [r for r in ok if r["expected_llms_txt"] == "1" and r["expected_agent_card"] == "1"]
    llms = [r for r in ok if r["expected_llms_txt"] == "1" and r["expected_agent_card"] != "1"]
    a2a = [r for r in ok if r["expected_agent_card"] == "1" and r["expected_llms_txt"] != "1"]
    print(f"eligible: {len(ok)} (both {len(both)}, llms {len(llms)}, a2a {len(a2a)})")

    rng = random.Random(SEED)
    pick = take(both, len(both), rng, args.max_per_root)
    rest = args.target - len(pick)
    # 保持约 5:1 的 llms : a2a 比例，贴近两个来源的体量
    n_a2a = min(len(a2a), round(rest / 6))
    n_llms = min(len(llms), rest - n_a2a)
    n_a2a = min(len(a2a), rest - n_llms)
    pick += take(llms, n_llms, rng, args.max_per_root) + take(a2a, n_a2a, rng, args.max_per_root)

    # 根域上限导致不足时，从剩余池放宽上限补满
    if len(pick) < args.target:
        chosen = {r["host"] for r in pick}
        seen = {}
        for r in pick:
            k = root_domain(r["host"])
            seen[k] = seen.get(k, 0) + 1
        extra = [r for r in ok if r["host"] not in chosen]
        rng.shuffle(extra)
        for r in extra:
            k = root_domain(r["host"])
            if seen.get(k, 0) >= args.max_per_root * 4:
                continue
            seen[k] = seen.get(k, 0) + 1
            pick.append(r)
            if len(pick) >= args.target:
                break
    pick.sort(key=lambda r: (r["sources"], r["host"]))
    print(f"picked {len(pick)} | llms {n_llms} + a2a {n_a2a} + both {len(both)}")

    cols = ["id", "host", "url", "sources", "expected_llms_txt", "expected_agent_card",
            "probe_kind", "probe_status", "probe_ms", "captured", "verified_at"]
    out = DATA / "geo_aeo_a2a_3000.csv"
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for i, r in enumerate(pick, 1):
            w.writerow([i, r["host"], r["url"], r["sources"], r["expected_llms_txt"],
                        r["expected_agent_card"], r["probe_kind"], r["probe_status"],
                        r["probe_ms"], r["captured"], r["probe_checked"]])
    print(f"-> {out}")


if __name__ == "__main__":
    main()
