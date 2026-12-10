package handler

import (
	"net/http"

	"github.com/sefs/metahub/internal/errors"
	"github.com/sefs/metahub/internal/logger"
	"github.com/sefs/metahub/internal/types"
	"github.com/sefs/metahub/internal/types/interfaces"
	"github.com/gin-gonic/gin"
)

// BuiltinKnowledgeHandler serves the settings section that toggles the
// platform's built-in knowledge bases.
type BuiltinKnowledgeHandler struct {
	service interfaces.BuiltinKnowledgeService
}

// NewBuiltinKnowledgeHandler creates the built-in knowledge base handler.
func NewBuiltinKnowledgeHandler(service interfaces.BuiltinKnowledgeService) *BuiltinKnowledgeHandler {
	return &BuiltinKnowledgeHandler{service: service}
}

// ListBuiltinKnowledgeBases returns every built-in entry with the workspace's
// current on/off state and indexing progress.
func (h *BuiltinKnowledgeHandler) ListBuiltinKnowledgeBases(c *gin.Context) {
	ctx := c.Request.Context()
	tenantID, ok := types.TenantIDFromContext(ctx)
	if !ok {
		c.Error(errors.NewUnauthorizedError("tenant not found in request context"))
		return
	}
	items, err := h.service.List(ctx, tenantID)
	if err != nil {
		logger.ErrorWithFields(ctx, err, map[string]interface{}{"tenant_id": tenantID})
		c.Error(errors.NewInternalServerError(err.Error()))
		return
	}
	c.JSON(http.StatusOK, gin.H{"success": true, "data": items})
}

// UpdateBuiltinKnowledgeBase toggles one entry on or off.
func (h *BuiltinKnowledgeHandler) UpdateBuiltinKnowledgeBase(c *gin.Context) {
	ctx := c.Request.Context()
	tenantID, ok := types.TenantIDFromContext(ctx)
	if !ok {
		c.Error(errors.NewUnauthorizedError("tenant not found in request context"))
		return
	}
	slug := c.Param("slug")
	if slug == "" {
		c.Error(errors.NewBadRequestError("slug is required"))
		return
	}
	var req types.UpdateBuiltinKnowledgeBaseRequest
	if err := c.ShouldBindJSON(&req); err != nil {
		c.Error(errors.NewBadRequestError("invalid request body").WithDetails(err.Error()))
		return
	}
	item, err := h.service.SetEnabled(ctx, tenantID, slug, req.Enabled)
	if err != nil {
		logger.ErrorWithFields(ctx, err, map[string]interface{}{
			"tenant_id": tenantID, "slug": slug, "enabled": req.Enabled,
		})
		c.Error(errors.NewBadRequestError(err.Error()))
		return
	}
	c.JSON(http.StatusOK, gin.H{"success": true, "data": item})
}
