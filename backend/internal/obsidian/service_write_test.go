package obsidian

import (
	"os"
	"path/filepath"
	"testing"
)

func TestVaultWriteReadAndPathSafety(t *testing.T) {
	root := t.TempDir()
	svc := NewService(root, nil, nil)

	if err := svc.Write("公司/周报.md", "# 周报\n\n内容"); err != nil {
		t.Fatalf("write: %v", err)
	}
	got, err := svc.Read("公司/周报.md")
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if got != "# 周报\n\n内容" {
		t.Fatalf("unexpected content: %q", got)
	}
	if _, err := os.Stat(filepath.Join(root, "公司", "周报.md")); err != nil {
		t.Fatalf("file missing: %v", err)
	}

	for _, bad := range []string{"../escape.md", "/etc/passwd.md", "公司/../../x.md", "notes.txt"} {
		if err := svc.Write(bad, "x"); err == nil {
			t.Fatalf("expected %q to be rejected", bad)
		}
	}

	matches, err := svc.Search("周报", 10)
	if err != nil {
		t.Fatalf("search: %v", err)
	}
	if len(matches) != 1 || matches[0].Path != "公司/周报.md" {
		t.Fatalf("unexpected matches: %+v", matches)
	}
}
