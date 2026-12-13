// Package providers registers the OpenDesign Cloud API gateway.
//
// Facts (https://open-design.ai/zh/help/cloud-api/ and
// https://go.open-design.ai/zh/models/deepseek-v4-1-flash/):
//   - external tools reach OpenDesign's plan models through
//     https://amr-link.open-design.ai/v1. The console publishes that base for
//     Chat Completions and Responses, and the same base plus /messages for
//     Anthropic Messages;
//   - authentication is `Authorization: Bearer <Cloud API key>`. Keys are
//     created per workspace in the web console and share the plan's quota with
//     the desktop client;
//   - chat requests take `model`, `messages`, `max_tokens` (at most 393216 on
//     DeepSeek V4.1 Flash), `reasoning_effort` (low | medium | high | max,
//     default high), `tools` / `response_format`, and `stream`;
//   - Free workspaces can call DeepSeek V4.1 Flash once the wallet holds a
//     balance; paid plans expose the rest of the plan's model list, which is
//     not published as a fixed catalog;
//   - usage reports `prompt_tokens_details.cached_tokens`.
//
// Unverified:
//   - whether every plan model speaks Chat Completions. The console offers
//     Responses and Messages as separate connection formats, but the models
//     this catalog ships are DeepSeek chat models, so Chat Completions is the
//     vendor default;
//   - whether `reasoning_effort: "none"` turns thinking off. The model page
//     lists only low / medium / high / max, so no level map entry for off is
//     offered;
//   - embedding, rerank and transcription: the documented media APIs are
//     asynchronous task endpoints under /api/v1/media/..., not OpenAI shapes.
package providers

import (
	_ "embed"

	"github.com/sefs/metahub/internal/models/api"
	"github.com/sefs/metahub/internal/types"
)

//go:embed assets/opendesign.svg
var openDesignIcon []byte

// OpenDesignID is the provider identifier stored on model rows.
const OpenDesignID = "opendesign"

// OpenDesignBaseURL is the OpenAI-compatible Cloud API endpoint.
const OpenDesignBaseURL = "https://amr-link.open-design.ai/v1"

func newOpenDesignProvider() *Definition {
	return &Definition{
		ID:    OpenDesignID,
		Name:  "OpenDesign",
		Names: map[string]string{"zh-CN": "OpenDesign"},
		Description: "OpenDesign Cloud API gateway: DeepSeek V4.1 Flash and the models " +
			"included in your plan.",
		Descriptions: map[string]string{"zh-CN": "OpenDesign Cloud API 网关：DeepSeek V4.1 Flash 及套餐内的模型。"},
		Website:      "https://open-design.ai",
		Icon:         openDesignIcon,
		API:          api.APIOpenAICompletions,
		Order:        43,
		RequiresAuth: true,
		Auth:         AuthBearer,
		URLPatterns:  []string{"open-design.ai"},
		DefaultBaseURLs: map[types.ModelType]string{
			types.ModelTypeKnowledgeQA: OpenDesignBaseURL,
			types.ModelTypeVLLM:        OpenDesignBaseURL,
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
		// DeepSeek V4.1 Flash grades effort as low / medium / high / max and
		// defaults to high. The ladder's outer rungs fold onto the nearest
		// documented value. No documented off value exists, so the rung is
		// explicitly unsupported rather than silently ignored on the wire.
		ThinkingLevels: api.ThinkingLevelMap{
			api.ReasoningOff:     nil,
			api.ReasoningMinimal: api.StringPtr("low"),
			api.ReasoningLow:     api.StringPtr("low"),
			api.ReasoningMedium:  api.StringPtr("medium"),
			api.ReasoningHigh:    api.StringPtr("high"),
			api.ReasoningXHigh:   api.StringPtr("max"),
			api.ReasoningMax:     api.StringPtr("max"),
		},
	}
}
