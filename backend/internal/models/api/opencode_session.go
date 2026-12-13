package api

import (
	"net/http"
	"strings"

	"github.com/google/uuid"

	"github.com/sefs/metahub/internal/types"
)

// opencodeSessionHeader pins one conversation to one OpenCode inference
// backend. OpenCode Go rejects requests without it (HTTP 400 MissingSessionID),
// and both plans use it to keep a conversation's prompt cache warm.
// https://opencode.ai/docs/console/harnesses
const opencodeSessionHeader = "x-opencode-session"

// attachOpencodeSession stamps the session header on requests aimed at
// OpenCode's gateway. A connection probe has no business session, so it gets a
// fresh opaque token: the gateway only requires presence, and a per-request
// token keeps the cache-affinity promise for real conversations without
// inventing state for probes. A header the operator set explicitly wins.
func attachOpencodeSession(req *http.Request) {
	if req == nil || !isOpencodeGateway(req.URL.Hostname()) {
		return
	}
	if req.Header.Get(opencodeSessionHeader) != "" {
		return
	}
	sessionID, _ := types.SessionIDFromContext(req.Context())
	if sessionID == "" {
		sessionID = "ses_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	}
	req.Header.Set(opencodeSessionHeader, sessionID)
}

// isOpencodeGateway reports whether host belongs to OpenCode's inference
// gateway, on either its global or China domain.
func isOpencodeGateway(host string) bool {
	host = strings.ToLower(strings.TrimSpace(host))
	return host == "opencode.ai" || strings.HasSuffix(host, ".opencode.ai") ||
		host == "opencode.ac.cn" || strings.HasSuffix(host, ".opencode.ac.cn")
}
