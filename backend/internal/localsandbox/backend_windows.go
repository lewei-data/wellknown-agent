//go:build windows

package localsandbox

import (
	"github.com/sefs/metahub/internal/localsandbox/core"
	"github.com/sefs/metahub/internal/localsandbox/winhost"
)

func NewBackend() (core.Backend, error) { return winhost.New() }
