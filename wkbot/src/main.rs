//! WellKnownBot entry point.
//!
//! P0 modes:
//!   wkbot --check                     # preflight: SEFS writable + RPDSQL reachable
//!   wkbot --url https://example.com/
//!   wkbot --seeds seeds.txt --concurrency 16
//! Configuration falls back to WKBOT_DATA_ROOT / WKBOT_DSN / WKBOT_CONCURRENCY.

use std::collections::{HashMap, HashSet};
use std::fs::File;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{mpsc, Arc};
use std::time::Instant;

use serde_json::json;
use wkb_core::robots::Robots;
use wkb_core::{extract, simhash, timeutil, url_canon};
use wkb_crawl::{FetchConfig, Fetched, Fetcher};
use wkb_store::manifest::MemoryDb;
use wkb_store::{Layout, MetaDb, PageRow, SegmentInfo, SegmentRow, WarcWriter};

const UA: &str = "WellKnownBot/1.0 (+https://ai.boraydata.com/agent/bot)";

fn main() {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info")).init();
    if let Err(e) = run() {
        eprintln!("wkbot: {e}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), String> {
    let args = Args::parse()?;
    let layout = Layout::new(&args.data_root);
    let mut db = make_db(args.dsn.as_deref())?;

    if args.check {
        // systemd passes an empty WKBOT_DSN word, which must not be reported as
        // "rpdsql" after make_db() already fell back to the memory backend.
        let has_dsn = args
            .dsn
            .as_deref()
            .map(|s| !s.trim().is_empty())
            .unwrap_or(false);
        return run_check(&layout, db.as_mut(), has_dsn);
    }

    let fetch_cfg = FetchConfig {
        timeout_ms: args.timeout_ms,
        max_bytes: args.max_bytes,
        user_agent: args.user_agent.clone(),
        proxy: args.proxy.clone(),
    };

    let mut stats = Stats::default();
    let mut session = Some(open_session(
        &layout,
        db.as_mut(),
        &args.owner,
        args.segment_bytes,
        args.level,
    )?);

    if let Some(url) = &args.url {
        let fetcher = Fetcher::new(&fetch_cfg).map_err(|e| e.to_string())?;
        let fetched = fetcher.fetch(url).map_err(|e| e.to_string())?;
        ingest(session.as_mut().unwrap(), &fetched)?;
        stats.fetched = 1;
        if let Some(s) = session.take() {
            stats.pages += finish_session(s, db.as_mut())? as u64;
            stats.segments += 1;
        }
    } else if let Some(seed_path) = &args.seeds {
        let urls = load_seeds(seed_path, args.limit)?;
        log::info!(
            "seeds: {} urls, concurrency {}",
            urls.len(),
            args.concurrency
        );
        let counter = Arc::new(AtomicUsize::new(0));
        let (tx, rx) = mpsc::channel::<Msg>();

        std::thread::scope(|scope| -> Result<(), String> {
            for _ in 0..args.concurrency {
                let tx = tx.clone();
                let urls = &urls;
                let counter = Arc::clone(&counter);
                let cfg = fetch_cfg.clone();
                let ignore_robots = args.ignore_robots;
                scope.spawn(move || {
                    let fetcher = match Fetcher::new(&cfg) {
                        Ok(f) => f,
                        Err(e) => {
                            let _ = tx.send(Msg::Fatal(e.to_string()));
                            return;
                        }
                    };
                    let mut robots_cache: HashMap<String, Option<Robots>> = HashMap::new();
                    loop {
                        let i = counter.fetch_add(1, Ordering::Relaxed);
                        if i >= urls.len() {
                            break;
                        }
                        let url = &urls[i];
                        if !ignore_robots {
                            let host = url_canon::host_of(url).unwrap_or_default();
                            if !robots_cache.contains_key(&host) {
                                let txt =
                                    fetcher.fetch_text(&format!("https://{}/robots.txt", host));
                                robots_cache.insert(host.clone(), txt.map(|t| Robots::parse(&t)));
                            }
                            let allowed = robots_cache
                                .get(&host)
                                .and_then(|o| o.as_ref())
                                .map(|r| r.allows(UA, &url_canon::path_and_query(url)))
                                .unwrap_or(true);
                            if !allowed {
                                let _ = tx.send(Msg::Skipped(url.clone()));
                                continue;
                            }
                        }
                        match fetcher.fetch(url) {
                            Ok(f) => {
                                let _ = tx.send(Msg::Page(f));
                            }
                            Err(e) => {
                                let _ = tx.send(Msg::Failed(url.clone(), e.to_string()));
                            }
                        }
                    }
                });
            }
            drop(tx);

            for msg in rx {
                match msg {
                    Msg::Page(fetched) => {
                        if let Some(s) = session.as_mut() {
                            match ingest(s, &fetched) {
                                Ok(()) => stats.fetched += 1,
                                Err(e) => {
                                    stats.failed += 1;
                                    log::warn!("ingest {}: {e}", fetched.final_url);
                                }
                            }
                            let seal = s.writer.should_seal();
                            if seal {
                                if let Some(s) = session.take() {
                                    stats.pages += finish_session(s, db.as_mut())? as u64;
                                    stats.segments += 1;
                                }
                                session = Some(open_session(
                                    &layout,
                                    db.as_mut(),
                                    &args.owner,
                                    args.segment_bytes,
                                    args.level,
                                )?);
                            }
                        }
                    }
                    Msg::Skipped(url) => {
                        stats.skipped += 1;
                        log::debug!("robots skip {url}");
                    }
                    Msg::Failed(url, err) => {
                        stats.failed += 1;
                        log::debug!("fetch {url}: {err}");
                    }
                    Msg::Fatal(err) => return Err(err),
                }
            }
            Ok(())
        })?;

        if let Some(s) = session.take() {
            if s.writer.records() > 0 {
                stats.pages += finish_session(s, db.as_mut())? as u64;
                stats.segments += 1;
            }
        }
    } else {
        return Err("usage: wkbot --url <u> | --seeds <file>  [--data-root DIR]".into());
    }

    println!(
        "{}",
        serde_json::to_string_pretty(&json!({
            "worker": args.owner,
            "data_root": args.data_root.to_string_lossy(),
            "fetched": stats.fetched,
            "failed": stats.failed,
            "robots_skipped": stats.skipped,
            "segments": stats.segments,
            "pages": stats.pages,
        }))
        .unwrap()
    );
    Ok(())
}

#[derive(Default)]
struct Stats {
    fetched: u64,
    failed: u64,
    skipped: u64,
    segments: u64,
    pages: u64,
}

enum Msg {
    Page(Fetched),
    Skipped(String),
    Failed(String, String),
    Fatal(String),
}

struct Session {
    writer: WarcWriter,
    pages: Vec<PageRow>,
    seg_id: String,
}

fn open_session(
    layout: &Layout,
    db: &mut dyn MetaDb,
    owner: &str,
    segment_bytes: u64,
    level: i32,
) -> Result<Session, String> {
    let now = timeutil::now_ms();
    let seg_id = wkb_store::new_segment_id();
    let writer = WarcWriter::create(layout, now, &seg_id, segment_bytes, level)
        .map_err(|e| format!("create segment: {e}"))?;
    let row = SegmentRow {
        seg_id: seg_id.clone(),
        kind: "warc".into(),
        path: writer.path().to_string_lossy().to_string(),
        bytes: 0,
        records: 0,
        crc32: 0,
        first_at: now,
        last_at: now,
        state: "open".into(),
        owner: owner.to_string(),
    };
    db.register_open(&row)
        .map_err(|e| format!("register_open: {e}"))?;
    Ok(Session {
        writer,
        pages: Vec::new(),
        seg_id,
    })
}

fn finish_session(mut session: Session, db: &mut dyn MetaDb) -> Result<usize, String> {
    let pages = std::mem::take(&mut session.pages);
    let info = session
        .writer
        .seal()
        .map_err(|e| format!("seal segment: {e}"))?;
    publish(db, &info, &pages)?;
    Ok(pages.len())
}

fn publish(db: &mut dyn MetaDb, info: &SegmentInfo, pages: &[PageRow]) -> Result<(), String> {
    let row = SegmentRow {
        seg_id: info.seg_id.clone(),
        kind: "warc".into(),
        path: info.path.clone(),
        bytes: info.bytes,
        records: info.records,
        crc32: info.crc32,
        first_at: info.first_at,
        last_at: info.last_at,
        state: "sealed".into(),
        owner: String::new(),
    };
    db.seal(&row).map_err(|e| format!("manifest seal: {e}"))?;
    db.insert_pages(pages)
        .map_err(|e| format!("insert pages: {e}"))?;
    db.mark_committed(&info.seg_id)
        .map_err(|e| format!("commit: {e}"))?;
    log::info!(
        "committed {} ({} records, {} bytes)",
        info.seg_id,
        info.records,
        info.bytes
    );
    Ok(())
}

fn ingest(session: &mut Session, fetched: &Fetched) -> Result<(), String> {
    let now = timeutil::now_ms();
    let final_url =
        url_canon::normalize_abs(&fetched.final_url).unwrap_or_else(|| fetched.final_url.clone());
    let body_text = String::from_utf8_lossy(&fetched.body);
    let doc = extract::extract(&body_text, &final_url);
    let domain = url_canon::host_of(&final_url).unwrap_or_default();
    let content_sha = url_canon::sha256_hex(&fetched.body);

    let appended = session
        .writer
        .append_response(
            &final_url,
            fetched.status,
            &fetched.content_type,
            &fetched.body,
            now,
        )
        .map_err(|e| format!("append: {e}"))?;

    let flags = doc.flags();
    let sim = simhash::simhash64(&doc.text);
    let title = doc.title;
    let lang = doc.lang;
    let text_len = doc.ssr_text_len as u32;

    session.pages.push(PageRow {
        domain,
        url_hash: url_canon::url_hash64(&final_url),
        url: final_url,
        fetched_at: now,
        http_status: fetched.status,
        mime: fetched.content_type.clone(),
        bytes: fetched.body.len() as u32,
        content_sha,
        ref_sha: None,
        title,
        lang,
        text_len,
        simhash: sim,
        flags,
        seg_id: session.seg_id.clone(),
        seq: appended.seq,
        seg_offset: appended.offset,
        seg_len: appended.len,
    });
    Ok(())
}

fn make_db(dsn: Option<&str>) -> Result<Box<dyn MetaDb>, String> {
    // systemd passes an empty word when WKBOT_DSN is unset; that must degrade
    // to the in-memory backend instead of aborting on a bad DSN.
    let dsn = dsn.filter(|s| !s.trim().is_empty());
    match dsn {
        None => Ok(Box::new(MemoryDb::default())),
        Some(dsn) => {
            #[cfg(feature = "mysql")]
            {
                Ok(Box::new(
                    wkb_store::mysql_db::MysqlDb::connect(dsn)
                        .map_err(|e| format!("connect rpdsql: {e}"))?,
                ))
            }
            #[cfg(not(feature = "mysql"))]
            {
                let _ = dsn;
                Err("built without the mysql feature".to_string())
            }
        }
    }
}

/// `wkbot --check`: prove the mount is writable and the metadata DB answers,
/// without creating a segment or touching the crawl path.
fn run_check(layout: &Layout, db: &mut dyn MetaDb, has_dsn: bool) -> Result<(), String> {
    layout
        .ensure_dirs()
        .map_err(|e| format!("create {}: {e}", layout.root().display()))?;

    let probe = layout.root().join("warc").join(".wkbot-check.bin");
    let block = vec![0x5au8; 1024 * 1024];

    let write_started = Instant::now();
    {
        let mut f = File::create(&probe).map_err(|e| format!("create probe: {e}"))?;
        for _ in 0..4 {
            f.write_all(&block)
                .map_err(|e| format!("write probe: {e}"))?;
        }
        f.sync_data().map_err(|e| format!("sync probe: {e}"))?;
    }
    let write_ms = write_started.elapsed().as_secs_f64() * 1000.0;

    let fsync_started = Instant::now();
    {
        let f = std::fs::OpenOptions::new()
            .write(true)
            .open(&probe)
            .map_err(|e| format!("reopen probe: {e}"))?;
        f.sync_data().map_err(|e| format!("fsync probe: {e}"))?;
    }
    let fsync_ms = fsync_started.elapsed().as_secs_f64() * 1000.0;
    let _ = std::fs::remove_file(&probe);

    let ping_started = Instant::now();
    db.ping().map_err(|e| format!("rpdsql ping: {e}"))?;
    let ping_ms = ping_started.elapsed().as_secs_f64() * 1000.0;

    println!(
        "{}",
        serde_json::to_string_pretty(&json!({
            "root": layout.root().to_string_lossy(),
            "sefs": {
                "writable": true,
                "write_mbps": round2(4.0 / (write_ms / 1000.0).max(0.001)),
                "write_ms": round2(write_ms),
                "fsync_ms": round2(fsync_ms),
            },
            "db": {
                "backend": if has_dsn { "rpdsql" } else { "memory" },
                "connected": true,
                "ping_ms": round2(ping_ms),
            },
            "ok": true,
        }))
        .unwrap()
    );
    Ok(())
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn load_seeds(path: &PathBuf, limit: Option<usize>) -> Result<Vec<String>, String> {
    let file = File::open(path).map_err(|e| format!("open seeds: {e}"))?;
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for line in BufReader::new(file).lines() {
        let line = line.map_err(|e| format!("read seeds: {e}"))?;
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some(u) = url_canon::normalize_abs(line) {
            if seen.insert(u.clone()) {
                out.push(u);
            }
        }
        if let Some(l) = limit {
            if out.len() >= l {
                break;
            }
        }
    }
    Ok(out)
}

struct Args {
    data_root: PathBuf,
    url: Option<String>,
    seeds: Option<PathBuf>,
    dsn: Option<String>,
    check: bool,
    segment_bytes: u64,
    concurrency: usize,
    limit: Option<usize>,
    timeout_ms: u64,
    max_bytes: usize,
    user_agent: String,
    proxy: Option<String>,
    owner: String,
    level: i32,
    ignore_robots: bool,
}

impl Args {
    fn parse() -> Result<Self, String> {
        let mut args = Args {
            data_root: std::env::var("WKBOT_DATA_ROOT")
                .map(PathBuf::from)
                .unwrap_or_else(|_| PathBuf::from("/mnt/sefs/wkbot")),
            url: None,
            seeds: None,
            dsn: std::env::var("WKBOT_DSN").ok(),
            check: false,
            segment_bytes: 256 * 1024 * 1024,
            concurrency: std::env::var("WKBOT_CONCURRENCY")
                .ok()
                .and_then(|v| v.parse().ok())
                .unwrap_or(8),
            limit: None,
            timeout_ms: 15_000,
            max_bytes: 2 * 1024 * 1024,
            user_agent: UA.to_string(),
            proxy: std::env::var("WKBOT_PROXY").ok(),
            owner: std::env::var("HOSTNAME").unwrap_or_else(|_| "wkbot".into()),
            level: 3,
            ignore_robots: false,
        };

        let mut it = std::env::args().skip(1);
        while let Some(flag) = it.next() {
            let mut value = || -> Result<String, String> {
                it.next().ok_or_else(|| format!("missing value for {flag}"))
            };
            match flag.as_str() {
                "--url" => args.url = Some(value()?),
                "--seeds" => args.seeds = Some(PathBuf::from(value()?)),
                "--data-root" => args.data_root = PathBuf::from(value()?),
                "--dsn" => args.dsn = Some(value()?),
                "--segment-mb" => {
                    let mb: u64 = value()?.parse().map_err(|_| "bad --segment-mb")?;
                    args.segment_bytes = mb * 1024 * 1024;
                }
                "--concurrency" | "--jobs" => {
                    args.concurrency = value()?.parse().map_err(|_| "bad --concurrency")?;
                }
                "--limit" => args.limit = Some(value()?.parse().map_err(|_| "bad --limit")?),
                "--timeout-ms" => {
                    args.timeout_ms = value()?.parse().map_err(|_| "bad --timeout-ms")?
                }
                "--max-bytes" => {
                    args.max_bytes = value()?.parse().map_err(|_| "bad --max-bytes")?
                }
                "--owner" => args.owner = value()?,
                "--proxy" => args.proxy = Some(value()?),
                "--level" => args.level = value()?.parse().map_err(|_| "bad --level")?,
                "--ignore-robots" => args.ignore_robots = true,
                "--check" => args.check = true,
                "--help" | "-h" => {
                    return Err("wkbot --check | --url <u> | --seeds <file> \
                         [--data-root DIR] [--dsn DSN] [--concurrency N] [--limit N] \
                         [--segment-mb N] [--proxy URL] [--ignore-robots]"
                        .into())
                }
                other => return Err(format!("unknown flag {other}")),
            }
        }
        Ok(args)
    }
}
