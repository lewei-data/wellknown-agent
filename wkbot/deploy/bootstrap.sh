#!/usr/bin/env bash
# WellKnownBot bootstrap / preflight.
#
#   sudo bash deploy/bootstrap.sh install   # user, dirs, binary, env, systemd unit
#   sudo bash deploy/bootstrap.sh ddl       # apply sql/0001_init.sql through the MySQL client
#   sudo bash deploy/bootstrap.sh check     # SEFS write + RPDSQL round trip (wkbot --check)
#   sudo bash deploy/bootstrap.sh bench     # SEFS baseline probes (docs §16.5)
#   sudo bash deploy/bootstrap.sh all       # install + ddl + check
#
# Config comes from /etc/wkbot/wkbot.env (WKBOT_DATA_ROOT, WKBOT_DSN, WKBOT_CONCURRENCY).
# Passwords never go on the command line: the script only reads them from that file.

set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ENV_FILE=${WKBOT_ENV_FILE:-/etc/wkbot/wkbot.env}
SERVICE_USER=${WKBOT_USER:-wkbot}
DATA_ROOT=${WKBOT_DATA_ROOT:-/mnt/sefs/wkbot}

die() { echo "wkbot bootstrap: $*" >&2; exit 1; }
note() { echo "==> $*"; }

need_root() { [ "$(id -u)" -eq 0 ] || die "run as root (sudo)"; }

load_env() {
    if [ -f "$ENV_FILE" ]; then
        set -a
        # shellcheck disable=SC1090
        . "$ENV_FILE"
        set +a
    fi
    DATA_ROOT=${WKBOT_DATA_ROOT:-$DATA_ROOT}
}

# mysql://user:pass@host:port/db  (keep the password free of ':' and '@')
parse_dsn() {
    local dsn=${WKBOT_DSN:-}
    [ -n "$dsn" ] || die "WKBOT_DSN is empty; fill $ENV_FILE first"
    case "$dsn" in
        mysql://*) ;;
        *) die "only mysql:// DSNs are supported" ;;
    esac
    local rest=${dsn#mysql://}
    DB_USER=${rest%%:*}
    rest=${rest#*:}
    DB_PASS=${rest%%@*}
    rest=${rest#*@}
    local hostpart=${rest%%/*}
    DB_NAME=${rest#*/}
    DB_HOST=${hostpart%%:*}
    if [ "$DB_HOST" = "$hostpart" ]; then DB_PORT=3306; else DB_PORT=${hostpart##*:}; fi
    [ -n "$DB_USER" ] && [ -n "$DB_HOST" ] && [ -n "$DB_NAME" ] \
        || die "cannot parse WKBOT_DSN (expected mysql://user:pass@host:port/db)"
}

mysql_exec() {
    if command -v mysql >/dev/null 2>&1; then
        MYSQL_PWD=$DB_PASS mysql --protocol=TCP -h"$DB_HOST" -P"$DB_PORT" -u"$DB_USER" "$@"
    elif command -v docker >/dev/null 2>&1; then
        # host network so 127.0.0.1 / LAN addresses mean the same as on the host
        docker run --rm -i --network host -e MYSQL_PWD="$DB_PASS" mysql:8.0 \
            mysql --protocol=TCP -h"$DB_HOST" -P"$DB_PORT" -u"$DB_USER" "$@"
    else
        die "no mysql client and no docker; install mysql-client or run ddl elsewhere"
    fi
}

check_mount() {
    case "$DATA_ROOT" in
        /mnt/sefs/*)
            if command -v mountpoint >/dev/null 2>&1; then
                mountpoint -q /mnt/sefs || die "/mnt/sefs is not a mount point (SEFS not mounted?)"
            else
                grep -qs " /mnt/sefs " /proc/mounts || die "/mnt/sefs is not mounted"
            fi
            ;;
    esac
}

cmd_install() {
    need_root
    local bin_src="$ROOT_DIR/../target/release/wkbot"
    if [ -x "$bin_src" ]; then
        install -m 0755 "$bin_src" /usr/local/bin/wkbot
        note "installed /usr/local/bin/wkbot"
    elif command -v wkbot >/dev/null 2>&1; then
        note "using existing $(command -v wkbot)"
    else
        die "no wkbot binary; run 'cargo build --release' first"
    fi

    local bench_src="$ROOT_DIR/../target/release/wkbench"
    [ -x "$bench_src" ] && install -m 0755 "$bench_src" /usr/local/bin/wkbench \
        && note "installed /usr/local/bin/wkbench"

    id "$SERVICE_USER" >/dev/null 2>&1 || {
        useradd --system --home /var/lib/wkbot --shell /usr/sbin/nologin "$SERVICE_USER"
        note "created user $SERVICE_USER"
    }

    install -d -o "$SERVICE_USER" -g "$SERVICE_USER" \
        "$DATA_ROOT" "$DATA_ROOT/warc" "$DATA_ROOT/index" "$DATA_ROOT/parquet" "$DATA_ROOT/blob" \
        /var/lib/wkbot
    note "layout ready under $DATA_ROOT"

    install -d -m 0750 /etc/wkbot
    if [ ! -f "$ENV_FILE" ]; then
        install -m 0600 -o root -g "$SERVICE_USER" "$ROOT_DIR/deploy/wkbot.env.example" "$ENV_FILE"
        echo "!! edit $ENV_FILE (DSN + data root) before running check/ddl" >&2
    fi

    if [ -f "$ROOT_DIR/deploy/wkbot@.service" ]; then
        install -m 0644 "$ROOT_DIR/deploy/wkbot@.service" /etc/systemd/system/wkbot@.service
        systemctl daemon-reload
        note "systemd unit installed: wkbot@<instance>"
    fi
}

cmd_ddl() {
    need_root
    load_env
    parse_dsn
    note "applying DDL to $DB_HOST:$DB_PORT/$DB_NAME as $DB_USER"
    mysql_exec "$DB_NAME" < "$ROOT_DIR/sql/0001_init.sql"
    local tables
    tables=$(mysql_exec -N -B -e \
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$DB_NAME'")
    note "wkbot schema ready, $tables tables"
}

cmd_check() {
    load_env
    check_mount
    command -v wkbot >/dev/null 2>&1 || die "wkbot not installed; run 'install' first"
    note "checking $DATA_ROOT and RPDSQL"
    wkbot --check
}

cmd_bench() {
    load_env
    check_mount
    command -v wkbench >/dev/null 2>&1 || die "wkbench not installed (install target/release/wkbench)"
    mkdir -p "$DATA_ROOT/bench"
    wkbench --dir "$DATA_ROOT/bench" --size-mb 256 --fsync-iters 200 --files 50000
}

case "${1:-all}" in
    install) cmd_install ;;
    ddl) cmd_ddl ;;
    check) cmd_check ;;
    bench) cmd_bench ;;
    all)
        cmd_install
        if grep -q '<password>' "$ENV_FILE" 2>/dev/null; then
            note "edit $ENV_FILE first, then run: bootstrap.sh ddl && bootstrap.sh check"
        else
            cmd_ddl
            cmd_check
        fi
        ;;
    -h | --help)
        sed -n '2,14p' "$0"
        ;;
    *)
        die "unknown command: $1 (install|ddl|check|bench|all)"
        ;;
esac
