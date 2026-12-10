// Package knowledge declares the platform's built-in knowledge bases and
// embeds their seed documents.
//
// The registry is code, not data: the slug is the stable identity used by the
// settings table, and the document titles are what makes seeding idempotent.
package knowledge

import (
	"embed"
	"strings"
)

//go:embed content
var contentFS embed.FS

// Document is one seed document of a built-in knowledge base.
type Document struct {
	// Title is unique inside its knowledge base and used for idempotency.
	Title string
	// Content is Markdown.
	Content string
}

// Definition is one built-in knowledge base.
type Definition struct {
	Slug        string
	Name        string
	Description string
	Documents   []Document
}

type docSpec struct {
	title string
	file  string
}

type definitionSpec struct {
	slug        string
	name        string
	description string
	docs        []docSpec
}

var specs = []definitionSpec{
	{
		slug:        "poetry",
		name:        "中国古诗词",
		description: "唐诗、宋词、诗经与格律常识：原文、简析、意象与名句速查，适合写作引用与传统文化问答。",
		docs: []docSpec{
			{"唐诗名篇选读", "content/poetry/01-tang-poems.md"},
			{"宋词与宋诗名篇选读", "content/poetry/02-song-ci.md"},
			{"诗经与古诗十九首", "content/poetry/03-shi-jing.md"},
			{"诗词格律与意象速查", "content/poetry/04-prosody-and-imagery.md"},
			{"名句速查与使用场景", "content/poetry/05-famous-lines.md"},
		},
	},
	{
		slug:        "manufacturing-standards",
		name:        "制造业标准",
		description: "中国标准体系与检索方法、质量管理体系核心标准、机械制造常用基础标准清单与落地实施路线。",
		docs: []docSpec{
			{"中国标准体系与检索指南", "content/manufacturing-standards/01-standard-system.md"},
			{"质量管理体系核心标准", "content/manufacturing-standards/02-quality-management.md"},
			{"机械制造常用基础标准清单", "content/manufacturing-standards/03-mechanical-standards.md"},
			{"标准落地实施路线", "content/manufacturing-standards/04-implementation.md"},
		},
	},
	{
		slug:        "geo-aeo",
		name:        "GEO AEO 资料",
		description: "生成式引擎优化（GEO）与答案引擎优化（AEO）：概念差异、内容改造方法、结构化数据与 llms.txt 实践、效果度量。",
		docs: []docSpec{
			{"GEO 与 AEO 的概念与差异", "content/geo-aeo/01-concepts.md"},
			{"生成式引擎的内容优化方法", "content/geo-aeo/02-content-optimization.md"},
			{"结构化数据与 llms.txt 实践", "content/geo-aeo/03-structured-data.md"},
			{"GEO 效果度量与监测", "content/geo-aeo/04-measurement.md"},
		},
	},
	{
		slug:        "short-video",
		name:        "短视频制作",
		description: "从选题、脚本、分镜拍摄到剪辑字幕与发布复盘的一整套短视频制作方法、模板与检查清单。",
		docs: []docSpec{
			{"短视频选题与脚本结构", "content/short-video/01-topic-and-script.md"},
			{"分镜与拍摄执行清单", "content/short-video/02-shooting.md"},
			{"剪辑与字幕规范", "content/short-video/03-editing.md"},
			{"发布与数据复盘", "content/short-video/04-publishing.md"},
		},
	},
	{
		slug:        "a2a-ops",
		name:        "A2A运营",
		description: "Agent-to-Agent 服务运营手册：协议要点、能力卡与接口运营、任务与 SLA、安全合规与故障处理。",
		docs: []docSpec{
			{"A2A 协议与运营全景", "content/a2a-ops/01-protocol-overview.md"},
			{"Agent 能力卡与接口运营", "content/a2a-ops/02-agent-card.md"},
			{"任务运营与 SLA", "content/a2a-ops/03-task-and-sla.md"},
			{"安全、合规与故障处理", "content/a2a-ops/04-security.md"},
		},
	},
}

// All returns every built-in knowledge base with its documents loaded.
func All() []Definition {
	out := make([]Definition, 0, len(specs))
	for _, spec := range specs {
		def := Definition{
			Slug:        spec.slug,
			Name:        spec.name,
			Description: spec.description,
			Documents:   make([]Document, 0, len(spec.docs)),
		}
		for _, doc := range spec.docs {
			raw, err := contentFS.ReadFile(doc.file)
			if err != nil {
				// The files are embedded at build time; a missing one is a
				// programming error and must not silently produce an empty base.
				panic("builtin knowledge: missing embedded document " + doc.file)
			}
			def.Documents = append(def.Documents, Document{
				Title:   doc.title,
				Content: strings.TrimSpace(string(raw)),
			})
		}
		out = append(out, def)
	}
	return out
}

// Get returns one built-in knowledge base by slug.
func Get(slug string) (Definition, bool) {
	for _, def := range All() {
		if def.Slug == slug {
			return def, true
		}
	}
	return Definition{}, false
}
