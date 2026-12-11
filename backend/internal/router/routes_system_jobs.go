package router

import (
	"github.com/gin-gonic/gin"

	"github.com/sefs/metahub/internal/handler"
)

// RegisterSystemJobRoutes registers the built-in data automations (site
// crawling into RPDSQL, the ADO/APO/ATO index pipeline and its publishing
// step). They run on the Docker host through the wkjobs runner, are shared by
// the whole deployment rather than owned by a user, and can execute arbitrary
// host commands, so every route requires the workspace Admin role.
func RegisterSystemJobRoutes(r *gin.RouterGroup, h *handler.SystemJobHandler, g *rbacGuards) {
	if h == nil {
		return
	}
	jobs := r.Group("/system-jobs", g.Admin())
	{
		jobs.GET("", h.ListSystemJobs)
		jobs.GET("/:id", h.GetSystemJob)
		jobs.PUT("/:id", h.UpdateSystemJob)
		jobs.POST("/:id/run", h.RunSystemJob)
		jobs.GET("/:id/runs", h.ListSystemJobRuns)
	}
	runs := r.Group("/system-job-runs", g.Admin())
	{
		runs.GET("/:id", h.GetSystemJobRun)
	}
}
