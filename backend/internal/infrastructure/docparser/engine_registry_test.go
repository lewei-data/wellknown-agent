package docparser

import (
	"context"
	"testing"

	"github.com/sefs/metahub/internal/infrastructure/docparser/anydoc"
	"github.com/sefs/metahub/internal/types"
	"github.com/sefs/metahub/internal/utils"
)

// Locally advertised parser formats must pass the shared import gate used by
// direct uploads, URL imports, workers and datasource connectors (#4598).
// Check metadata even when a converter is not linked into this test build.
func TestLocalParserFormatsPassImportValidation(t *testing.T) {
	for _, engine := range ListAllEngines(true, nil, nil) {
		t.Run(engine.Name, func(t *testing.T) {
			for _, ext := range engine.FileTypes {
				if !utils.IsSupportedImportExtension(ext) {
					t.Errorf("engine advertises %q but the shared import gate rejects it", ext)
				}
			}
		})
	}
}

func TestListAllEnginesBuiltinIncludesDocumentFormats(t *testing.T) {
	engines := ListAllEngines(true, nil, nil)
	for _, engine := range engines {
		if engine.Name != "builtin" {
			continue
		}
		if !engine.Available {
			t.Fatalf("builtin engine is unavailable: %s", engine.UnavailableReason)
		}

		fileTypes := make(map[string]bool, len(engine.FileTypes))
		for _, fileType := range engine.FileTypes {
			fileTypes[fileType] = true
		}
		for _, want := range []string{"html", "htm", "xmind", "ppt", "pptx", "wps", "et", "dps", "mp4", "mov", "mkv"} {
			if !fileTypes[want] {
				t.Errorf("builtin engine file types do not include %q: %v", want, engine.FileTypes)
			}
		}
		return
	}

	t.Fatal("builtin engine not found")
}

// DocReader has no audio parser: audio is read by the Go simple reader so the
// ASR step can see the bytes. Advertising audio here used to put an engine in
// the parser settings that failed for every audio file.
func TestBuiltinEngineDoesNotAdvertiseAudio(t *testing.T) {
	for _, engine := range ListAllEngines(true, nil, nil) {
		if engine.Name != "builtin" {
			continue
		}
		for _, ext := range []string{"mp3", "wav", "m4a", "aac", "flac", "ogg"} {
			for _, advertised := range engine.FileTypes {
				if advertised == ext {
					t.Errorf("builtin engine advertises audio type %q but DocReader cannot parse it", ext)
				}
			}
		}
		return
	}
	t.Fatal("builtin engine not found")
}

// Audio must never be sent to DocReader: the Go reader owns it so ASR can read
// the bytes. Old parser rules may still pin "builtin", so the guard is on the
// routing path, not only in the advertised file types.
func TestExplicitBuiltinRoutesAudioToSimpleReader(t *testing.T) {
	reader, err := NewReader(context.Background(), BuiltinEngineName, ".MP3", false, ReaderDeps{})
	if err != nil {
		t.Fatalf("explicit builtin for audio returned error: %v", err)
	}
	if _, ok := reader.(*SimpleFormatReader); !ok {
		t.Fatalf("explicit builtin for audio returned %T, want *SimpleFormatReader", reader)
	}
}

// Video has no Go decoder, so an unpinned video must reach the docreader
// (represented here by the not-connected error, since deps.Remote is nil).
func TestVideoRoutesToDocReader(t *testing.T) {
	for _, fileType := range []string{"mp4", ".MOV", "mkv"} {
		if _, err := NewReader(context.Background(), "", fileType, false, ReaderDeps{}); err == nil {
			t.Errorf("NewReader(%q) succeeded without a docreader; video must use it", fileType)
		}
	}
}

func TestDefaultParserEnginePrefersAnydocWhenLinked(t *testing.T) {
	cases := []string{"pptx", "ppt", "dps", "docx", "wps", "et"}
	if anydoc.Available() {
		for _, ft := range cases {
			if got := types.DefaultParserEngine(ft); got != AnydocEngineName {
				t.Errorf("DefaultParserEngine(%s) = %q, want anydoc when the binding is linked", ft, got)
			}
		}
		if got := types.DefaultParserEngine("csv"); got != "" {
			t.Errorf("DefaultParserEngine(csv) = %q, want empty so the Go simple reader stays default", got)
		}
		// anydoc claims pdf but cannot model one, so linking the binding must
		// not move PDFs off builtin. This branch is where that is observable.
		for _, ft := range []string{"pdf", ".PDF"} {
			if got := types.DefaultParserEngine(ft); got != "" {
				t.Errorf("DefaultParserEngine(%q) = %q, want empty so PDFs stay on builtin", ft, got)
			}
		}
		return
	}
	for _, ft := range []string{"pptx", "ppt", "dps"} {
		if got := types.DefaultParserEngine(ft); got != "markitdown" {
			t.Fatalf("DefaultParserEngine(%s) = %q, want markitdown when anydoc is unavailable", ft, got)
		}
	}
	for _, ft := range []string{"docx", "wps", "et"} {
		if got := types.DefaultParserEngine(ft); got != "" {
			t.Fatalf("DefaultParserEngine(%s) = %q, want empty when anydoc is unavailable", ft, got)
		}
	}
}

// The PDF exclusion only matters because anydoc still claims the type. If a
// future anydoc drops pdf, the exclusion becomes dead code and should go with
// it — this guard runs in every build, tagged or not.
func TestPreferAnydocSkipsPDF(t *testing.T) {
	if !anydoc.Supports("pdf", "") {
		t.Fatal("anydoc no longer claims pdf; drop the explicit exclusion in preferAnydocWhenAvailable")
	}
	for _, ft := range []string{"pdf", ".PDF", " Pdf "} {
		if got := preferAnydocWhenAvailable(ft); got != "" {
			t.Errorf("preferAnydocWhenAvailable(%q) = %q, want empty so PDFs stay on builtin", ft, got)
		}
	}
}

// Self-hosted MinerU parses xlsx natively since 3.1.0, so the engine must
// advertise it; the parser settings UI only offers an engine for a file type
// when the engine lists it (#4099). xls is deliberately not advertised: only
// the 4.x docs list it and the engine cannot detect the server version, so an
// older server would fail at parse time.
func TestMinerUEngineAdvertisesXlsxOnly(t *testing.T) {
	var found bool
	for _, engine := range ListAllEngines(true, nil, nil) {
		if engine.Name != MinerUEngineName {
			continue
		}
		found = true
		fileTypes := make(map[string]bool, len(engine.FileTypes))
		for _, fileType := range engine.FileTypes {
			fileTypes[fileType] = true
		}
		if !fileTypes["xlsx"] {
			t.Errorf("mineru engine file types do not include %q: %v", "xlsx", engine.FileTypes)
		}
		// Guard against re-adding xls without a way to detect the server version.
		if fileTypes["xls"] {
			t.Errorf("mineru engine must not advertise %q: %v", "xls", engine.FileTypes)
		}
		// Formats it already served must stay.
		for _, keep := range []string{"pdf", "docx", "pptx"} {
			if !fileTypes[keep] {
				t.Errorf("mineru engine dropped %q: %v", keep, engine.FileTypes)
			}
		}
	}
	if !found {
		t.Fatal("mineru engine not found")
	}
}
