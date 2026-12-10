package router

import (
	"github.com/gin-gonic/gin"

	"github.com/sefs/metahub/internal/handler"
)

// RegisterBuiltinKnowledgeRoutes wires the workspace settings section that
// toggles the platform's built-in knowledge bases.
//
// Reading is Viewer+ (the settings page shows status to every member); the
// toggle is Admin+ because enabling seeds a workspace-wide knowledge base and
// changes what every conversation retrieves.
func RegisterBuiltinKnowledgeRoutes(
	r *gin.RouterGroup, h *handler.BuiltinKnowledgeHandler, g *rbacGuards,
) {
	group := g.apiKeyGroup(r.Group("/builtin-knowledge-bases"), apiKeyFullAccess())
	group.GET("", g.Viewer(), h.ListBuiltinKnowledgeBases)
	group.PUT("/:slug", g.Admin(), h.UpdateBuiltinKnowledgeBase)
}
