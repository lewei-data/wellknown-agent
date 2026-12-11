package handler

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/gin-gonic/gin"

	apperrors "github.com/sefs/metahub/internal/errors"
	"github.com/sefs/metahub/internal/logger"
)

// systemJobIDPattern keeps proxied IDs to the shapes the runner issues so a
// caller cannot smuggle path segments into the runner URL.
var systemJobIDPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)

// SystemJobHandler proxies the host-side wkjobs runner: it lists the built-in
// data automations (site crawling into RPDSQL, the ADO/APO/ATO index pipeline,
// publishing) and lets an administrator configure and trigger them.
//
// The runner lives on the Docker host because the crawler and the Python
// pipeline need SEFS mounts and RPDSQL access that the app container does not
// have. The handler is therefore a thin, admin-only reverse proxy.
type SystemJobHandler struct {
	baseURL string
	token   string
	client  *http.Client
}

// NewSystemJobHandler builds the handler from WKJOBS_BASE_URL / WKJOBS_TOKEN.
// With no base URL the endpoints report the runner as unavailable instead of
// failing at startup, so a deployment without the runner still boots.
func NewSystemJobHandler() *SystemJobHandler {
	return &SystemJobHandler{
		baseURL: strings.TrimRight(strings.TrimSpace(os.Getenv("WKJOBS_BASE_URL")), "/"),
		token:   strings.TrimSpace(os.Getenv("WKJOBS_TOKEN")),
		client:  &http.Client{Timeout: 30 * time.Second},
	}
}

// Available reports whether a runner address is configured.
func (h *SystemJobHandler) Available() bool {
	return h != nil && h.baseURL != ""
}

// proxy forwards the request to the runner and re-wraps its JSON answer in the
// API envelope this server uses everywhere else.
func (h *SystemJobHandler) proxy(c *gin.Context, method, path string, body []byte, okStatus int) {
	if !h.Available() {
		_ = c.Error(apperrors.NewServiceUnavailableError("系统任务执行器未配置").
			WithDetails("WKJOBS_BASE_URL is empty; set it to the host runner address"))
		return
	}
	ctx, cancel := context.WithTimeout(c.Request.Context(), 30*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, method, h.baseURL+path, bytesReader(body))
	if err != nil {
		_ = c.Error(apperrors.NewInternalServerError("系统任务请求构造失败").WithDetails(err.Error()))
		return
	}
	req.Header.Set("Authorization", "Bearer "+h.token)
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := h.client.Do(req)
	if err != nil {
		logger.ErrorWithFields(c.Request.Context(), err, nil)
		_ = c.Error(apperrors.NewServiceUnavailableError("系统任务执行器不可达").
			WithDetails(err.Error()))
		return
	}
	defer func() { _ = resp.Body.Close() }()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	if err != nil {
		_ = c.Error(apperrors.NewInternalServerError("系统任务响应读取失败").WithDetails(err.Error()))
		return
	}
	if resp.StatusCode >= 400 {
		h.fail(c, resp.StatusCode, raw)
		return
	}
	var data json.RawMessage = raw
	if len(raw) == 0 {
		data = json.RawMessage("null")
	}
	if okStatus == 0 {
		okStatus = http.StatusOK
	}
	c.JSON(okStatus, gin.H{"success": true, "data": data})
}

// fail maps a runner error to this API's error shape.
func (h *SystemJobHandler) fail(c *gin.Context, status int, raw []byte) {
	message := strings.TrimSpace(string(raw))
	var payload struct {
		Error string `json:"error"`
	}
	if json.Unmarshal(raw, &payload) == nil && payload.Error != "" {
		message = payload.Error
	}
	switch status {
	case http.StatusBadRequest:
		_ = c.Error(apperrors.NewBadRequestError(message))
	case http.StatusNotFound:
		_ = c.Error(apperrors.NewNotFoundError(message))
	case http.StatusConflict:
		_ = c.Error(apperrors.NewConflictError(message))
	case http.StatusUnauthorized, http.StatusForbidden:
		_ = c.Error(apperrors.NewServiceUnavailableError("系统任务执行器鉴权失败").
			WithDetails("WKJOBS_TOKEN does not match the runner"))
	default:
		if message == "" {
			message = fmt.Sprintf("系统任务执行器返回 %d", status)
		}
		_ = c.Error(apperrors.NewServiceUnavailableError(message))
	}
}

func (h *SystemJobHandler) jobID(c *gin.Context) (string, bool) {
	id := c.Param("id")
	if !systemJobIDPattern.MatchString(id) {
		_ = c.Error(apperrors.NewBadRequestError("非法的任务 ID"))
		return "", false
	}
	return id, true
}

// ListSystemJobs godoc
// @Summary      列出内置数据任务
// @Description  列出宿主机执行器中的内置数据任务（抓取、三层指数、发布）及其最近状态
// @Tags         系统任务
// @Produce      json
// @Success      200  {object}  handler.DataResponse  "任务列表"
// @Security     Bearer
// @Router       /system-jobs [get]
func (h *SystemJobHandler) ListSystemJobs(c *gin.Context) {
	h.proxy(c, http.MethodGet, "/v1/jobs", nil, http.StatusOK)
}

// GetSystemJob godoc
// @Summary      查看内置数据任务
// @Tags         系统任务
// @Produce      json
// @Success      200  {object}  handler.DataResponse  "任务详情"
// @Security     Bearer
// @Router       /system-jobs/{id} [get]
func (h *SystemJobHandler) GetSystemJob(c *gin.Context) {
	id, ok := h.jobID(c)
	if !ok {
		return
	}
	h.proxy(c, http.MethodGet, "/v1/jobs/"+id, nil, http.StatusOK)
}

// UpdateSystemJob godoc
// @Summary      修改内置数据任务
// @Description  修改任务名称、cron、时区、超时与类型相关配置；字段缺省表示保持原值
// @Tags         系统任务
// @Accept       json
// @Produce      json
// @Success      200  {object}  handler.DataResponse  "更新后的任务"
// @Security     Bearer
// @Router       /system-jobs/{id} [put]
func (h *SystemJobHandler) UpdateSystemJob(c *gin.Context) {
	id, ok := h.jobID(c)
	if !ok {
		return
	}
	body, err := io.ReadAll(io.LimitReader(c.Request.Body, 1<<20))
	if err != nil || len(body) == 0 {
		_ = c.Error(apperrors.NewBadRequestError("请求体为空"))
		return
	}
	h.proxy(c, http.MethodPut, "/v1/jobs/"+id, body, http.StatusOK)
}

// RunSystemJob godoc
// @Summary      立即运行内置数据任务
// @Tags         系统任务
// @Produce      json
// @Success      202  {object}  handler.DataResponse  "运行记录"
// @Security     Bearer
// @Router       /system-jobs/{id}/run [post]
func (h *SystemJobHandler) RunSystemJob(c *gin.Context) {
	id, ok := h.jobID(c)
	if !ok {
		return
	}
	h.proxy(c, http.MethodPost, "/v1/jobs/"+id+"/run", nil, http.StatusAccepted)
}

// ListSystemJobRuns godoc
// @Summary      查看内置数据任务运行记录
// @Tags         系统任务
// @Produce      json
// @Success      200  {object}  handler.DataResponse  "运行记录列表"
// @Security     Bearer
// @Router       /system-jobs/{id}/runs [get]
func (h *SystemJobHandler) ListSystemJobRuns(c *gin.Context) {
	id, ok := h.jobID(c)
	if !ok {
		return
	}
	limit := c.DefaultQuery("limit", "20")
	h.proxy(c, http.MethodGet, "/v1/jobs/"+id+"/runs?limit="+limit, nil, http.StatusOK)
}

// GetSystemJobRun godoc
// @Summary      查看一次内置数据任务运行
// @Description  返回运行状态、退出码、摘要与日志尾部
// @Tags         系统任务
// @Produce      json
// @Success      200  {object}  handler.DataResponse  "运行详情"
// @Security     Bearer
// @Router       /system-job-runs/{id} [get]
func (h *SystemJobHandler) GetSystemJobRun(c *gin.Context) {
	id, ok := h.jobID(c)
	if !ok {
		return
	}
	tail := c.DefaultQuery("tail", "200")
	h.proxy(c, http.MethodGet, "/v1/runs/"+id+"?tail="+tail, nil, http.StatusOK)
}

func bytesReader(body []byte) io.Reader {
	if body == nil {
		return nil
	}
	return strings.NewReader(string(body))
}
