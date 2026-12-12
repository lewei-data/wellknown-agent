package database

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"

	_ "github.com/go-sql-driver/mysql"

	"github.com/sefs/metahub/internal/logger"
)

// MySQL / RPDSQL 不使用 golang-migrate：
//  1. RPDSQL 对 COM_PING 的回复序号不符合 MySQL 协议（期望 1 收到 0），
//     golang-migrate 的 mysql 驱动在连接时会 Ping，必然报 "commands out of sync"；
//  2. RPDSQL 对部分 DDL 语法有自己的限制（例如不接受 `ADD UNIQUE KEY <name>`），
//     迁移文件需要保持纯 CREATE/ALTER 语句，便于逐条定位失败。
//
// 这里实现一个最小可用的顺序迁移器：schema_migrations 记录已应用的最大版本，
// 每次启动只执行版本号更大的 *_up.sql，逐条语句执行，失败即返回该语句。

var mysqlMigrationFileRe = regexp.MustCompile(`^(\d+)_.*\.up\.sql$`)

// runMySQLMigrations 按版本号顺序执行 dir 下的 MySQL 迁移文件。
func runMySQLMigrations(ctx context.Context, dsn, dir string) error {
	db, err := sql.Open("mysql", dsn)
	if err != nil {
		return fmt.Errorf("open mysql for migration: %w", err)
	}
	defer db.Close()

	if _, err := db.Exec(
		"CREATE TABLE IF NOT EXISTS schema_migrations (version BIGINT NOT NULL, dirty TINYINT NOT NULL, PRIMARY KEY (version))",
	); err != nil {
		return fmt.Errorf("ensure schema_migrations: %w", err)
	}

	type migration struct {
		version int64
		path    string
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return fmt.Errorf("read migrations dir %s: %w", dir, err)
	}
	var pending []migration
	for _, e := range entries {
		if e.IsDir() {
			continue
		}
		m := mysqlMigrationFileRe.FindStringSubmatch(e.Name())
		if m == nil {
			continue
		}
		v, convErr := strconv.ParseInt(m[1], 10, 64)
		if convErr != nil {
			continue
		}
		pending = append(pending, migration{version: v, path: filepath.Join(dir, e.Name())})
	}
	sort.Slice(pending, func(i, j int) bool { return pending[i].version < pending[j].version })

	current := int64(-1)
	var (
		ver   int64
		dirty int
	)
	switch err := db.QueryRow("SELECT version, dirty FROM schema_migrations ORDER BY version DESC LIMIT 1").Scan(&ver, &dirty); {
	case err == nil:
		if dirty != 0 {
			return fmt.Errorf(
				"mysql schema is dirty at version %d; fix it manually and delete the row from schema_migrations",
				ver,
			)
		}
		current = ver
	case err == sql.ErrNoRows:
		logger.Infof(ctx, "MySQL schema has no migration history, starting from scratch")
	default:
		return fmt.Errorf("read schema_migrations: %w", err)
	}

	applied := 0
	for _, m := range pending {
		if m.version <= current {
			continue
		}
		name := filepath.Base(m.path)
		logger.Infof(ctx, "Applying mysql migration %s", name)
		if err := applyMySQLMigrationFile(ctx, db, m.path); err != nil {
			setMigrationState(uint(m.version), true, err.Error(), true)
			return fmt.Errorf("mysql migration %s failed: %w", name, err)
		}
		if _, err := db.Exec("INSERT INTO schema_migrations (version, dirty) VALUES (?, 0)", m.version); err != nil {
			return fmt.Errorf("record mysql migration %s: %w", name, err)
		}
		current = m.version
		applied++
	}

	stateVersion := uint(0)
	if current > 0 {
		stateVersion = uint(current)
	}
	setMigrationState(stateVersion, false, "", true)
	if applied == 0 {
		logger.Infof(ctx, "MySQL schema already up to date (version=%d)", current)
	} else {
		logger.Infof(ctx, "MySQL schema migrated to version %d (%d file(s) applied)", current, applied)
	}
	return nil
}

// applyMySQLMigrationFile 逐条执行单个迁移文件中的语句。
func applyMySQLMigrationFile(_ context.Context, db *sql.DB, path string) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	stmts := splitMySQLStatements(string(raw))
	for i, stmt := range stmts {
		if _, err := db.Exec(stmt); err != nil {
			return fmt.Errorf("statement #%d %q: %w", i+1, headOfStatement(stmt), err)
		}
	}
	return nil
}

// splitMySQLStatements 按行尾分号切分语句。
// 约定：MySQL 侧迁移文件不要在一行真实 SQL 里出现字符串字面量分号（RPDSQL 也不支持多语句）。
func splitMySQLStatements(sqlText string) []string {
	var (
		stmts []string
		buf   []string
	)
	flush := func() {
		stmt := strings.TrimSpace(strings.Join(buf, "\n"))
		stmt = strings.TrimSpace(strings.TrimSuffix(stmt, ";"))
		if stmt != "" {
			stmts = append(stmts, stmt)
		}
		buf = nil
	}
	for _, line := range strings.Split(sqlText, "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "--") {
			continue
		}
		buf = append(buf, line)
		if strings.HasSuffix(trimmed, ";") {
			flush()
		}
	}
	if len(buf) > 0 {
		flush()
	}
	return stmts
}

func headOfStatement(stmt string) string {
	s := strings.Join(strings.Fields(stmt), " ")
	if len(s) > 90 {
		return s[:90] + "..."
	}
	return s
}
