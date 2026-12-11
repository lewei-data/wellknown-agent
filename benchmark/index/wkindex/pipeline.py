"""每日流水线：seed → scan → score → index → report。"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import random
import re
import time
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta

from . import config, extract, fetch, score as scoring, store

TWO_LEVEL = {"com.cn", "net.cn", "org.cn", "gov.cn", "co.uk", "org.uk", "ac.uk", "co.jp",
             "or.jp", "com.au", "net.au", "com.br", "com.hk", "com.tw", "com.sg", "co.kr"}
LOGIN = re.compile(r"(登录|登陆|sign\s?in|log\s?in|account/login|/login)", re.I)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def root_of(host: str) -> str:
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    if ".".join(parts[-2:]) in TWO_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def shard_of(host: str) -> int:
    return zlib.crc32(host.encode()) % 7


# ---------------- seed ----------------
def cmd_seed(args) -> None:
    rows = []
    ts = now_iso()
    with open(config.BENCH_CSV, encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            src = r["sources"]
            s = "both" if ";" in src or "双源" in src else ("llms" if "llmstxt" in src else "a2a")
            rows.append((
                r["host"], r["host"], root_of(r["host"]), "global", s,
                int(r.get("expected_llms_txt") or 0), int(r.get("expected_agent_card") or 0),
                None, None, f"src:{s}", shard_of(r["host"]), ts, 1,
            ))
    if config.CN_CSV.exists():
        with open(config.CN_CSV, encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                host = (r.get("host") or "").strip().lower()
                if not host:
                    continue
                rows.append((
                    host, host, root_of(host), "cn", "brand", 0, 0,
                    r.get("industry"), r.get("brand"), "src:brand", shard_of(host), ts, 1,
                ))
    store.xmany(
        """INSERT OR REPLACE INTO site
           (site_id, host, root, cohort, sources, expected_llms, expected_card,
            industry, brand, stratum, shard, first_seen, active)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    for label, sql in (("global", "SELECT COUNT(*) c FROM site WHERE cohort='global'"),
                       ("cn", "SELECT COUNT(*) c FROM site WHERE cohort='cn'")):
        print(f"seed {label}: {store.one(sql)['c']}")
    store.set_meta("seeded_at", ts)


# ---------------- scan ----------------
def _fresh_days(home: dict, headers: dict) -> int:
    from email.utils import parsedate_to_datetime

    cands = [str(x) for x in ((home.get("jsonld") or {}).get("dates") or [])]
    lm = headers.get("last-modified") or ""
    if lm:
        try:
            cands.append(parsedate_to_datetime(lm).date().isoformat())
        except Exception:
            pass
    best = None
    for s in cands:
        s = s.strip()
        if not s:
            continue
        m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
        if not m:
            continue
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        best = d if best is None or d > best else best
    if not best:
        return 9999
    return max(0, (date.today() - best).days)


def _diff_summary(old: bytes | None, new: bytes) -> str:
    if not old:
        return "new"
    try:
        a = old.decode("utf-8", "ignore").splitlines()
        b = new.decode("utf-8", "ignore").splitlines()
    except Exception:
        return "binary"
    sa, sb = set(a), set(b)
    added = [x for x in b if x not in sa][:2]
    removed = [x for x in a if x not in sb][:2]
    parts = []
    if added:
        parts.append("+" + " | ".join(x.strip()[:80] for x in added if x.strip()))
    if removed:
        parts.append("-" + " | ".join(x.strip()[:80] for x in removed if x.strip()))
    return "；".join(parts)[:300] or "reorder"


def _home_feature(resp: fetch.Resp, site: dict) -> dict:
    if resp.err:
        return {"status": 0, "err": resp.err, "blocked": False}
    if resp.status != 200:
        return {"status": resp.status, "err": None, "blocked": False}
    feat = extract.parse_html(resp.body)
    robots_meta = (feat.get("robots_meta") or "").lower()
    xrt = (resp.headers.get("x-robots-tag") or "").lower()
    feat.update({
        "status": resp.status,
        "ttfb_ms": resp.ttfb_ms,
        "final_url": resp.final_url,
        "noindex": ("noindex" in robots_meta) or ("noindex" in xrt),
        "login_redirect": bool(LOGIN.search(resp.final_url or "")) and resp.final_url != resp.url,
        "blocked": False,
        "fresh_days": _fresh_days(feat, resp.headers),
    })
    return feat


def _scan_site(site: dict, obs_date: str, is_home_day: bool, timeout: float,
               deadline: float = 40.0) -> dict:
    sid, host = site["site_id"], site["host"]
    out = {"site_id": sid, "ok": False, "err": None, "probes": 0}
    base = f"https://{host}"
    feats: dict[str, dict] = {}
    t0 = time.time()

    for path, kind, cap, daily in config.ARTIFACTS:
        st = store.get_state(sid, path)
        if not daily and st and st["fetched_at"] and st["fetched_at"][:10] >= (
                date.today() - timedelta(days=7)).isoformat():
            continue
        left = deadline - (time.time() - t0)
        if left <= 1:
            out["err"] = "deadline"
            break
        resp = fetch.get(base + path, cap,
                         etag=(st["etag"] if st else None),
                         last_modified=(st["last_modified"] if st else None),
                         timeout=min(timeout, left), retries=0)
        out["probes"] += 1
        old_sha = st["sha"] if st else None
        if resp.status == 304:
            store.put_obs({"site_id": sid, "obs_date": obs_date, "path": path, "status": 304,
                           "err": None, "bytes": 0, "ttfb_ms": resp.ttfb_ms, "sha": old_sha,
                           "changed": 0, "final_url": resp.final_url})
            continue
        sha = hashlib.sha256(resp.body).hexdigest() if resp.body else None
        changed = bool(sha and sha != old_sha)
        store.put_obs({"site_id": sid, "obs_date": obs_date, "path": path,
                       "status": resp.status, "err": resp.err, "bytes": len(resp.body),
                       "ttfb_ms": resp.ttfb_ms, "sha": sha, "changed": int(changed),
                       "truncated": int(resp.truncated), "final_url": resp.final_url})
        if resp.err:
            out["err"] = resp.err
            store.put_state({"site_id": sid, "path": path, "etag": None, "last_modified": None,
                             "sha": None, "status": 0, "fetched_at": now_iso()})
            feats[kind] = {"status": 0, "err": resp.err, "valid": False}
            store.put_feature(sid, obs_date, kind, feats[kind])
            if resp.err in ("dns", "tls"):
                # 域名解析不了或证书不可用，其余路径不可能成功，直接结束该站
                out["ok"] = True
                return out
            continue
        store.put_state({"site_id": sid, "path": path,
                         "etag": resp.headers.get("etag"),
                         "last_modified": resp.headers.get("last-modified"),
                         "sha": sha, "status": resp.status, "fetched_at": now_iso()})
        prev_status = st["status"] if st else None
        if st is not None:
            if resp.status == 200 and prev_status != 200:
                kind_ev = "appear"
            elif resp.status != 200 and prev_status == 200:
                kind_ev = "disappear"
            elif changed:
                kind_ev = "modify"
            else:
                kind_ev = None
            if kind_ev:
                store.add_change({"site_id": sid, "path": path, "obs_date": obs_date,
                                  "kind": kind_ev, "old_sha": old_sha, "new_sha": sha,
                                  "bytes_delta": len(resp.body),
                                  "summary": "" if kind_ev != "modify" else "changed"})

        if kind == "robots":
            data = extract.parse_robots(resp.body) if resp.status == 200 else {"exists": False, "answer_ratio": 1.0}
        elif kind == "llms":
            data = extract.parse_llms(resp.body, resp.status, resp.headers.get("content-type", ""))
        elif kind in ("agentcard", "agentjson"):
            data = extract.parse_agent_card(resp.body, resp.status)
        elif kind in ("mcp", "openapi", "aiplugin"):
            data = extract.parse_json_api(resp.body, resp.status, kind)
        elif kind == "sitemap":
            data = extract.parse_sitemap(resp.body, resp.status)
        else:
            data = {"status": resp.status}
        data.setdefault("status", resp.status)
        feats[kind] = data
        if changed or not store.get_feature(sid, obs_date, kind):
            store.put_feature(sid, obs_date, kind, data)

    # 首页：首轮全量，之后按分片每周一次
    home_path, home_kind, home_cap = config.HOME_PAGE
    st = store.get_state(sid, home_path)
    have_home = store.get_feature_recent(sid, obs_date, "home", 10)[0]
    need_home = is_home_day or st is None or not have_home
    if need_home:
        robots = feats.get("robots") or store.get_feature_recent(sid, obs_date, "robots", 30)[0] or {}
        if robots.get("self_allowed") is False:
            store.put_feature(sid, obs_date, home_kind, {"status": 0, "blocked": True})
        else:
            resp = fetch.get(base + "/", home_cap,
                             etag=(st["etag"] if st else None),
                             last_modified=(st["last_modified"] if st else None),
                             timeout=max(2.0, min(timeout, deadline - (time.time() - t0))),
                             retries=0)
            out["probes"] += 1
            if resp.status == 304:
                store.put_obs({"site_id": sid, "obs_date": obs_date, "path": "/", "status": 304,
                               "err": None, "bytes": 0, "ttfb_ms": resp.ttfb_ms,
                               "sha": st["sha"] if st else None, "changed": 0})
            else:
                sha = hashlib.sha256(resp.body).hexdigest() if resp.body else None
                store.put_obs({"site_id": sid, "obs_date": obs_date, "path": "/",
                               "status": resp.status, "err": resp.err, "bytes": len(resp.body),
                               "ttfb_ms": resp.ttfb_ms, "sha": sha, "changed": 0})
                store.put_state({"site_id": sid, "path": home_path,
                                 "etag": resp.headers.get("etag"),
                                 "last_modified": resp.headers.get("last-modified"),
                                 "sha": sha, "status": resp.status, "fetched_at": now_iso()})
                feat = _home_feature(resp, site)
                old = store.get_feature_recent(sid, obs_date, home_kind, 30)[0]
                if feat.get("status") != 200 or json.dumps(feat, sort_keys=True) != json.dumps(old or {}, sort_keys=True):
                    store.put_feature(sid, obs_date, home_kind, feat)

    out["ok"] = True
    return out


def cmd_scan(args) -> None:
    sites = store.load_sites(args.cohort, args.limit)
    if not sites:
        print("no sites; run `seed` first")
        return
    obs_date = args.date or date.today().isoformat()
    if getattr(args, "shard", False):
        wd = datetime.now().weekday()
        sites = [s for s in sites if s["shard"] == wd]
    if getattr(args, "resume", False):
        done = {r["site_id"] for r in store.q(
            "SELECT DISTINCT site_id FROM obs WHERE obs_date=?", (obs_date,))}
        sites = [s for s in sites if s["site_id"] not in done]
        print(f"resume: {len(done)} sites already scanned, {len(sites)} to go")
    run_id = uuid.uuid4().hex[:12]
    t0 = time.time()
    store.x("INSERT OR REPLACE INTO run_log(run_id, started_at, obs_date, sites, ok, failed, note) "
            "VALUES (?,?,?,?,0,0,?)", (run_id, now_iso(), obs_date, len(sites), "running"))
    done = ok = 0
    errs: dict[str, int] = {}
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_scan_site, s, obs_date,
                          datetime.now().weekday() == s["shard"], args.timeout): s for s in sites}
        for fut in as_completed(futs):
            done += 1
            try:
                r = fut.result()
                ok += 1 if r["ok"] else 0
                if r["err"]:
                    errs[r["err"]] = errs.get(r["err"], 0) + 1
            except Exception as e:  # noqa: BLE001
                errs[type(e).__name__] = errs.get(type(e).__name__, 0) + 1
            if done % 100 == 0 or done == len(sites):
                rate = done / max(time.time() - t0, 1e-6)
                print(f"  scan {done}/{len(sites)}  {rate:.0f} site/s  ok={ok}  errs={errs}", flush=True)
    store.x("UPDATE run_log SET ended_at=?, ok=?, failed=?, note=? WHERE run_id=?",
            (now_iso(), ok, len(sites) - ok, json.dumps(errs, ensure_ascii=False), run_id))
    cov = store.date_coverage(obs_date)
    print(f"scan done {obs_date}: sites={cov.get('sites')} probes={cov.get('probes')} "
          f"ok={cov.get('ok')} failed={cov.get('failed')}")


# ---------------- score ----------------
KINDS = ("robots", "llms", "sitemap", "agentcard", "agentjson", "mcp", "openapi", "aiplugin", "home")


def _latest_features(obs_date: str, max_age_days: int = 30) -> dict[str, dict]:
    """一次取出每个站点每个 artifact 在 obs_date 之前最近一次的特征。"""
    rows = store.q(
        """SELECT f.site_id, f.kind, f.data, m.md
           FROM feature f
           JOIN (SELECT site_id, kind, MAX(obs_date) AS md FROM feature
                 WHERE obs_date <= ? GROUP BY site_id, kind) m
             ON f.site_id = m.site_id AND f.kind = m.kind AND f.obs_date = m.md""",
        (obs_date,),
    )
    cutoff = (date.fromisoformat(obs_date) - timedelta(days=max_age_days)).isoformat()
    home_cutoff = (date.fromisoformat(obs_date) - timedelta(days=10)).isoformat()
    out: dict[str, dict] = {}
    for r in rows:
        if r["md"] < cutoff:
            continue
        if r["kind"] == "home" and r["md"] < home_cutoff:
            continue
        out.setdefault(r["site_id"], {})[r["kind"]] = json.loads(r["data"])
    return out


def _bundle(site: dict, feats: dict[str, dict]) -> dict:
    f = {"brand": (site.get("brand") or site["root"].split(".")[0]).lower()}
    for k in KINDS:
        f[k] = feats.get(k)
    return f


def cmd_score(args) -> None:
    obs_date = args.date or date.today().isoformat()
    sites = store.load_sites(args.cohort, args.limit)
    feats = _latest_features(obs_date)
    rows = []
    dist = {"AVI": [], "ACI": [], "ATI": []}
    for s in sites:
        r = scoring.score_site(_bundle(s, feats.get(s["site_id"], {})))
        rows.append((s["site_id"], obs_date, r["l1"], r["l2"], r["l3"],
                     json.dumps(r["l1_detail"], ensure_ascii=False),
                     json.dumps(r["l2_detail"], ensure_ascii=False),
                     json.dumps(r["l3_detail"], ensure_ascii=False), r["rule_version"]))
        dist["AVI"].append(r["l1"])
        dist["ACI"].append(r["l2"])
        dist["ATI"].append(r["l3"])
    store.xmany("INSERT OR REPLACE INTO score(site_id, obs_date, l1, l2, l3, l1_json, l2_json, l3_json, rule_version) "
                "VALUES (?,?,?,?,?,?,?,?,?)", rows)
    for k, v in dist.items():
        if v:
            v2 = sorted(v)
            print(f"  {k}: mean={sum(v)/len(v):.1f} median={v2[len(v2)//2]:.1f} n={len(v)}")


# ---------------- index ----------------
def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else 0.0


def _bootstrap_ci(xs: list[float], base_mean: float, rounds: int = 300) -> tuple[float, float]:
    if len(xs) < 30 or base_mean <= 0:
        return (float("nan"), float("nan"))
    rnd = random.Random(42)
    vals = []
    n = len(xs)
    for _ in range(rounds):
        s = sum(xs[rnd.randrange(n)] for _ in range(n)) / n
        vals.append(100.0 * s / base_mean)
    vals.sort()
    return (round(vals[int(0.025 * rounds)], 2), round(vals[int(0.975 * rounds)], 2))


def _base_date(obs_date: str) -> str:
    b = store.get_meta("base_date")
    if b:
        return b
    r = store.one("SELECT MIN(obs_date) d FROM score WHERE obs_date <= ?", (obs_date,))
    b = r["d"] if r and r["d"] else obs_date
    store.set_meta("base_date", b)
    return b


def _scope_match(scope: str, row) -> bool:
    if scope.startswith("cohort:"):
        return row["cohort"] == scope.split(":", 1)[1]
    if scope.startswith("sources:"):
        return row["sources"] == scope.split(":", 1)[1]
    return True


def _cards(feats: dict[str, dict]) -> dict[str, dict]:
    out = {}
    for sid, f in feats.items():
        home = f.get("home") or {}
        j = home.get("jsonld") or {}
        out[sid] = {
            "llms": bool((f.get("llms") or {}).get("valid")),
            "card": bool((f.get("agentcard") or {}).get("valid")
                         or (f.get("agentjson") or {}).get("valid")),
            "schema": bool(j.get("nodes")),
            "offer": bool((j.get("product") or {}).get("price")),
            "price_text": (home.get("price_hits") or 0) > 0,
            "robots_blocked": bool(((f.get("robots") or {}).get("answer_blocked") or [])),
            "pay": bool((f.get("agentcard") or {}).get("pay_hint")),
            "paradox": bool((f.get("llms") or {}).get("valid")
                            and ((f.get("robots") or {}).get("answer_blocked") or [])),
        }
    return out


def cmd_index(args) -> None:
    obs_date = args.date or date.today().isoformat()
    base = args.base or _base_date(obs_date)
    cols = {"AVI": "l1", "ACI": "l2", "ATI": "l3"}
    scopes = ["all", "cohort:global", "cohort:cn", "sources:llms", "sources:a2a", "sources:brand"]
    sql = (f"SELECT t.site_id, {', '.join(f'{v} AS {k}' for k, v in cols.items())}, "
           "s.cohort, s.sources FROM score t JOIN site s ON s.site_id=t.site_id WHERE t.obs_date=?")
    base_rows = [dict(r) for r in store.q(sql, (base,))]
    cur_rows = [dict(r) for r in store.q(sql, (obs_date,))]
    cards = _cards(_latest_features(obs_date))
    rows, breadth_rows = [], []

    for scope in scopes:
        bmap = {r["site_id"]: r for r in base_rows if _scope_match(scope, r)}
        fixed = [r for r in cur_rows if r["site_id"] in bmap and _scope_match(scope, r)]
        for code in cols:
            xs = [float(r[code] or 0) for r in fixed]
            bm = _mean([float(bmap[r["site_id"]][code] or 0) for r in fixed])
            val = round(100.0 * _mean(xs) / bm, 2) if bm > 0 else None
            lo, hi = _bootstrap_ci(xs, bm)
            rows.append((code, obs_date, "fixed", scope, val, round(_mean(xs), 2),
                         len(xs), lo, hi))
        for metric in ("llms", "card", "schema", "offer", "price_text",
                       "robots_blocked", "pay", "paradox"):
            vals = [1.0 if cards.get(r["site_id"], {}).get(metric) else 0.0 for r in fixed]
            breadth_rows.append((obs_date, "fixed", scope, metric,
                                 round(100.0 * _mean(vals), 2) if vals else None, len(vals)))

    store.xmany("INSERT OR REPLACE INTO index_daily(code, obs_date, cohort, scope, value, mean, n, ci_low, ci_high) "
                "VALUES (?,?,?,?,?,?,?,?,?)", rows)
    store.xmany("INSERT OR REPLACE INTO breadth(obs_date, cohort, scope, metric, value, n) "
                "VALUES (?,?,?,?,?,?)", breadth_rows)
    print(f"index {obs_date} (base {base})")
    for r in rows:
        if r[3] == "all":
            print(f"  {r[0]}: {r[4]}  mean={r[5]}  n={r[6]}  ci=({r[7]},{r[8]})")


# ---------------- report ----------------
def _fmt(v) -> str:
    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:g}"


def _ci(lo, hi) -> str:
    if lo is None or hi is None or (isinstance(lo, float) and math.isnan(lo)):
        return "—"
    return f"{lo:g}–{hi:g}"


def cmd_report(args) -> None:
    obs_date = args.date or date.today().isoformat()
    base = _base_date(obs_date)
    idx = {(r["code"], r["scope"]): r for r in store.q(
        "SELECT * FROM index_daily WHERE obs_date=?", (obs_date,))}
    brd = {(r["scope"], r["metric"]): r for r in store.q(
        "SELECT * FROM breadth WHERE obs_date=?", (obs_date,))}
    prev = store.one("SELECT MAX(obs_date) d FROM index_daily WHERE obs_date < ?", (obs_date,))
    prev_date = prev["d"] if prev and prev["d"] else None
    prev_idx = {}
    if prev_date:
        prev_idx = {(r["code"], r["scope"]): r for r in store.q(
            "SELECT * FROM index_daily WHERE obs_date=?", (prev_date,))}
    cov = store.date_coverage(obs_date)
    changes = store.q(
        """SELECT path, kind, COUNT(*) c FROM change_event WHERE obs_date=? GROUP BY path, kind
           ORDER BY c DESC""", (obs_date,))

    lines = [f"# AI 渠道指数日报 · {obs_date}", ""]
    lines.append(f"样本：{cov.get('sites', 0)} 站 / {cov.get('probes', 0)} 次探针；"
                 f"失败 {cov.get('failed', 0)}（DNS/TLS/超时，未计入得分）；基期 {base}。")
    lines.append("")
    lines.append("## 三层指数（定基 100）")
    lines.append("")
    lines.append("| 指数 | 层 | 数值 | 日变化 | 95% CI | 样本 |")
    lines.append("|---|---|---|---|---|---|")
    for code, (name, _l, layer) in config.INDEXES.items():
        r = idx.get((code, "all"))
        if not r:
            continue
        d = ""
        p = prev_idx.get((code, "all"))
        if p and p["value"] and r["value"]:
            d = f"{r['value'] - p['value']:+.2f}"
        lines.append(f"| {code}（{name}） | {layer} | {_fmt(r['value'])} | {d} | "
                     f"{_ci(r['ci_low'], r['ci_high'])} | {r['n']} |")
    lines.append("")
    if obs_date == base:
        lines.append("> 基期日：三层指数按定义记为 100，日变化从次日起可读；本期数值用于确定各站的基线水平。")
        lines.append("")
    lines.append("## 结构与广度")
    lines.append("")
    lines.append("| 指标 | 全样本 | global | cn_brand |")
    lines.append("|---|---|---|---|")
    label = {"llms": "有效 llms.txt", "card": "有效 A2A agent card", "schema": "首页有 JSON-LD",
             "offer": "Offer 带价格", "price_text": "页面文本含价格", "robots_blocked": "屏蔽检索爬虫",
             "pay": "声明支付/结算协议", "paradox": "开放悖论（声明却屏蔽）"}
    for m, lab in label.items():
        vals = []
        for scope in ("all", "cohort:global", "cohort:cn"):
            r = brd.get((scope, m))
            vals.append(_fmt(r["value"]) + "%" if r and r["value"] is not None else "—")
        lines.append(f"| {lab} | {vals[0]} | {vals[1]} | {vals[2]} |")
    lines.append("")
    lines.append("## 当日变更")
    lines.append("")
    total_changes = sum(c["c"] for c in changes)
    lines.append(f"共 {total_changes} 条文件变更事件。")
    lines.append("")
    if changes:
        lines.append("| 路径 | 类型 | 次数 |")
        lines.append("|---|---|---|")
        for c in changes[:12]:
            lines.append(f"| {c['path']} | {c['kind']} | {c['c']} |")
        lines.append("")

    # 站点排行
    top = store.q(
        """SELECT s.host, t.l1, t.l2, t.l3,
                  (COALESCE(t.l1,0)+COALESCE(t.l2,0)+COALESCE(t.l3,0))/3 AS avg
           FROM score t JOIN site s ON s.site_id=t.site_id
           WHERE t.obs_date=? AND s.cohort='global'
           ORDER BY avg DESC LIMIT 10""", (obs_date,))
    if top:
        lines.append("## 三层综合 Top 10（global）")
        lines.append("")
        lines.append("| 站点 | AVI | ACI | ATI | 均值 |")
        lines.append("|---|---|---|---|---|")
        for r in top:
            lines.append(f"| {r['host']} | {r['l1']:.0f} | {r['l2']:.0f} | {r['l3']:.0f} | {r['avg']:.1f} |")
        lines.append("")

    md = "\n".join(lines) + "\n"
    out_dir = config.PUBLISH / "daily"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / f"{obs_date}.md").write_text(md, encoding="utf-8")
    payload = {
        "date": obs_date, "base_date": base, "coverage": cov,
        "index": {code: (idx.get((code, "all"))["value"] if idx.get((code, "all")) else None)
                  for code in config.INDEXES},
        "layers": {code: config.INDEXES[code][2] for code in config.INDEXES},
        "breadth": {m: (brd.get(("all", m))["value"] if brd.get(("all", m)) else None)
                    for m in ("llms", "card", "schema", "offer", "price_text",
                              "robots_blocked", "pay", "paradox")},
        "rule_version": config.RULE_VERSION,
    }
    (config.PUBLISH / "index_latest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(md)


# ---------------- monthly ----------------
def _month_bounds(month: str) -> tuple[str, str]:
    import calendar
    y, m = [int(x) for x in month.split("-")]
    return f"{month}-01", f"{month}-{calendar.monthrange(y, m)[1]:02d}"


def _date_on_or_before(d: str) -> str | None:
    r = store.one("SELECT MAX(obs_date) x FROM index_daily WHERE obs_date <= ?", (d,))
    return r["x"] if r and r["x"] else None


def cmd_monthly(args) -> None:
    month = args.month or date.today().strftime("%Y-%m")
    start, end = _month_bounds(month)
    last = _date_on_or_before(end)
    if not last:
        print("no index data")
        return
    first = store.one("SELECT MIN(obs_date) x FROM index_daily WHERE obs_date >= ?", (start,))["x"]
    ref = _date_on_or_before((date.fromisoformat(start) - timedelta(days=1)).isoformat())
    ref = ref or first

    def idx(d, code):
        r = store.one("SELECT * FROM index_daily WHERE obs_date=? AND code=? AND scope='all'", (d, code))
        return r

    lines = [f"# AI 渠道指数月报 · {month}", ""]
    lines.append(f"本期 {first} → {last}，对比基准 {ref}；基期 {_base_date(last)}；规则版本 {config.RULE_VERSION}。")
    if ref == first:
        lines.append("")
        lines.append("> 本月为首个采集月，无上月可比；期初值即基期 100。")
    lines.append("")
    lines.append("| 指数 | 层 | 期初 | 期末 | 变化 | 95% CI（期末） | 样本 |")
    lines.append("|---|---|---|---|---|---|---|")
    for code, (name, _l, layer) in config.INDEXES.items():
        a, b = idx(ref, code), idx(last, code)
        if not b:
            continue
        delta = f"{b['value'] - a['value']:+.2f}" if a and a["value"] and b["value"] else "—"
        lines.append(f"| {code}（{name}） | {layer} | {_fmt(a['value'] if a else None)} | "
                     f"{_fmt(b['value'])} | {delta} | {_ci(b['ci_low'], b['ci_high'])} | {b['n']} |")
    lines.append("")

    # 退化率
    fa = _latest_features(ref)
    fb = _latest_features(last)
    both = [s for s in fb if s in fa]
    lines.append("## AI 表面退化（本期）")
    lines.append("")
    lines.append("| 资产 | 期初有效 | 期末消失 | 期末新增 | 退化率 |")
    lines.append("|---|---|---|---|---|")
    for kind, path, label in (("llms", "llms", "llms.txt"), ("card", "card", "A2A agent card")):
        def has(f, sid, k=path):
            if k == "llms":
                return bool((f.get(sid, {}).get("llms") or {}).get("valid"))
            return bool((f.get(sid, {}).get("agentcard") or {}).get("valid")
                        or (f.get(sid, {}).get("agentjson") or {}).get("valid"))
        had = [s for s in both if has(fa, s)]
        lost = [s for s in had if not has(fb, s)]
        gained = [s for s in both if has(fb, s) and not has(fa, s)]
        rate = f"{100.0 * len(lost) / len(had):.1f}%" if had else "—"
        lines.append(f"| {label} | {len(had)} | {len(lost)} | {len(gained)} | {rate} |")
    lines.append("")

    # 异动
    a_rows = {r["site_id"]: r for r in store.q(
        "SELECT site_id, l1, l2, l3 FROM score WHERE obs_date=?", (ref,))}
    b_rows = store.q("""SELECT t.site_id, s.host, t.l1, t.l2, t.l3 FROM score t
                        JOIN site s ON s.site_id=t.site_id WHERE t.obs_date=?""", (last,))
    movers = []
    for r in b_rows:
        a = a_rows.get(r["site_id"])
        if not a:
            continue
        d = ((r["l1"] - a["l1"]) + (r["l2"] - a["l2"]) + (r["l3"] - a["l3"])) / 3.0
        movers.append((d, r["host"], r["l1"], r["l2"], r["l3"]))
    movers.sort(reverse=True)
    if ref != first:
        lines.append("## 本期异动 Top 10 / Bottom 10")
        lines.append("")
        lines.append("| 站点 | AVI | ACI | ATI | 综合变化 |")
        lines.append("|---|---|---|---|---|")
        for d, host, l1, l2, l3 in movers[:10] + movers[-10:]:
            lines.append(f"| {host} | {l1:.0f} | {l2:.0f} | {l3:.0f} | {d:+.1f} |")
        lines.append("")
    lines.append("> 月度指数为定基比，反映同一固定面板的变化，不代表绝对水平；"
                 "结构面每日更新，行为面（ACI-B）尚未启用，本期 ACI 为结构面 ACI-S。")
    md = "\n".join(lines) + "\n"
    out = config.PUBLISH / "monthly"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{month}.md").write_text(md, encoding="utf-8")
    print(md)


# ---------------- status ----------------
def cmd_status(args) -> None:
    sites = store.one("SELECT COUNT(*) c FROM site")
    last = store.last_obs_date()
    cov = store.date_coverage(last) if last else {}
    print(f"sites={sites['c'] if sites else 0}  last_obs={last}  base={store.get_meta('base_date')}")
    if cov:
        print(f"  probes={cov.get('probes')} ok={cov.get('ok')} failed={cov.get('failed')}")
    runs = store.q("SELECT * FROM run_log ORDER BY started_at DESC LIMIT 5")
    for r in runs:
        print(f"  run {r['run_id']} {r['started_at']} → {r['ended_at']} sites={r['sites']} "
              f"ok={r['ok']} failed={r['failed']}")
    stale = ""
    if last:
        days = (date.today() - date.fromisoformat(last)).days
        stale = "OK" if days <= 1 else f"STALE {days}d"
    print(f"freshness: {stale}")
