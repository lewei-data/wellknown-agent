// Package providers registers the OpenCode Go gateway.
//
// Facts (https://opencode.ai/docs/console/go,
// https://opencode.ai/docs/console/harnesses and
// https://opencode.ai/inference/go/v1/models):
//   - OpenCode Go is the $10/month subscription on OpenCode Console that
//     includes a fixed monthly usage allowance across the Go model list. Its
//     base URL is https://opencode.ai/inference/go; pay-as-you-go uses
//     https://opencode.ai/inference, and a key only works on the base of the
//     plan it belongs to;
//   - the gateway serves every text model on three protocol families under that
//     base: /openai/v1/chat/completions, /openai/v1/responses and
//     /anthropic/v1/messages. The older /zen/go/v1 prefix keeps the plain
//     protocol paths and still works, so the endpoint hook handles both
//     layouts;
//   - authentication is `Authorization: Bearer <Console API key>`. Personal and
//     service-account keys start with oc_sk_;
//   - Go requires a stable `x-opencode-session` header on every inference
//     request. Without it the gateway answers 400 MissingSessionID, so the
//     client stamps the business session ID, and a probe with no session gets a
//     fresh ses_ token;
//   - the Go model list at /inference/go/v1/models publishes limits and prices:
//     deepseek-v4.1-flash is 1,000,000 context / 384,000 output,
//     $0.15 in / $0.60 out / $0.003 cache read per million, with a 2x weekday
//     multiplier for UTC 01:00-04:00 and 06:00-10:00;
//   - DeepSeek V4.1 Flash grades effort as low / high / max and returns
//     reasoning in `reasoning_content`;
//   - the gateway also exposes embeddings under /openai/v1/embeddings, but this
//     registration covers chat and vision only.
//
// Unverified:
//   - whether `reasoning_effort: "none"` turns thinking off. The Go model entry
//     lists only low / high / max, so no off rung is offered;
//   - whether usage reports cached tokens. The model list prices a cache read,
//     so prompt-cache accounting is enabled; a missing field reads as zero.
package providers

import (
	_ "embed"
	"net/url"
	"strings"

	"github.com/sefs/metahub/internal/models"
	"github.com/sefs/metahub/internal/models/api"
	"github.com/sefs/metahub/internal/types"
)

//go:embed assets/opencode.svg
var openCodeIcon []byte

// OpencodeID is the provider identifier stored on model rows.
const OpencodeID = "opencode"

// OpencodeBaseURL is the OpenCode Go subscription endpoint.
const OpencodeBaseURL = "https://opencode.ai/inference/go"

func newOpencodeProvider() *Definition {
	return &Definition{
		ID:    OpencodeID,
		Name:  "OpenCode Go",
		Names: map[string]string{"zh-CN": "OpenCode Go"},
		Description: "OpenCode Go subscription gateway: deepseek-v4.1-flash, " +
			"deepseek-v4-pro, glm-5.3, kimi-k3, etc.",
		Descriptions: map[string]string{"zh-CN": "OpenCode Go 订阅网关：deepseek-v4.1-flash、deepseek-v4-pro、glm-5.3、kimi-k3 等模型。"},
		Website:      "https://opencode.ai",
		Icon:         openCodeIcon,
		API:          api.APIOpenAICompletions,
		Order:        44,
		RequiresAuth: true,
		Auth:         AuthBearer,
		URLPatterns:  []string{"opencode.ai"},
		DefaultBaseURLs: map[types.ModelType]string{
			types.ModelTypeKnowledgeQA: OpencodeBaseURL,
			types.ModelTypeVLLM:        OpencodeBaseURL,
		},
		ModelTypes: []types.ModelType{
			types.ModelTypeKnowledgeQA,
			types.ModelTypeVLLM,
		},
		Compat: VendorCompat{
			OpenAICompletions: api.OpenAICompletionsCompat{
				MaxTokensField:          api.Ptr("max_tokens"),
				ThinkingFormat:          api.Ptr(api.ThinkingFormatOpenAI),
				SupportsReasoningEffort: api.Ptr(true),
				PromptCacheAccounting:   api.Ptr(true),
			},
		},
		// Go's chat models grade effort as low / high / max, so medium folds
		// up to high and the top rungs onto max. No documented off value
		// exists, so the rung is explicitly unsupported rather than silently
		// ignored on the wire.
		ThinkingLevels: api.ThinkingLevelMap{
			api.ReasoningOff:     nil,
			api.ReasoningMinimal: api.StringPtr("low"),
			api.ReasoningLow:     api.StringPtr("low"),
			api.ReasoningMedium:  api.StringPtr("high"),
			api.ReasoningHigh:    api.StringPtr("high"),
			api.ReasoningXHigh:   api.StringPtr("max"),
			api.ReasoningMax:     api.StringPtr("max"),
		},
		Endpoint:  OpencodeEndpoint,
		PreferAPI: OpencodePreferAPI,
	}
}

// OpencodeEndpoint maps the Go (/inference/go) and pay-as-you-go (/inference)
// bases onto the per-protocol paths Console serves. The /zen and /zen/go
// prefixes already end at the version root and keep the protocol default
// paths, so they are left alone, and a base that is not an OpenCode host keeps
// them too.
func OpencodeEndpoint(req EndpointRequest) (string, map[string]string) {
	if req.ModelType != "" && req.ModelType != types.ModelTypeKnowledgeQA && req.ModelType != types.ModelTypeVLLM {
		return "", nil
	}
	base := strings.TrimRight(strings.TrimSpace(req.BaseURL), "/")
	parsed, err := url.Parse(base)
	if err != nil || !isOpencodeHost(parsed.Hostname()) {
		return "", nil
	}
	if !strings.HasSuffix(parsed.Path, "/inference") && !strings.HasSuffix(parsed.Path, "/inference/go") {
		return "", nil
	}
	switch req.API {
	case api.APIOpenAICompletions:
		return base + "/openai/v1/chat/completions", nil
	case api.APIOpenAIResponses:
		return base + "/openai/v1/responses", nil
	case api.APIAnthropicMessages:
		return base + "/anthropic/v1/messages", nil
	}
	return "", nil
}

// OpencodePreferAPI routes the families Console serves natively on non-chat
// endpoints: Claude models answer on Messages and GPT models on Responses,
// while every other id stays on Chat Completions. Google models live on a
// per-model /google/v1beta path that no protocol default can build, so they are
// left unrouted rather than sent to an endpoint the gateway does not serve.
func OpencodePreferAPI(_ string, spec models.ModelSpec) api.API {
	if spec.Type != "" && spec.Type != types.ModelTypeKnowledgeQA && spec.Type != types.ModelTypeVLLM {
		return ""
	}
	id := strings.ToLower(strings.TrimSpace(spec.ID))
	switch {
	case strings.HasPrefix(id, "claude-"):
		return api.APIAnthropicMessages
	case strings.HasPrefix(id, "gpt-"):
		return api.APIOpenAIResponses
	}
	return ""
}

// isOpencodeHost reports whether host belongs to the OpenCode gateway, on
// either its global or China domain.
func isOpencodeHost(host string) bool {
	host = strings.ToLower(strings.TrimSpace(host))
	return host == "opencode.ai" || strings.HasSuffix(host, ".opencode.ai") ||
		host == "opencode.ac.cn" || strings.HasSuffix(host, ".opencode.ac.cn")
}
