package web_search

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/sefs/metahub/internal/logger"
	"github.com/sefs/metahub/internal/types"
	"github.com/sefs/metahub/internal/types/interfaces"
	"github.com/sefs/metahub/internal/utils"
)

// defaultSearxngTimeout is sized slightly above the SearXNG image's default
// outgoing.max_request_timeout (10s in docker/searxng/settings.yml) so a slow
// upstream engine surfaces as a SearXNG-side error instead of a client cancel.
const defaultSearxngTimeout = 12 * time.Second

// SearxngProvider implements web search using a self-hosted SearXNG instance.
//
// Unlike commercial providers, SearXNG is self-hosted, so the instance URL is
// supplied by the tenant via WebSearchProviderParameters.BaseURL. The URL is
// validated with utils.ValidateURLForSSRF; private/loopback hosts must be added
// to the SSRF_WHITELIST environment variable.
type SearxngProvider struct {
	client           *http.Client
	baseURL          string
	allowedDomains   []string
	lastUnresponsive [][]string
}

// ValidateSearxngBaseURL validates a SearXNG instance URL: must be a non-empty,
// absolute http(s) URL, and must pass the SSRF whitelist check. Shared between
// the service-layer parameter validation and the provider constructor so that
// "save" and "use" never disagree.
func ValidateSearxngBaseURL(rawURL string) error {
	base := strings.TrimSpace(rawURL)
	if base == "" {
		return fmt.Errorf("base_url is required for SearXNG provider")
	}
	parsed, err := url.Parse(base)
	if err != nil || parsed.Scheme == "" || parsed.Host == "" {
		return fmt.Errorf("invalid SearXNG base_url: must be an absolute http(s) URL")
	}
	if parsed.Scheme != "http" && parsed.Scheme != "https" {
		return fmt.Errorf("invalid SearXNG base_url scheme: %s", parsed.Scheme)
	}
	if parsed.RawQuery != "" || parsed.Fragment != "" {
		return fmt.Errorf("invalid SearXNG base_url: must not contain query or fragment")
	}
	if err := utils.ValidateURLForSSRF(base); err != nil {
		return fmt.Errorf("invalid SearXNG base_url: %w", err)
	}
	return nil
}

// MaxAllowedDomains caps the per-provider whitelist size.
const MaxAllowedDomains = 50

// ValidateAllowedDomains validates the optional domain whitelist used by
// agent-gateway scope search. Entries use bare hostnames; "*.example.com"
// matches subdomains. Secrets/URLs are rejected.
func ValidateAllowedDomains(domains []string) error {
	if len(domains) == 0 {
		return nil
	}
	if len(domains) > MaxAllowedDomains {
		return fmt.Errorf("too many allowed_domains (max %d)", MaxAllowedDomains)
	}
	for _, raw := range domains {
		domain := strings.ToLower(strings.TrimSpace(raw))
		if domain == "" {
			continue
		}
		host := strings.TrimPrefix(domain, "*.")
		if !validDomainHost(host) {
			return fmt.Errorf("invalid allowed domain: %s", raw)
		}
	}
	return nil
}

func validDomainHost(host string) bool {
	if host == "" || len(host) > 253 || !strings.Contains(host, ".") {
		return false
	}
	if strings.HasPrefix(host, ".") || strings.HasSuffix(host, ".") || strings.Contains(host, "..") {
		return false
	}
	for _, label := range strings.Split(host, ".") {
		if label == "" || len(label) > 63 || strings.HasPrefix(label, "-") || strings.HasSuffix(label, "-") {
			return false
		}
		for _, ch := range label {
			if !(ch >= 'a' && ch <= 'z') && !(ch >= '0' && ch <= '9') && ch != '-' {
				return false
			}
		}
	}
	return true
}

// NewSearxngProvider builds a SearXNG provider from tenant parameters.
func NewSearxngProvider(params types.WebSearchProviderParameters) (interfaces.WebSearcher, error) {
	base := strings.TrimSpace(params.BaseURL)
	if err := ValidateSearxngBaseURL(base); err != nil {
		return nil, err
	}
	allowedDomains := make([]string, 0, len(params.AllowedDomains))
	for _, domain := range params.AllowedDomains {
		if value := strings.ToLower(strings.TrimSpace(domain)); value != "" {
			allowedDomains = append(allowedDomains, value)
		}
	}

	client, err := NewSearchHTTPClient(defaultSearxngTimeout, params.ProxyURL)
	if err != nil {
		return nil, err
	}
	return &SearxngProvider{
		client:         client,
		baseURL:        strings.TrimRight(base, "/"),
		allowedDomains: allowedDomains,
	}, nil
}

// Name returns the provider name.
func (p *SearxngProvider) Name() string { return "searxng" }

// EmptyResultDiagnostics explains why the most recent search returned no
// usable results. Used by the settings "test connection" flow.
func (p *SearxngProvider) EmptyResultDiagnostics() string {
	if detail := formatUnresponsiveEngines(p.lastUnresponsive); detail != "" {
		return detail + "; check that upstream search engines can reach the internet"
	}
	return "verify the instance URL is reachable and JSON format is enabled in settings.yml"
}

// Search performs a metasearch query against the configured SearXNG instance.
// SearXNG must have `search.formats: [json]` enabled in settings.yml.
func (p *SearxngProvider) Search(
	ctx context.Context,
	request types.WebSearchRequest,
) ([]*types.WebSearchResult, error) {
	query, maxResults, includeDate := request.Query, request.MaxResults, request.IncludeDate
	if strings.TrimSpace(query) == "" {
		return nil, fmt.Errorf("query is empty")
	}
	if maxResults <= 0 {
		maxResults = 5
	}

	q := url.Values{}
	q.Set("q", query)
	q.Set("format", "json")
	// Use "all" (SearXNG's documented value for "no language filter") instead
	// of "auto", which is a UI-side default and not a valid /search parameter.
	// safesearch is intentionally not set here so the value configured in the
	// instance's settings.yml is honored.
	q.Set("language", "all")
	// agent-gateway 支持 domains 参数覆盖 scope 白名单；普通 SearXNG 会忽略该参数。
	if len(p.allowedDomains) > 0 {
		q.Set("domains", strings.Join(p.allowedDomains, ","))
	}

	reqURL := p.baseURL + "/search?" + q.Encode()
	logger.Infof(ctx, "[WebSearch][SearXNG] query=%q maxResults=%d url=%s", query, maxResults, p.baseURL)

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, reqURL, nil)
	if err != nil {
		return nil, fmt.Errorf("failed to create request: %w", err)
	}
	req.Header.Set("Accept", "application/json")
	req.Header.Set("User-Agent", "WeKnora/1.0")

	resp, err := p.client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("failed to execute request: %w", err)
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("searxng returned status %d: %s", resp.StatusCode, readErrorPreview(resp.Body))
	}

	bodyBytes, err := readCapped(resp.Body, 0)
	if err != nil {
		return nil, fmt.Errorf("failed to read response: %w", err)
	}

	var data searxngResponse
	if err := json.Unmarshal(bodyBytes, &data); err != nil {
		p.lastUnresponsive = nil
		return nil, fmt.Errorf("failed to decode SearXNG response (ensure JSON format is enabled in settings.yml): %w", err)
	}
	p.lastUnresponsive = data.UnresponsiveEngines

	results := make([]*types.WebSearchResult, 0, maxResults)
	for _, r := range data.Results {
		if len(results) >= maxResults {
			break
		}
		if r.URL == "" || r.Title == "" {
			continue
		}
		item := &types.WebSearchResult{
			Title:   r.Title,
			URL:     r.URL,
			Snippet: r.Content,
			Source:  "searxng",
		}
		if includeDate && r.PublishedDate != "" {
			if t, ok := parseSearxngDate(r.PublishedDate); ok {
				item.PublishedAt = &t
			} else {
				logger.Debugf(ctx, "[WebSearch][SearXNG] unparsable publishedDate=%q", r.PublishedDate)
			}
		}
		results = append(results, item)
	}
	if len(results) == 0 && len(data.UnresponsiveEngines) > 0 {
		logger.Warnf(ctx, "[WebSearch][SearXNG] empty results, unresponsive_engines=%v", data.UnresponsiveEngines)
	}
	logger.Infof(ctx, "[WebSearch][SearXNG] returned %d results", len(results))
	return results, nil
}

// searxngDateLayouts covers the formats different SearXNG engines emit for
// publishedDate. Order matters only for performance; first match wins.
// time.RFC3339 already accepts the nanosecond-precision form, so RFC3339Nano
// is intentionally omitted.
var searxngDateLayouts = []string{
	time.RFC3339,
	"2006-01-02T15:04:05",
	"2006-01-02 15:04:05",
	"2006-01-02",
	time.RFC1123Z,
	time.RFC1123,
}

func parseSearxngDate(s string) (time.Time, bool) {
	s = strings.TrimSpace(s)
	if s == "" {
		return time.Time{}, false
	}
	for _, layout := range searxngDateLayouts {
		if t, err := time.Parse(layout, s); err == nil {
			return t, true
		}
	}
	return time.Time{}, false
}

type searxngResponse struct {
	Results []struct {
		Title         string `json:"title"`
		URL           string `json:"url"`
		Content       string `json:"content"`
		PublishedDate string `json:"publishedDate,omitempty"`
	} `json:"results"`
	// UnresponsiveEngines is a list of [engine, reason] tuples returned by
	// SearXNG when one or more upstream engines fail. We surface it on empty
	// result sets to aid debugging.
	UnresponsiveEngines [][]string `json:"unresponsive_engines,omitempty"`
}
