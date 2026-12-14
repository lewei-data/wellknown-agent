#!/usr/bin/env python3
"""wkjobs —— 宿主机自动化任务执行器。

为「WellKnown」Web 界面提供内置数据任务的调度与执行能力：
  * wkbot_crawl     抓取站点并写入 RPDSQL + SEFS
  * wkbot_check     抓取环境预检（SEFS 可写 / RPDSQL 可达）
  * wkindex_daily   三层指数（ADO/APO/ATO）每日流水线
  * wkindex_monthly 三层指数月报
  * wkindex_publish 把指数产物推送到站点 Git 仓库

只依赖 Python 标准库。任务定义与运行记录存 SQLite，运行日志落本地文件。
对外只暴露带 Bearer token 的 JSON HTTP 接口，供后端代理调用。
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

VERSION = "1"
BASE_DIR = Path(os.environ.get("WKJOBS_HOME", "/opt/sefs/wellknown-agent/ops/wkjobs")).resolve()
REPO_DIR = BASE_DIR.parent.parent
VAR_DIR = Path(os.environ.get("WKJOBS_VAR", str(BASE_DIR / "var")))
DB_PATH = Path(os.environ.get("WKJOBS_DB", str(VAR_DIR / "wkjobs.db")))
LOG_DIR = Path(os.environ.get("WKJOBS_LOGS", str(VAR_DIR / "logs")))
SEED_DIR = VAR_DIR / "seeds"
WORK_DIR = VAR_DIR / "work"

WKBOT_BIN = (
    os.environ.get("WKJOBS_WKBOT_BIN")
    or shutil.which("wkbot")
    or str(REPO_DIR / "wkbot" / "target" / "release" / "wkbot")
)
WKBOT_DSN = os.environ.get("WKBOT_DSN", "")
WKBOT_DATA_ROOT = os.environ.get("WKBOT_DATA_ROOT", "/mnt/sefs/wkbot")
WKBOT_PROXY = os.environ.get("WKBOT_PROXY", "")
WKINDEX_DIR = os.environ.get("WKJOBS_WKINDEX_DIR", str(REPO_DIR / "benchmark" / "index"))
WKINDEX_PYTHON = os.environ.get("WKJOBS_PYTHON", sys.executable or "/usr/bin/python3")
WKINDEX_PUBLISH = Path(os.environ.get("WKJOBS_WKINDEX_PUBLISH", str(Path(WKINDEX_DIR) / "publish")))

HOST = os.environ.get("WKJOBS_HOST", "0.0.0.0")
PORT = int(os.environ.get("WKJOBS_PORT", "9152"))
TOKEN = os.environ.get("WKJOBS_TOKEN", "").strip()

SCHEDULER_TICK = float(os.environ.get("WKJOBS_TICK", "20"))
DEFAULT_TZ = os.environ.get("WKJOBS_TZ", "Asia/Shanghai")

KINDS = ("wkbot_crawl", "wkbot_check", "wkindex_daily", "wkindex_monthly", "wkindex_publish")

DEFAULT_JOBS = [
    {
        "id": "wkbot-check",
        "name": "抓取环境预检",
        "description": "检查 SEFS 可写与 RPDSQL 连通性，失败时抓取任务不应继续。",
        "kind": "wkbot_check",
        "cron": "15 2 * * *",
        "timeout_seconds": 300,
        "config": {"data_root": WKBOT_DATA_ROOT, "dsn": ""},
    },
    {
        "id": "wkbot-crawl",
        "name": "站点抓取入库",
        "description": "按种子清单抓取站点页面，原文落 SEFS WARC，元数据写入 RPDSQL。",
        "kind": "wkbot_crawl",
        "cron": "0 3 * * *",
        "timeout_seconds": 7200,
        "config": {
            "seeds": "",
            "limit": 0,
            "concurrency": 8,
            "segment_mb": 256,
            "timeout_ms": 15000,
            "max_bytes": 2097152,
            "data_root": WKBOT_DATA_ROOT,
            "proxy": "",
            "ignore_robots": False,
            "dsn": "",
        },
    },
    {
        "id": "wkindex-daily",
        "name": "三层指数每日生成",
        "description": "每日扫描 GEO/AEO/A2A 探针并聚合 ADO/APO/ATO 三层指数与日报。",
        "kind": "wkindex_daily",
        "cron": "30 4 * * *",
        "timeout_seconds": 7200,
        "config": {
            "cohort": "cn",
            "limit": 0,
            "workers": 24,
            "timeout": 8,
            "shard": True,
            "resume": True,
            "rpdsql_dsn": "",
            "export_detail": False,
        },
    },
    {
        "id": "wkindex-monthly",
        "name": "三层指数月报",
        "description": "按月生成指数变化、退化率与异动站点报告。",
        "kind": "wkindex_monthly",
        "cron": "0 6 1 * *",
        "timeout_seconds": 3600,
        "config": {"cohort": "all", "month": ""},
    },
    {
        "id": "wkindex-publish",
        "name": "指数发布到站点仓库",
        "description": "把 publish/ 下的指数 JSON 与报告提交到站点 Git 仓库，由站点构建发布。",
        "kind": "wkindex_publish",
        "cron": "0 7 * * *",
        "timeout_seconds": 900,
        "config": {
            "repo_url": "",
            "branch": "main",
            "subdir": "data/index",
            "token_file": "",
            "ssh_key_file": "",
            "commit_message": "chore(index): 更新三层指数 {date}",
        },
    },
]

_db_lock = threading.Lock()
_db: sqlite3.Connection | None = None
_run_slots = threading.Semaphore(1)
_running: dict[str, str] = {}
_running_lock = threading.Lock()


# ---------------------------------------------------------------- 数据库


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def db() -> sqlite3.Connection:
    global _db
    if _db is None:
        VAR_DIR.mkdir(parents=True, exist_ok=True)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        SEED_DIR.mkdir(parents=True, exist_ok=True)
        WORK_DIR.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(DB_PATH, check_same_thread=False)
        _db.row_factory = sqlite3.Row
        _db.execute("PRAGMA journal_mode=WAL")
        _db.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY,
              name TEXT NOT NULL,
              description TEXT NOT NULL DEFAULT '',
              kind TEXT NOT NULL,
              enabled INTEGER NOT NULL DEFAULT 0,
              cron TEXT NOT NULL DEFAULT '',
              timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
              config TEXT NOT NULL DEFAULT '{}',
              timeout_seconds INTEGER NOT NULL DEFAULT 3600,
              next_run_at TEXT,
              last_run_at TEXT,
              last_status TEXT NOT NULL DEFAULT '',
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS runs (
              id TEXT PRIMARY KEY,
              job_id TEXT NOT NULL,
              trigger TEXT NOT NULL,
              status TEXT NOT NULL,
              started_at TEXT,
              finished_at TEXT,
              exit_code INTEGER,
              summary TEXT NOT NULL DEFAULT '',
              log_path TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_runs_job ON runs(job_id, started_at DESC);
            """
        )
        _db.commit()
        seed_jobs(_db)
    return _db


def seed_jobs(conn: sqlite3.Connection) -> None:
    for spec in DEFAULT_JOBS:
        exists = conn.execute("SELECT 1 FROM jobs WHERE id = ?", (spec["id"],)).fetchone()
        if exists:
            continue
        ts = iso(now_utc())
        conn.execute(
            "INSERT INTO jobs (id,name,description,kind,enabled,cron,timezone,config,"
            "timeout_seconds,next_run_at,last_status,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                spec["id"], spec["name"], spec["description"], spec["kind"], 0, spec["cron"],
                DEFAULT_TZ, json.dumps(spec["config"], ensure_ascii=False), spec["timeout_seconds"],
                None, "", ts, ts,
            ),
        )
    conn.commit()


def row_to_job(row: sqlite3.Row) -> dict:
    job = dict(row)
    job["enabled"] = bool(job["enabled"])
    try:
        job["config"] = json.loads(job["config"] or "{}")
    except json.JSONDecodeError:
        job["config"] = {}
    with _running_lock:
        for run_id, job_id in _running.items():
            if job_id == job["id"]:
                job["active_run_id"] = run_id
                break
        else:
            job["active_run_id"] = ""
    return job


def row_to_run(row: sqlite3.Row) -> dict:
    return dict(row)


def list_jobs() -> list[dict]:
    with _db_lock:
        rows = db().execute("SELECT * FROM jobs ORDER BY kind, id").fetchall()
    return [row_to_job(r) for r in rows]


def get_job(job_id: str) -> dict | None:
    with _db_lock:
        row = db().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return row_to_job(row) if row else None


def list_runs(job_id: str, limit: int = 20) -> list[dict]:
    with _db_lock:
        rows = db().execute(
            "SELECT * FROM runs WHERE job_id = ? ORDER BY started_at DESC LIMIT ?",
            (job_id, max(1, min(limit, 200))),
        ).fetchall()
    return [row_to_run(r) for r in rows]


def get_run(run_id: str) -> dict | None:
    with _db_lock:
        row = db().execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    return row_to_run(row) if row else None


def create_run(job: dict, trigger: str) -> dict:
    run_id = uuid.uuid4().hex
    ts = iso(now_utc())
    log_path = LOG_DIR / job["id"] / f"{run_id}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with _db_lock:
        db().execute(
            "INSERT INTO runs (id,job_id,trigger,status,started_at,summary,log_path) "
            "VALUES (?,?,?,?,?,'',?)",
            (run_id, job["id"], trigger, "queued", ts, str(log_path)),
        )
        db().commit()
    run = get_run(run_id)
    assert run is not None
    return run


def update_run(run_id: str, **fields) -> None:
    keys = ", ".join(f"{k} = ?" for k in fields)
    with _db_lock:
        db().execute(f"UPDATE runs SET {keys} WHERE id = ?", (*fields.values(), run_id))
        db().commit()


def update_job_row(job_id: str, **fields) -> None:
    fields.setdefault("updated_at", iso(now_utc()))
    keys = ", ".join(f"{k} = ?" for k in fields)
    with _db_lock:
        db().execute(f"UPDATE jobs SET {keys} WHERE id = ?", (*fields.values(), job_id))
        db().commit()


# ---------------------------------------------------------------- cron


def _parse_field(expr: str, lo: int, hi: int) -> set[int] | None:
    """解析单个 cron 字段；返回 None 表示 *（不限制）。"""
    values: set[int] = set()
    wildcard = False
    for part in expr.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            part, step_raw = part.split("/", 1)
            try:
                step = int(step_raw)
            except ValueError as exc:
                raise ValueError("cron 步长不合法") from exc
            if step <= 0:
                raise ValueError("cron 步长必须为正")
        if part == "*":
            start, end = lo, hi
            wildcard = wildcard or step == 1
        elif "-" in part:
            start_raw, end_raw = part.split("-", 1)
            start, end = int(start_raw), int(end_raw)
        else:
            start = int(part)
            end = hi if step > 1 else start
        if start < lo or end > hi or start > end:
            raise ValueError(f"cron 取值超出范围 {lo}-{hi}: {part}")
        values.update(range(start, end + 1, step))
    return None if wildcard and values == set(range(lo, hi + 1)) else values


def parse_cron(expr: str) -> dict:
    text = (expr or "").strip()
    aliases = {
        "@hourly": "0 * * * *",
        "@daily": "0 0 * * *",
        "@midnight": "0 0 * * *",
        "@weekly": "0 0 * * 0",
        "@monthly": "0 0 1 * *",
        "@yearly": "0 0 1 1 *",
        "@annually": "0 0 1 1 *",
    }
    text = aliases.get(text, text)
    parts = text.split()
    if len(parts) != 5:
        raise ValueError("cron 需要 5 个字段（分 时 日 月 周）")
    return {
        "minute": _parse_field(parts[0], 0, 59),
        "hour": _parse_field(parts[1], 0, 23),
        "dom": _parse_field(parts[2], 1, 31),
        "month": _parse_field(parts[3], 1, 12),
        "dow": _parse_field(parts[4], 0, 6),
    }


def cron_matches(spec: dict, moment: datetime) -> bool:
    if spec["minute"] is not None and moment.minute not in spec["minute"]:
        return False
    if spec["hour"] is not None and moment.hour not in spec["hour"]:
        return False
    if spec["month"] is not None and moment.month not in spec["month"]:
        return False
    dow = (moment.weekday() + 1) % 7  # Python: 周一=0；cron: 周日=0
    dom_ok = spec["dom"] is None or moment.day in spec["dom"]
    dow_ok = spec["dow"] is None or dow in spec["dow"]
    if spec["dom"] is None and spec["dow"] is None:
        return True
    if spec["dom"] is None:
        return dow_ok
    if spec["dow"] is None:
        return dom_ok
    return dom_ok or dow_ok


def next_run(expr: str, tz_name: str, after: datetime | None = None) -> datetime:
    spec = parse_cron(expr)
    try:
        tz = ZoneInfo(tz_name or DEFAULT_TZ)
    except Exception as exc:  # noqa: BLE001 - 时区名来自配置
        raise ValueError(f"未知时区 {tz_name}") from exc
    start = (after or now_utc()).astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    moment = start
    for _ in range(60 * 24 * 400):
        if cron_matches(spec, moment):
            return moment.astimezone(timezone.utc)
        moment += timedelta(minutes=1)
    raise ValueError("cron 在 400 天内没有可执行时间")


# ---------------------------------------------------------------- 执行


def _log(writer, message: str) -> None:
    writer.write(message.rstrip("\n") + "\n")
    writer.flush()


def build_wkbot_args(job: dict, seeds_path: Path | None) -> list[str]:
    cfg = job["config"]
    args = [WKBOT_BIN]
    if job["kind"] == "wkbot_check":
        args.append("--check")
    else:
        if not seeds_path:
            raise ValueError("抓取任务缺少种子清单（seeds 为空）")
        args += ["--seeds", str(seeds_path)]
    args += ["--data-root", str(cfg.get("data_root") or WKBOT_DATA_ROOT)]
    if cfg.get("dsn"):
        args += ["--dsn", str(cfg["dsn"])]
    if job["kind"] == "wkbot_crawl":
        args += ["--concurrency", str(int(cfg.get("concurrency") or 8))]
        if int(cfg.get("limit") or 0) > 0:
            args += ["--limit", str(int(cfg["limit"]))]
        args += ["--segment-mb", str(int(cfg.get("segment_mb") or 256))]
        args += ["--timeout-ms", str(int(cfg.get("timeout_ms") or 15000))]
        args += ["--max-bytes", str(int(cfg.get("max_bytes") or 2097152))]
        if cfg.get("proxy") or WKBOT_PROXY:
            args += ["--proxy", str(cfg.get("proxy") or WKBOT_PROXY)]
        if cfg.get("ignore_robots"):
            args.append("--ignore-robots")
    return args


def build_wkindex_args(job: dict) -> list[str]:
    cfg = job["config"]
    command = "pipeline" if job["kind"] == "wkindex_daily" else "monthly"
    args = [WKINDEX_PYTHON, "-m", "wkindex", command, "--cohort", str(cfg.get("cohort") or "cn")]
    if job["kind"] == "wkindex_daily":
        if int(cfg.get("limit") or 0) > 0:
            args += ["--limit", str(int(cfg["limit"]))]
        args += ["--workers", str(int(cfg.get("workers") or 24))]
        args += ["--timeout", str(float(cfg.get("timeout") or 8))]
        if cfg.get("shard"):
            args.append("--shard")
        if cfg.get("resume"):
            args.append("--resume")
    elif cfg.get("month"):
        args += ["--month", str(cfg["month"])]
    return args


def wkindex_commands(job: dict) -> list[list[str]]:
    """指数任务的命令序列：日报先幂等导入站点基准清单，再跑流水线，最后可选导出 RPDSQL。"""
    commands: list[list[str]] = []
    if job["kind"] == "wkindex_daily":
        commands.append([WKINDEX_PYTHON, "-m", "wkindex", "seed"])
    commands.append(build_wkindex_args(job))
    if job["kind"] == "wkindex_daily" and job["config"].get("rpdsql_dsn"):
        commands.append(build_export_args(job))
    return commands


def build_export_args(job: dict) -> list[str]:
    parsed = urllib.parse.urlparse(str(job["config"]["rpdsql_dsn"]))
    if parsed.scheme not in ("mysql", "rpdsql"):
        raise ValueError("rpdsql_dsn 需要 mysql://user:password@host:port/database 形式")
    args = [
        WKINDEX_PYTHON, str(Path(WKINDEX_DIR) / "tools" / "export_rpdsql.py"),
        "--host", parsed.hostname or "127.0.0.1",
        "--port", str(parsed.port or 3306),
        "-u", urllib.parse.unquote(parsed.username or ""),
        "-p", urllib.parse.unquote(parsed.password or ""),
        "--database", (parsed.path or "/wkbot").lstrip("/") or "wkbot",
    ]
    if job["config"].get("export_detail"):
        args.append("--with-detail")
    return args


def write_seeds(job: dict) -> Path:
    raw = str(job["config"].get("seeds") or "")
    seeds = [line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not seeds:
        raise ValueError("请先在任务配置里填写种子清单（每行一个站点 URL）")
    path = SEED_DIR / f"{job['id']}.txt"
    path.write_text("\n".join(seeds) + "\n", encoding="utf-8")
    return path


def publish(job: dict, writer) -> int:
    cfg = job["config"]
    repo_url = str(cfg.get("repo_url") or "").strip()
    if not repo_url:
        _log(writer, "发布仓库（repo_url）未配置，无法发布")
        return 2
    branch = str(cfg.get("branch") or "main")
    subdir = str(cfg.get("subdir") or ".").strip("/")
    if subdir in ("", "."):
        subdir = ""
    if not WKINDEX_PUBLISH.exists():
        _log(writer, f"指数产物目录不存在：{WKINDEX_PUBLISH}")
        return 3

    env = dict(os.environ)
    token = ""
    token_file = str(cfg.get("token_file") or "").strip()
    if token_file and Path(token_file).exists():
        token = Path(token_file).read_text(encoding="utf-8").strip()
    if token and "://" in repo_url and "@" not in repo_url.split("://", 1)[1]:
        scheme, rest = repo_url.split("://", 1)
        repo_url = f"{scheme}://x-access-token:{urllib.parse.quote(token)}@{rest}"
    ssh_key = str(cfg.get("ssh_key_file") or "").strip()
    if ssh_key:
        env["GIT_SSH_COMMAND"] = f"ssh -i {ssh_key} -o StrictHostKeyChecking=no"

    work = WORK_DIR / f"publish-{job['id']}"
    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        _log(writer, "$ git " + " ".join(args))
        proc = subprocess.run(["git", *args], cwd=str(work), env=env, capture_output=True, text=True)
        if proc.stdout:
            _log(writer, proc.stdout.strip())
        if proc.stderr:
            _log(writer, proc.stderr.strip())
        if check and proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} 失败（{proc.returncode}）")
        return proc

    if not (work / ".git").exists():
        work.parent.mkdir(parents=True, exist_ok=True)
        if work.exists():
            shutil.rmtree(work)
        _log(writer, "$ git clone --depth 1 --branch %s <repo>" % branch)
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", "--branch", branch, repo_url, str(work)],
            env=env, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            _log(writer, (proc.stdout + proc.stderr).strip())
            raise RuntimeError("git clone 失败，请检查仓库地址与凭据")
    else:
        git("fetch", "--depth", "1", "origin", branch)
        git("reset", "--hard", f"origin/{branch}")

    dest = work / subdir if subdir else work
    dest.mkdir(parents=True, exist_ok=True)
    copied = 0
    for rel in ("index_latest.json",):
        src = WKINDEX_PUBLISH / rel
        if src.exists():
            shutil.copy2(src, dest / rel)
            copied += 1
    for folder in ("daily", "monthly"):
        src_dir = WKINDEX_PUBLISH / folder
        if src_dir.is_dir():
            (dest / folder).mkdir(parents=True, exist_ok=True)
            for item in src_dir.glob("*.md"):
                shutil.copy2(item, dest / folder / item.name)
                copied += 1
    if copied == 0:
        _log(writer, "没有任何可发布的指数产物，跳过提交")
        return 4

    git("add", "-A")
    status = git("status", "--porcelain", check=False)
    if not status.stdout.strip():
        _log(writer, "仓库已是最新，无变更")
        return 0
    message = str(cfg.get("commit_message") or "chore(index): 更新三层指数 {date}")
    message = message.replace("{date}", datetime.now().strftime("%Y-%m-%d"))
    git("-c", "user.name=wkjobs", "-c", "user.email=wkjobs@dotwellknown.io", "commit", "-m", message)
    git("push", "origin", f"HEAD:{branch}")
    _log(writer, f"已发布 {copied} 个文件到 {branch}:{subdir or '/'}")
    return 0


def _safe_argv(argv: list[str]) -> list[str]:
    """日志里隐去密码类参数，避免凭据落进运行日志。"""
    safe = list(argv)
    for index, item in enumerate(safe[:-1]):
        if item in ("-p", "--password", "--dsn"):
            safe[index + 1] = "***"
    return safe


def execute(job: dict, run: dict) -> None:
    log_path = Path(run["log_path"])
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    status, exit_code, summary = "failed", None, ""
    with _running_lock:
        _running[run["id"]] = job["id"]
    update_run(run["id"], status="running", started_at=iso(now_utc()))
    try:
        with log_path.open("w", encoding="utf-8") as writer:
            _log(writer, f"# {job['name']} ({job['kind']}) {iso(now_utc())}")
            if job["kind"] == "wkindex_publish":
                exit_code = publish(job, writer)
                status = "succeeded" if exit_code == 0 else "failed"
                summary = "指数产物已发布" if exit_code == 0 else f"发布失败（{exit_code}）"
            else:
                if job["kind"].startswith("wkbot"):
                    if not Path(WKBOT_BIN).exists():
                        raise RuntimeError(f"wkbot 二进制不存在：{WKBOT_BIN}")
                    if not (str(job["config"].get("dsn") or "").strip() or WKBOT_DSN.strip()):
                        raise RuntimeError(
                            "未配置 RPDSQL 连接串：请填写任务配置的 dsn，"
                            "或设置 WKJOBS 的 WKBOT_DSN"
                        )
                    seeds = write_seeds(job) if job["kind"] == "wkbot_crawl" else None
                    commands = [build_wkbot_args(job, seeds)]
                    cwd = str(REPO_DIR)
                else:
                    commands = wkindex_commands(job)
                    cwd = str(WKINDEX_DIR)
                env = dict(os.environ)
                if WKBOT_DSN:
                    env.setdefault("WKBOT_DSN", WKBOT_DSN)
                if job["config"].get("dsn"):
                    env["WKBOT_DSN"] = str(job["config"]["dsn"])
                output = ""
                remaining = max(30, int(job["timeout_seconds"] or 3600))
                for argv in commands:
                    _log(writer, "$ " + " ".join(_safe_argv(argv)))
                    proc = subprocess.run(
                        argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, timeout=remaining,
                    )
                    exit_code = proc.returncode
                    output += proc.stdout or ""
                    writer.write(proc.stdout or "")
                    writer.flush()
                    if exit_code != 0:
                        break
                status = "succeeded" if exit_code == 0 else "failed"
                summary = summarize_output(job, output)
    except subprocess.TimeoutExpired:
        status, summary = "timeout", f"执行超过 {job['timeout_seconds']} 秒"
    except Exception as exc:  # noqa: BLE001 - 任务失败原因要落到运行记录
        status, summary = "failed", str(exc)
        try:
            with log_path.open("a", encoding="utf-8") as writer:
                _log(writer, f"!! {exc}")
                writer.write(traceback.format_exc())
        except OSError:
            pass
    finally:
        with _running_lock:
            _running.pop(run["id"], None)
        _run_slots.release()

    finished = iso(now_utc())
    update_run(run["id"], status=status, finished_at=finished, exit_code=exit_code, summary=summary)
    fields = {"last_run_at": finished, "last_status": status}
    nxt = None
    try:
        nxt = iso(next_run(job["cron"], job["timezone"])) if job["cron"] and job["enabled"] else None
    except ValueError:
        nxt = None
    fields["next_run_at"] = nxt
    update_job_row(job["id"], **fields)


def _last_json_object(text: str) -> dict | None:
    """取输出末尾的完整 JSON 对象。

    wkbot 用 pretty JSON 打印统计，且 stderr 日志先于 stdout 到达；按行判断
    会永远匹配不到。这里从前往后找“一直消费到结尾”的对象，避免误取
    `"db": {...}` 这类内层对象。
    """
    tail = text.rstrip()
    if len(tail) > 65536:
        tail = tail[-65536:]
    decoder = json.JSONDecoder()
    for index, char in enumerate(tail):
        if char != "{":
            continue
        try:
            value, end = decoder.raw_decode(tail, index)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and not tail[end:].strip():
            return value
    return None


def summarize_output(job: dict, output: str) -> str:
    text = (output or "").strip()
    if not text:
        return "（无输出）"
    data = _last_json_object(text)
    if data is not None:
        if job["kind"] == "wkbot_check":
            db = data.get("db") or {}
            sefs = data.get("sefs") or {}
            parts = []
            if "writable" in sefs:
                parts.append(f"SEFS writable={sefs.get('writable')}")
            if "write_ms" in sefs:
                parts.append(f"write={sefs.get('write_ms')}ms")
            if db:
                parts.append(f"RPDSQL={db.get('backend')}")
                parts.append(f"connected={db.get('connected')}")
            if "ok" in data:
                parts.append(f"ok={data.get('ok')}")
            return "  ".join(parts) or text[-400:]
        if job["kind"].startswith("wkbot"):
            keys = ("fetched", "failed", "robots_skipped", "segments", "pages")
            return "  ".join(f"{k}={data[k]}" for k in keys if k in data) or text[-400:]
        return "  ".join(f"{k}={v}" for k, v in list(data.items())[:8])[:400]
    return text[-400:]


def trigger(job: dict, trigger_kind: str) -> dict:
    run = create_run(job, trigger_kind)
    _run_slots.acquire()
    try:
        threading.Thread(target=execute, args=(job, run), daemon=True).start()
    except Exception:
        _run_slots.release()
        raise
    if trigger_kind == "schedule":
        try:
            update_job_row(job["id"], next_run_at=iso(next_run(job["cron"], job["timezone"])))
        except ValueError:
            pass
    return run


def scheduler_loop(stop: threading.Event) -> None:
    while not stop.wait(SCHEDULER_TICK):
        try:
            now = now_utc()
            for job in list_jobs():
                if not job["enabled"] or job.get("active_run_id"):
                    continue
                due = parse_iso(job.get("next_run_at"))
                if due is None:
                    if job["cron"]:
                        update_job_row(job["id"], next_run_at=iso(next_run(job["cron"], job["timezone"])))
                    continue
                if due <= now and _run_slots.acquire(blocking=False):
                    _run_slots.release()
                    trigger(job, "schedule")
        except Exception:  # noqa: BLE001 - 调度线程不能退出
            traceback.print_exc()


# ---------------------------------------------------------------- HTTP


def json_response(handler: BaseHTTPRequestHandler, payload, status: int = 200) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def error_response(handler: BaseHTTPRequestHandler, status: int, message: str) -> None:
    json_response(handler, {"error": message}, status)


def authorized(handler: BaseHTTPRequestHandler) -> bool:
    if not TOKEN:
        return False
    header = handler.headers.get("Authorization", "")
    supplied = header[7:].strip() if header.lower().startswith("bearer ") else handler.headers.get("X-WKJobs-Token", "")
    return supplied == TOKEN


def update_job(job_id: str, payload: dict) -> dict:
    job = get_job(job_id)
    if job is None:
        raise KeyError(job_id)
    fields: dict = {}
    if "name" in payload:
        name = str(payload["name"]).strip()
        if not name:
            raise ValueError("任务名称不能为空")
        fields["name"] = name
    if "description" in payload:
        fields["description"] = str(payload["description"])
    if "cron" in payload:
        cron = str(payload["cron"]).strip()
        if cron:
            parse_cron(cron)
            fields["cron"] = cron
            timezone_name = str(payload.get("timezone") or job["timezone"] or DEFAULT_TZ)
            fields["next_run_at"] = iso(next_run(cron, timezone_name))
        else:
            fields["cron"] = ""
            fields["next_run_at"] = None
    if "timezone" in payload:
        tz_name = str(payload["timezone"]).strip() or DEFAULT_TZ
        ZoneInfo(tz_name)
        fields["timezone"] = tz_name
    if "config" in payload:
        if not isinstance(payload["config"], dict):
            raise ValueError("config 必须是对象")
        merged = {**job["config"], **payload["config"]}
        fields["config"] = json.dumps(merged, ensure_ascii=False)
    if "timeout_seconds" in payload:
        fields["timeout_seconds"] = max(30, int(payload["timeout_seconds"]))
    if "enabled" in payload:
        enabled = bool(payload["enabled"])
        fields["enabled"] = 1 if enabled else 0
        if enabled and not job["cron"] and "cron" not in fields:
            raise ValueError("启用定时任务前请先填写 cron 表达式")
        if enabled:
            cron = fields.get("cron", job["cron"])
            tz_name = fields.get("timezone", job["timezone"])
            if parse_iso(fields.get("next_run_at", job.get("next_run_at"))) is None:
                fields["next_run_at"] = iso(next_run(cron, tz_name))
        else:
            fields["next_run_at"] = None
    if not fields:
        return job
    update_job_row(job_id, **fields)
    fresh = get_job(job_id)
    assert fresh is not None
    return fresh


class Handler(BaseHTTPRequestHandler):
    server_version = "wkjobs/" + VERSION

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - 覆盖父类签名
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _path(self) -> list[str]:
        return [p for p in urllib.parse.urlparse(self.path).path.split("/") if p]

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        try:
            parts = self._path()
            if parts == ["health"]:
                return json_response(self, {"ok": True, "version": VERSION, "token_configured": bool(TOKEN)})
            if not authorized(self):
                return error_response(self, 401, "unauthorized")
            if parts == ["v1", "jobs"]:
                return json_response(self, list_jobs())
            if len(parts) == 3 and parts[:2] == ["v1", "jobs"]:
                job = get_job(parts[2])
                return json_response(self, job) if job else error_response(self, 404, "任务不存在")
            if len(parts) == 4 and parts[:2] == ["v1", "jobs"] and parts[3] == "runs":
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                limit = int((query.get("limit") or ["20"])[0])
                return json_response(self, list_runs(parts[2], limit))
            if len(parts) == 3 and parts[:2] == ["v1", "runs"]:
                run = get_run(parts[2])
                if not run:
                    return error_response(self, 404, "运行记录不存在")
                query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                tail = max(0, min(int((query.get("tail") or ["200"])[0]), 2000))
                if tail:
                    try:
                        lines = Path(run["log_path"]).read_text(encoding="utf-8", errors="replace").splitlines()
                        run["log_tail"] = "\n".join(lines[-tail:])
                    except OSError:
                        run["log_tail"] = ""
                return json_response(self, run)
            return error_response(self, 404, "not found")
        except Exception as exc:  # noqa: BLE001 - 统一返回 500
            traceback.print_exc()
            return error_response(self, 500, str(exc))

    def do_PUT(self) -> None:  # noqa: N802
        try:
            if not authorized(self):
                return error_response(self, 401, "unauthorized")
            parts = self._path()
            if len(parts) != 3 or parts[:2] != ["v1", "jobs"]:
                return error_response(self, 404, "not found")
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            try:
                job = update_job(parts[2], payload)
            except KeyError:
                return error_response(self, 404, "任务不存在")
            except ValueError as exc:
                return error_response(self, 400, str(exc))
            return json_response(self, job)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return error_response(self, 500, str(exc))

    def do_POST(self) -> None:  # noqa: N802
        try:
            if not authorized(self):
                return error_response(self, 401, "unauthorized")
            parts = self._path()
            if len(parts) == 4 and parts[:2] == ["v1", "jobs"] and parts[3] == "run":
                job = get_job(parts[2])
                if not job:
                    return error_response(self, 404, "任务不存在")
                if job.get("active_run_id"):
                    return error_response(self, 409, "该任务正在运行")
                run = trigger(job, "manual")
                return json_response(self, run, 202)
            return error_response(self, 404, "not found")
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return error_response(self, 500, str(exc))


def main() -> int:
    if not TOKEN:
        sys.stderr.write("WKJOBS_TOKEN 未设置，拒绝启动\n")
        return 2
    db()
    stop = threading.Event()
    threading.Thread(target=scheduler_loop, args=(stop,), daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    sys.stderr.write(f"wkjobs v{VERSION} listening on {HOST}:{PORT}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
