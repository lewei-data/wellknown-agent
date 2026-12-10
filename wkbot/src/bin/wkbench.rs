//! SEFS/RPDSQL baseline probe (docs §16.5).
//!
//! Run this on the machine that mounts SEFS, before writing crawl logic:
//!   wkbench --dir /mnt/sefs/wkbot/bench --size-mb 256 --fsync-iters 200 --files 50000

use std::fs::{File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Instant;

use serde_json::json;
use wkb_core::timeutil;
use wkb_store::{warc, Layout, WarcWriter};

fn main() {
    if let Err(e) = run() {
        eprintln!("wkbench: {e}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), String> {
    let mut dir = PathBuf::from(".");
    let mut size_mb = 256u64;
    let mut fsync_iters = 200usize;
    let mut files = 0usize;

    let mut it = std::env::args().skip(1);
    while let Some(flag) = it.next() {
        let mut value = || it.next().ok_or_else(|| format!("missing value for {flag}"));
        match flag.as_str() {
            "--dir" => dir = PathBuf::from(value()?),
            "--size-mb" => size_mb = value()?.parse().map_err(|_| "bad --size-mb")?,
            "--fsync-iters" => fsync_iters = value()?.parse().map_err(|_| "bad --fsync-iters")?,
            "--files" => files = value()?.parse().map_err(|_| "bad --files")?,
            other => return Err(format!("unknown flag {other}")),
        }
    }
    std::fs::create_dir_all(&dir).map_err(|e| format!("create dir: {e}"))?;

    let write_mbps = seq_write(&dir, size_mb)?;
    let fsync_p99_ms = fsync_latency(&dir, fsync_iters)?;
    let readdir_ms = if files > 0 {
        Some(readdir_bench(&dir, files)?)
    } else {
        None
    };
    let recovery = warc_recovery(&dir)?;

    println!(
        "{}",
        serde_json::to_string_pretty(&json!({
            "dir": dir.to_string_lossy(),
            "seq_write_mbps": round2(write_mbps),
            "fsync_p99_ms": round2(fsync_p99_ms),
            "readdir_ms": readdir_ms.map(round2),
            "readdir_files": files,
            "warc_repair": {
                "valid_records": recovery.0,
                "dropped_bytes": recovery.1,
            }
        }))
        .unwrap()
    );
    Ok(())
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn seq_write(dir: &Path, mb: u64) -> Result<f64, String> {
    let path = dir.join("wkbench-seq.bin");
    let mut f = File::create(&path).map_err(|e| format!("create: {e}"))?;
    let block = vec![0u8; 1024 * 1024];
    let start = Instant::now();
    for i in 0..mb {
        f.write_all(&block).map_err(|e| format!("write: {e}"))?;
        if i % 4 == 3 {
            f.sync_data().map_err(|e| format!("sync: {e}"))?;
        }
    }
    f.sync_data().map_err(|e| format!("sync: {e}"))?;
    let secs = start.elapsed().as_secs_f64().max(0.001);
    let _ = std::fs::remove_file(&path);
    Ok(mb as f64 / secs)
}

fn fsync_latency(dir: &Path, iters: usize) -> Result<f64, String> {
    let path = dir.join("wkbench-fsync.bin");
    let mut f = File::create(&path).map_err(|e| format!("create: {e}"))?;
    let block = vec![0u8; 4 * 1024 * 1024];
    let mut lat = Vec::with_capacity(iters);
    for _ in 0..iters.max(1) {
        f.write_all(&block).map_err(|e| format!("write: {e}"))?;
        let t = Instant::now();
        f.sync_data().map_err(|e| format!("sync: {e}"))?;
        lat.push(t.elapsed().as_secs_f64() * 1000.0);
    }
    lat.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let idx = ((lat.len() as f64 * 0.99) as usize).min(lat.len() - 1);
    let p99 = lat[idx];
    let _ = std::fs::remove_file(&path);
    Ok(p99)
}

fn readdir_bench(dir: &Path, files: usize) -> Result<f64, String> {
    let sub = dir.join("wkbench-many");
    std::fs::create_dir_all(&sub).map_err(|e| format!("mkdir: {e}"))?;
    for i in 0..files {
        let p = sub.join(format!("f{:06}", i));
        if !p.exists() {
            File::create(&p).map_err(|e| format!("create: {e}"))?;
        }
    }
    let start = Instant::now();
    let mut count = 0usize;
    for entry in std::fs::read_dir(&sub).map_err(|e| format!("readdir: {e}"))? {
        entry.map_err(|e| format!("entry: {e}"))?;
        count += 1;
    }
    let ms = start.elapsed().as_secs_f64() * 1000.0;
    let _ = std::fs::remove_dir_all(&sub);
    if count != files {
        return Err(format!("readdir saw {} of {}", count, files));
    }
    Ok(ms)
}

/// 100 records, chop the tail, expect 99 survivors and a clean timeout-free repair.
fn warc_recovery(dir: &Path) -> Result<(u32, u64), String> {
    let layout = Layout::new(dir);
    let ms = timeutil::now_ms();
    let seg = wkb_store::new_segment_id();
    let mut w = WarcWriter::create(&layout, ms, &seg, 1 << 30, 1)
        .map_err(|e| format!("warc create: {e}"))?;
    for i in 0..100 {
        w.append_response(
            &format!("https://example.com/{i}"),
            200,
            "text/html",
            b"<html><body>x</body></html>",
            timeutil::now_ms(),
        )
        .map_err(|e| format!("warc append: {e}"))?;
    }
    let info = w.seal().map_err(|e| format!("warc seal: {e}"))?;

    let f = OpenOptions::new()
        .write(true)
        .open(&info.path)
        .map_err(|e| format!("open: {e}"))?;
    f.set_len(info.bytes - 40)
        .map_err(|e| format!("truncate: {e}"))?;
    drop(f);

    let rep = warc::repair(Path::new(&info.path), &layout.index_path(ms, &seg))
        .map_err(|e| format!("repair: {e}"))?;
    Ok((rep.valid_records, rep.dropped_bytes))
}
