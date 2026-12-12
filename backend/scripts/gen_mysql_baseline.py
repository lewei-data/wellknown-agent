#!/usr/bin/env python3
"""把 Postgres schema dump 机械转译成 MySQL/RPDSQL 基线 DDL。

用法：
    pg_dump -U <user> -d <db> --schema-only --no-owner --no-privileges > /tmp/pg_schema.sql
    python3 scripts/gen_mysql_baseline.py /tmp/pg_schema.sql

输出 migrations/mysql/000000_init.up.sql / .down.sql，并把无法等价表达的构造
写入 /tmp/mysql_untranslated.txt（人工在 README 的「未移植清单」里登记）。

转译规则：
- character varying(n) -> VARCHAR(n)；text -> LONGTEXT；jsonb/json -> JSON
- timestamp with/without time zone -> DATETIME(6)，now()/CURRENT_TIMESTAMP -> CURRENT_TIMESTAMP(6)
- boolean -> TINYINT(1)，true/false -> 1/0
- bytea / halfvec / vector(n) -> LONGBLOB
- nextval(...) 默认值 -> AUTO_INCREMENT（必须落在主键或唯一键上）
- uuid_generate_v4() 默认值 -> 去掉默认值（ID 由应用层生成）
- 部分唯一索引（WHERE deleted_at IS NULL 等）-> 生成列 _gN + (原列..., _gN) 唯一键，
  这样「软删后可重建同名记录」的语义与 Postgres 保持一致
- 非唯一部分索引 -> 丢掉 WHERE，保留整列索引
- GIN / HNSW / BM25 / 函数索引 / text_pattern_ops -> 跳过（登记到 README）
- CHECK 约束、触发器、扩展 -> 跳过（登记到 README）
"""
import os
import re
import sys

SRC = sys.argv[1] if len(sys.argv) > 1 else "/tmp/pg_schema.sql"
_MYSQL_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "migrations", "mysql"))
OUT_UP = os.path.join(_MYSQL_DIR, "000000_init.up.sql")
OUT_DOWN = os.path.join(_MYSQL_DIR, "000000_init.down.sql")
OUT_NOTES = "/tmp/mysql_untranslated.txt"

def safe_name(name: str) -> str:
    """RPDSQL 不接受反引号包裹的索引/约束名；索引名只用字母数字下划线，直接裸写。"""
    n = re.sub(r"[^0-9A-Za-z_]", "_", name)[:60]
    if not re.match(r"^[A-Za-z_]", n):
        n = "i_" + n
    return n


sql = open(SRC, encoding="utf-8").read()

# ---------------------------------------------------------------- 拆分表定义
table_blocks = {}
for m in re.finditer(r"CREATE TABLE public\.(\w+) \((.*?)\n\);", sql, re.S):
    table_blocks[m.group(1)] = m.group(2)

# ------------------------------------------------------- 收集索引与约束语句
pk = {}          # table -> [cols]
uniques = {}     # table -> [(name, cols)]
indexes = []     # (table, name, unique, using, cols, predicate, raw)
fks = []         # MySQL-ready ALTER ... FOREIGN KEY
seq_defaults = {}  # table -> {col} 通过 ALTER COLUMN SET DEFAULT nextval 指定的自增列
skipped = []
guards = {}      # table -> [(guard_col, predicate_expr)] for partial unique

for m in re.finditer(r"ALTER TABLE ONLY public\.(\w+)\s+ADD CONSTRAINT (\w+) PRIMARY KEY \(([^)]*)\);", sql):
    pk[m.group(1)] = [c.strip() for c in m.group(3).split(",")]

for m in re.finditer(r"ALTER TABLE ONLY public\.(\w+)\s+ADD CONSTRAINT (\w+) UNIQUE \(([^)]*)\);", sql):
    uniques.setdefault(m.group(1), []).append((m.group(2), [c.strip() for c in m.group(3).split(",")]))

for m in re.finditer(r"ALTER TABLE ONLY public\.(\w+)\s+ADD CONSTRAINT (\w+) FOREIGN KEY \(([^)]*)\) REFERENCES public\.(\w+)\(([^)]*)\)([^;]*);", sql):
    fks.append(
        "ALTER TABLE `%s` ADD CONSTRAINT %s FOREIGN KEY (%s) REFERENCES `%s`(%s)%s;"
        % (
            m.group(1),
            m.group(2)[:64] if re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$", m.group(2)) else safe_name(m.group(2)),
            ", ".join("`%s`" % c.strip() for c in m.group(3).split(",")),
            m.group(4),
            ", ".join("`%s`" % c.strip() for c in m.group(5).split(",")),
            m.group(6),
        )
    )

for m in re.finditer(r"ALTER TABLE ONLY public\.(\w+)\s+ALTER COLUMN (\w+) SET DEFAULT nextval", sql):
    seq_defaults.setdefault(m.group(1), set()).add(m.group(2))

for line in sql.splitlines():
    s = line.strip()
    m = re.match(r"CREATE (UNIQUE )?INDEX (\w+) ON public\.(\w+) USING (\w+) \((.*?)\)( WHERE (.*))?;$", s)
    if m:
        indexes.append((m.group(3), m.group(2), bool(m.group(1)), m.group(4), m.group(5), m.group(7), s))

def safe_name(name: str) -> str:
    """RPDSQL 不接受反引号包裹的索引/约束名；索引名只用字母数字下划线，直接裸写。"""
    n = re.sub(r"[^0-9A-Za-z_]", "_", name)[:60]
    if not re.match(r"^[A-Za-z_]", n):
        n = "i_" + n
    return n


TYPE_MAP = [
    (r"^character varying\((\d+)\)$", "VARCHAR({})"),
    (r"^character varying$", "VARCHAR(255)"),
    (r"^text$", "LONGTEXT"),
    (r"^jsonb$", "JSON"),
    (r"^json$", "JSON"),
    (r"^double precision$", "DOUBLE"),
    (r"^timestamp with time zone$", "DATETIME(6)"),
    (r"^timestamp without time zone$", "DATETIME(6)"),
    (r"^timestamp$", "DATETIME(6)"),
    (r"^public\.halfvec$", "LONGBLOB"),
    (r"^public\.vector\((\d+)\)$", "LONGBLOB"),
    (r"^bytea$", "LONGBLOB"),
    (r"^uuid$", "CHAR(36)"),
    (r"^boolean$", "TINYINT(1)"),
    (r"^integer$", "INT"),
    (r"^bigint$", "BIGINT"),
    (r"^smallint$", "SMALLINT"),
    (r"^date$", "DATE"),
    (r"^time without time zone$", "TIME"),
]


def map_type(t: str) -> str:
    for pat, rep in TYPE_MAP:
        m = re.match(pat, t)
        if m:
            return rep.format(*m.groups()) if "{}" in rep else rep
    if t.startswith("numeric"):
        return "DECIMAL" + t[len("numeric"):]
    return ""


def strip_casts(expr: str) -> str:
    expr = re.sub(r"::text\[\]", "", expr)
    expr = re.sub(r"::(text|character varying|jsonb|json|regclass|bigint|boolean|integer|uuid)", "", expr)
    expr = re.sub(r"\bpublic\.", "", expr)
    expr = re.sub(r"\((\w+)\)\s*=", r"\1 =", expr)
    expr = re.sub(r"\((\w+)\)\s*<>", r"\1 <>", expr)
    return expr.strip()


def translate_predicate(pred: str) -> str:
    """把 PG 的部分索引谓词翻成 MySQL 可用的布尔表达式。"""
    e = pred
    e = re.sub(
        r"\(?\(?([\w\.]+)\)?\)?\s*=\s*ANY\s*\(\(ARRAY\[(.*?)\]\)(?:::)?\w*\[\]?\)",
        lambda m: "%s IN (%s)" % (m.group(1), m.group(2)),
        e,
        flags=re.S,
    )
    e = strip_casts(e)
    e = re.sub(r"'::\w+", "'", e)
    return e


def guard_for(table, idxname, pred):
    expr = translate_predicate(pred)
    if expr is None:
        return None
    gname = "_g%d" % (len(guards.get(table, [])) + 1)
    guards.setdefault(table, []).append((gname, expr))
    return gname


# ------------------------------------------------------------ 生成建表语句
def split_top_level(body: str):
    parts, depth, cur, in_q = [], 0, "", False
    for ch in body:
        if ch == "'":
            in_q = not in_q
        if not in_q:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append(cur.strip("\n "))
                cur = ""
                continue
        cur += ch
    if cur.strip():
        parts.append(cur.strip("\n "))
    return parts


def emit_column(line: str):
    line = line.strip().rstrip(",")
    if not line:
        return None
    if line.startswith("CONSTRAINT"):
        skipped.append("CHECK/UNKNOWN constraint: " + line[:120])
        return None
    m = re.match(r'^"?([A-Za-z_0-9]+)"?\s+(.+)$', line, re.S)
    if not m:
        skipped.append("column parse failed: " + line[:120])
        return None
    name, rest = m.group(1), m.group(2)

    nullable = True
    if re.search(r"\sNOT NULL$", rest) or re.search(r"\sNOT NULL\s", rest):
        nullable = False
    rest = re.sub(r"\s+NOT NULL", "", rest)
    rest = re.sub(r"\s+NULL\s*$", "", rest)

    default = None
    dm = re.search(r"\s+DEFAULT\s+(.+)$", rest, re.S)
    if dm:
        default = dm.group(1).strip()
        rest = rest[: dm.start()].strip()

    pgtype = rest.strip()
    mytype = map_type(pgtype)
    if not mytype:
        skipped.append(f"{name}: unsupported type {pgtype}")
        mytype = "LONGTEXT"
        nullable = True

    auto_inc = False
    if default and default.startswith("nextval("):
        auto_inc = True
        default = None
    if default and "uuid_generate_v4" in default:
        default = None

    # 默认值转译
    mydefault = None
    if default is not None:
        d = default.strip()
        d = re.sub(r"::[a-zA-Z ]+(\(\d+\))?", "", d)
        d = re.sub(r"\bpublic\.", "", d)
        d = d.strip()
        low = d.lower()
        if low in ("now()", "current_timestamp"):
            mydefault = "CURRENT_TIMESTAMP(6)"
        elif low == "true":
            mydefault = "1"
        elif low == "false":
            mydefault = "0"
        elif re.match(r"^'.*'$", d, re.S):
            inner = d[1:-1]
            if mytype in ("LONGTEXT", "JSON", "LONGBLOB", "TEXT"):
                mydefault = None  # MySQL 8.0.13 之前 TEXT/JSON 不支持字面量默认值
            elif re.match(r"^-?\d+(\.\d+)?$", inner) and not mytype.startswith(("VARCHAR", "CHAR")):
                mydefault = inner  # 数值列去掉引号
            else:
                mydefault = d
        elif re.match(r"^-?\d+(\.\d+)?$", d):
            mydefault = d
        elif d.upper() == "NULL":
            mydefault = None
        else:
            mydefault = None
            skipped.append(f"{name}: dropped default {d[:80]}")

    bits = [f"  `{name}` {mytype}"]
    if not nullable:
        bits.append("NOT NULL")
    if mydefault is not None:
        bits.append("DEFAULT " + mydefault)
    if auto_inc:
        bits.append("AUTO_INCREMENT")
    return " ".join(bits), name, auto_inc


tables = {}
for tname, body in table_blocks.items():
    cols = []
    auto_cols = []
    for part in split_top_level(body):
        out = emit_column(part)
        if out:
            cols.append(out[0])
            if out[2]:
                auto_cols.append(out[1])
    # ALTER COLUMN ... SET DEFAULT nextval(...) 形式的自增列
    for ac in seq_defaults.get(tname, ()):
        pref = "  `%s` " % ac
        cols = [c + " AUTO_INCREMENT" if c.startswith(pref) and "AUTO_INCREMENT" not in c else c for c in cols]
        if ac not in auto_cols:
            auto_cols.append(ac)
    tables[tname] = {"cols": cols, "auto": auto_cols}

# 先处理唯一/普通索引，决定需要哪些 guard 列
extra_index_sql = []
for table, name, uniq, using, cols, pred, raw in indexes:
    if table not in tables:
        skipped.append("index on unknown table: " + raw[:120])
        continue
    if using in ("hnsw", "ivfflat", "bm25", "gin"):
        skipped.append("skipped non-btree index: " + raw[:160])
        continue
    clean_cols = [re.sub(r"\s+(DESC|ASC)$", "", c.replace("public.", "").strip()) for c in cols.split(",")]
    if any(c.startswith("(") or "text_pattern_ops" in c or "->>" in c for c in clean_cols):
        skipped.append("skipped expression index: " + raw[:160])
        continue
    col_list = ", ".join("`%s`" % c for c in clean_cols)
    if uniq and pred:
        g = guard_for(table, name, pred)
        tables[table].setdefault("guards", []).append((g, translate_predicate(pred)))
        col_list = col_list + f", `{g}`"
    # 非唯一部分索引：丢掉 WHERE，保留整列索引（语义不变，只是更大）
    if uniq:
        extra_index_sql.append(
            "CREATE UNIQUE INDEX %s ON `%s` (%s);" % (safe_name(name), table, col_list)
        )
    else:
        extra_index_sql.append(f"ALTER TABLE `{table}` ADD KEY {safe_name(name)} ({col_list});")

# 主键与唯一约束
for table, cols in pk.items():
    if table in tables:
        tables[table]["pk"] = cols
for table, uniq_list in uniques.items():
    if table in tables:
        for name, cols in uniq_list:
            tables[table].setdefault("uniques", []).append((name, cols))

# AUTO_INCREMENT 必须有键：没有主键覆盖时，建表阶段先补一个普通索引
for table, info in tables.items():
    for ac in info["auto"]:
        covered = ac in info.get("pk", [])
        if not covered:
            info.setdefault("inline_keys", []).append((f"ix_{table}_{ac}"[:60], [ac]))
            if not any(ac in c for _, c in info.get("uniques", [])):
                info.setdefault("uniques", []).append((f"uq_{table}_{ac}"[:60], [ac]))

lines = [
    "-- Code generated by scripts/gen_mysql_baseline.py; DO NOT EDIT（改脚本后重生成）。",
    "-- MySQL / RPDSQL 基线 schema：由 Postgres 现有 schema 机械转译而来。",
    "-- 未等价移植的对象见 migrations/mysql/README.md。",
    "SET NAMES utf8mb4;",
    "",
]

for tname, info in tables.items():
    parts = list(info["cols"])
    # 生成列必须排在表级约束之前；RPDSQL 不支持 IF()，用 CASE WHEN（MySQL 同样支持）
    for g, expr in info.get("guards", []):
        expr = re.sub(r"\btrue\b", "1", expr)
        expr = re.sub(r"\bfalse\b", "0", expr)
        parts.append("  `%s` TINYINT GENERATED ALWAYS AS (CASE WHEN %s THEN 0 ELSE NULL END) STORED" % (g, expr))
    if info.get("pk"):
        parts.append("  PRIMARY KEY (%s)" % ", ".join("`%s`" % c for c in info["pk"]))
    for name, cols in info.get("inline_keys", []):
        parts.append("  KEY %s (%s)" % (safe_name(name), ", ".join("`%s`" % c for c in cols)))
    # RPDSQL 不接受 `ADD UNIQUE KEY <name>`，统一用 CREATE UNIQUE INDEX 单独建
    for name, cols in info.get("uniques", []):
        extra_index_sql.append(
            "CREATE UNIQUE INDEX %s ON `%s` (%s);"
            % (safe_name(name), tname, ", ".join("`%s`" % c for c in cols))
        )
    options = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    if tname == "tenants":
        # 与 Postgres 侧一致：租户自增从 10000 开始（DefaultBuiltinModelTenantID）
        options += " AUTO_INCREMENT=10000"
    lines.append("CREATE TABLE IF NOT EXISTS `%s` (\n%s\n)%s;" % (tname, ",\n".join(parts), options))
    lines.append("")

lines.append("-- 索引")
lines.extend(extra_index_sql)
lines.append("")
if fks:
    lines.append("-- 外键")
    lines.extend(fks)
    lines.append("")

up = "\n".join(lines).replace("`", "") + "\n"
down = "SET FOREIGN_KEY_CHECKS=0;\n" + "\n".join(
    "DROP TABLE IF EXISTS `%s`;" % t for t in reversed(list(tables))
).replace("`", "") + "\nSET FOREIGN_KEY_CHECKS=1;\n"

open(OUT_UP, "w", encoding="utf-8").write(up)
open(OUT_DOWN, "w", encoding="utf-8").write(down)
open(OUT_NOTES, "w", encoding="utf-8").write("\n".join(sorted(set(skipped))) + "\n")

print("tables:", len(tables), "indexes:", len(extra_index_sql), "fks:", len(fks), "skipped:", len(set(skipped)))
print("guard columns:", sum(len(v.get("guards", [])) for v in tables.values()))
