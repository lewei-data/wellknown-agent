package api

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"

	"github.com/sefs/metahub/internal/types"
)

// OpenCode Go answers 400 MissingSessionID unless every inference request
// carries a stable conversation id in x-opencode-session.
// https://opencode.ai/docs/console/harnesses
func TestAttachOpencodeSession(t *testing.T) {
	newReq := func(url string, ctx context.Context) *http.Request {
		req := httptest.NewRequest(http.MethodPost, url, nil)
		if ctx != nil {
			req = req.WithContext(ctx)
		}
		return req
	}

	t.Run("business session is reused", func(t *testing.T) {
		req := newReq("https://opencode.ai/inference/go/openai/v1/chat/completions",
			types.WithSessionID(context.Background(), "conv-42"))
		attachOpencodeSession(req)
		assert.Equal(t, "conv-42", req.Header.Get(opencodeSessionHeader))
	})

	t.Run("probe gets a fresh ses token", func(t *testing.T) {
		req := newReq("https://opencode.ai/inference/go/openai/v1/chat/completions", nil)
		attachOpencodeSession(req)
		got := req.Header.Get(opencodeSessionHeader)
		assert.True(t, strings.HasPrefix(got, "ses_"), "got %q", got)
		assert.Len(t, strings.TrimPrefix(got, "ses_"), 32)
	})

	t.Run("china domain is covered", func(t *testing.T) {
		req := newReq("https://opencode.ac.cn/inference/go/openai/v1/chat/completions", nil)
		attachOpencodeSession(req)
		assert.NotEmpty(t, req.Header.Get(opencodeSessionHeader))
	})

	t.Run("other hosts are left untouched", func(t *testing.T) {
		req := newReq("https://api.openai.com/v1/chat/completions", nil)
		attachOpencodeSession(req)
		assert.Empty(t, req.Header.Get(opencodeSessionHeader))
	})

	t.Run("an explicit header wins", func(t *testing.T) {
		req := newReq("https://opencode.ai/inference/go/openai/v1/chat/completions", nil)
		req.Header.Set(opencodeSessionHeader, "ses_explicit")
		attachOpencodeSession(req)
		assert.Equal(t, "ses_explicit", req.Header.Get(opencodeSessionHeader))
	})
}
