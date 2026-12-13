import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, Iterable, Optional, Tuple

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


def _get_first_env(keys: Iterable[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return (value, key) for the first existing env var in keys."""
    for k in keys:
        if k in os.environ:
            return os.environ.get(k), k
    return None, None


def _get_str(keys: Iterable[str], default: str = "") -> str:
    v, _ = _get_first_env(keys)
    return default if v is None else str(v)


def _get_int(keys: Iterable[str], default: int) -> int:
    v, _ = _get_first_env(keys)
    if v is None or str(v).strip() == "":
        return default
    try:
        return int(str(v).strip())
    except Exception:
        return default


def _get_bool(keys: Iterable[str], default: bool) -> bool:
    v, _ = _get_first_env(keys)
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip().lower() in {"1", "true", "yes", "y", "on"}


def _get_float(keys: Iterable[str], default: float) -> float:
    v, _ = _get_first_env(keys)
    if v is None or str(v).strip() == "":
        return default
    try:
        return float(str(v).strip())
    except Exception:
        return default


def _clamped_int(key: str, default: int, minimum: int, maximum: int) -> int:
    value = _get_int([key], default)
    if value < minimum or value > maximum:
        logger.warning("%s must be between %d and %d; using %d", key, minimum, maximum, default)
        return default
    return value


def _clamped_float(key: str, default: float, minimum: float, maximum: float) -> float:
    value = _get_float([key], default)
    if value < minimum or value > maximum:
        logger.warning("%s must be between %s and %s; using %s", key, minimum, maximum, default)
        return default
    return value


def _positive_int(key: str, default: int) -> int:
    value = _get_int([key], default)
    if value <= 0:
        logger.warning("%s must be positive; using %d", key, default)
        return default
    return value


def _mask_secret(v: str) -> str:
    if not v:
        return ""
    if len(v) <= 6:
        return "***"
    return f"{v[:2]}***{v[-2:]}"


@dataclass(frozen=True)
class DocReaderConfig:
    # gRPC
    grpc_max_workers: int
    grpc_max_file_size_mb: int
    grpc_port: int

    # Parser
    docx_max_pages: int
    markitdown_max_workers: int
    odl_max_workers: int
    odl_hybrid: str
    odl_hybrid_url: str
    odl_hybrid_mode: str
    odl_hybrid_fallback: bool
    odl_markdown_with_html: bool
    html_main_content: bool
    pdf_render_max_workers: int
    pdf_render_parallelism: int
    pdf_render_dpi: int
    pdf_jpeg_quality: int
    pdf_render_max_edge: int

    # Video keyframe extraction. A video becomes text only through its
    # keyframe timeline, so these bounds decide how much of it is indexed.
    video_max_frames: int
    video_sample_interval_seconds: float
    video_scene_threshold: float
    video_dedupe_threshold: float
    video_max_candidates: int
    video_max_edge: int
    video_jpeg_quality: int
    video_max_duration_seconds: int
    video_extract_subtitles: bool
    video_ffmpeg_timeout_seconds: int

    # Optional image preprocessing, isolated from the parser workers.
    preprocess_max_workers: int
    preprocess_timeout_seconds: int
    preprocess_threads: int
    preprocess_memory_mb: int
    preprocess_max_pixels: int
    preprocess_max_edge: int
    preprocess_probe_edge: int

    # Proxy
    external_http_proxy: str
    external_https_proxy: str

    # Temp image output directory (shared with Go app via volume, local mode fallback)
    image_output_dir: str

    @property
    def grpc_max_message_size_bytes(self) -> int:
        # Same bounded envelope allowance as the app's HTTP upload and gRPC
        # client. The configured file limit still applies to raw file bytes.
        return self.grpc_max_file_size_mb + (1 << 20)


def load_config() -> DocReaderConfig:
    """Load config from environment variables (lightweight version)."""

    grpc_max_workers = _get_int(["DOCREADER_GRPC_MAX_WORKERS", "GRPC_MAX_WORKERS"], 4)
    grpc_max_file_size_mb = (
        _get_int(["DOCREADER_GRPC_MAX_FILE_SIZE_MB", "MAX_FILE_SIZE_MB"], 500)
        * 1024
        * 1024
    )
    grpc_port = _get_int(["DOCREADER_GRPC_PORT", "PORT"], 50051)
    docx_max_pages = _get_int(["DOCREADER_DOCX_MAX_PAGES"], 0)
    markitdown_max_workers = _get_int(["DOCREADER_MARKITDOWN_MAX_WORKERS"], 1)
    odl_max_workers = _get_int(["DOCREADER_ODL_MAX_WORKERS"], 1)
    odl_hybrid = _get_str(["DOCREADER_ODL_HYBRID"], "off")
    odl_hybrid_url = _get_str(
        ["DOCREADER_ODL_HYBRID_URL"],
        "http://127.0.0.1:5002",
    )
    odl_hybrid_mode = _get_str(["DOCREADER_ODL_HYBRID_MODE"], "auto")
    odl_hybrid_fallback = _get_bool(["DOCREADER_ODL_HYBRID_FALLBACK"], False)
    odl_markdown_with_html = _get_bool(
        ["DOCREADER_ODL_MARKDOWN_WITH_HTML"], False
    )
    # Index only the main content of an uploaded HTML file, the way the URL
    # import path already does (trafilatura with a full-page fallback). It is
    # off by default on purpose, so upgrading never changes what a knowledge
    # base indexes for documents it already ingests: with it off every
    # uploaded HTML file is converted in full, exactly as before.
    html_main_content = _get_bool(["DOCREADER_HTML_MAIN_CONTENT"], False)
    pdf_render_max_workers = _get_int(["DOCREADER_PDF_RENDER_MAX_WORKERS"], 1)
    # Intra-document render parallelism: how many worker processes render the
    # scanned pages of a SINGLE PDF in parallel. pdfium is not thread-safe, so
    # page rendering is fanned out across processes (each opens its own
    # document). A large scanned PDF rendered serially can take >1h on
    # CPU-constrained containers; this is the main lever to cut that wall time.
    # Default scales with CPU count but is capped so we don't oversubscribe.
    _cpu = os.cpu_count() or 1
    pdf_render_parallelism = _get_int(
        ["DOCREADER_PDF_RENDER_PARALLELISM"], max(1, min(4, _cpu))
    )
    pdf_render_dpi = _get_int(["DOCREADER_PDF_RENDER_DPI"], 200)
    pdf_jpeg_quality = _get_int(["DOCREADER_PDF_JPEG_QUALITY"], 85)
    # Cap the long edge (px) of rendered/extracted page images. Without this,
    # PDFs declaring very large page boxes render to 100+ MP JPEGs that blow the
    # gRPC message limit (and are far higher-res than OCR needs). ~2000px keeps
    # dense CJK text legible for OCR while keeping page images well under ~1MB.
    pdf_render_max_edge = _get_int(["DOCREADER_PDF_RENDER_MAX_EDGE"], 2000)

    # Video defaults target "index a meeting recording / product clip" rather
    # than frame-dump it: at most 12 representative frames, sampled every two
    # seconds (coarsened automatically for long videos), scene cuts scored on a
    # 32x32 grayscale fingerprint.
    video_max_frames = _clamped_int("DOCREADER_VIDEO_MAX_FRAMES", 12, 1, 48)
    video_sample_interval_seconds = _clamped_float(
        "DOCREADER_VIDEO_SAMPLE_INTERVAL_SECONDS", 2.0, 1.0, 120.0
    )
    video_scene_threshold = _clamped_float(
        "DOCREADER_VIDEO_SCENE_THRESHOLD", 25.0, 1.0, 255.0
    )
    video_dedupe_threshold = _clamped_float(
        "DOCREADER_VIDEO_DEDUPE_THRESHOLD", 4.0, 0.0, 255.0
    )
    video_max_candidates = _clamped_int("DOCREADER_VIDEO_MAX_CANDIDATES", 240, 12, 2000)
    video_max_edge = _clamped_int("DOCREADER_VIDEO_MAX_EDGE", 1280, 320, 3840)
    video_jpeg_quality = _clamped_int("DOCREADER_VIDEO_JPEG_QUALITY", 85, 40, 100)
    video_max_duration_seconds = _get_int(["DOCREADER_VIDEO_MAX_DURATION_SECONDS"], 0)
    if video_max_duration_seconds < 0:
        logger.warning("DOCREADER_VIDEO_MAX_DURATION_SECONDS must be >= 0; using 0")
        video_max_duration_seconds = 0
    video_extract_subtitles = _get_bool(["DOCREADER_VIDEO_EXTRACT_SUBTITLES"], True)
    video_ffmpeg_timeout_seconds = _clamped_int(
        "DOCREADER_VIDEO_FFMPEG_TIMEOUT_SECONDS", 600, 30, 7200
    )

    external_http_proxy = _get_str(
        ["DOCREADER_EXTERNAL_HTTP_PROXY", "EXTERNAL_HTTP_PROXY"], ""
    )
    external_https_proxy = _get_str(
        ["DOCREADER_EXTERNAL_HTTPS_PROXY", "EXTERNAL_HTTPS_PROXY"], ""
    )

    image_output_dir = _get_str(
        ["DOCREADER_IMAGE_OUTPUT_DIR", "IMAGE_OUTPUT_DIR"], "/tmp/docreader"
    )

    return DocReaderConfig(
        grpc_max_workers=grpc_max_workers,
        grpc_max_file_size_mb=grpc_max_file_size_mb,
        grpc_port=grpc_port,
        docx_max_pages=docx_max_pages,
        markitdown_max_workers=markitdown_max_workers,
        odl_max_workers=odl_max_workers,
        odl_hybrid=odl_hybrid,
        odl_hybrid_url=odl_hybrid_url,
        odl_hybrid_mode=odl_hybrid_mode,
        odl_hybrid_fallback=odl_hybrid_fallback,
        odl_markdown_with_html=odl_markdown_with_html,
        html_main_content=html_main_content,
        pdf_render_max_workers=pdf_render_max_workers,
        pdf_render_parallelism=pdf_render_parallelism,
        pdf_render_dpi=pdf_render_dpi,
        pdf_jpeg_quality=pdf_jpeg_quality,
        pdf_render_max_edge=pdf_render_max_edge,
        video_max_frames=video_max_frames,
        video_sample_interval_seconds=video_sample_interval_seconds,
        video_scene_threshold=video_scene_threshold,
        video_dedupe_threshold=video_dedupe_threshold,
        video_max_candidates=video_max_candidates,
        video_max_edge=video_max_edge,
        video_jpeg_quality=video_jpeg_quality,
        video_max_duration_seconds=video_max_duration_seconds,
        video_extract_subtitles=video_extract_subtitles,
        video_ffmpeg_timeout_seconds=video_ffmpeg_timeout_seconds,
        preprocess_max_workers=_positive_int("DOCREADER_PREPROCESS_MAX_WORKERS", 1),
        preprocess_timeout_seconds=_positive_int("DOCREADER_PREPROCESS_TIMEOUT_SECONDS", 30),
        preprocess_threads=_positive_int("DOCREADER_PREPROCESS_THREADS", 2),
        preprocess_memory_mb=_positive_int("DOCREADER_PREPROCESS_MEMORY_MB", 2048),
        preprocess_max_pixels=_positive_int("DOCREADER_PREPROCESS_MAX_PIXELS", 16_000_000),
        preprocess_max_edge=_positive_int("DOCREADER_PREPROCESS_MAX_EDGE", 2000),
        preprocess_probe_edge=_positive_int("DOCREADER_PREPROCESS_PROBE_EDGE", 2000),
        external_http_proxy=external_http_proxy,
        external_https_proxy=external_https_proxy,
        image_output_dir=image_output_dir,
    )


CONFIG = load_config()


def dump_config(mask_secrets: bool = True) -> Dict[str, Any]:
    cfg = CONFIG
    d: Dict[str, Any] = {
        "DOCREADER_GRPC_MAX_WORKERS": cfg.grpc_max_workers,
        "DOCREADER_GRPC_MAX_FILE_SIZE_MB": cfg.grpc_max_file_size_mb // (1024 * 1024),
        "DOCREADER_GRPC_PORT": cfg.grpc_port,
        "DOCREADER_DOCX_MAX_PAGES": cfg.docx_max_pages,
        "DOCREADER_MARKITDOWN_MAX_WORKERS": cfg.markitdown_max_workers,
        "DOCREADER_ODL_MAX_WORKERS": cfg.odl_max_workers,
        "DOCREADER_ODL_HYBRID": cfg.odl_hybrid,
        "DOCREADER_ODL_HYBRID_URL": cfg.odl_hybrid_url,
        "DOCREADER_ODL_HYBRID_MODE": cfg.odl_hybrid_mode,
        "DOCREADER_ODL_HYBRID_FALLBACK": cfg.odl_hybrid_fallback,
        "DOCREADER_ODL_MARKDOWN_WITH_HTML": cfg.odl_markdown_with_html,
        "DOCREADER_HTML_MAIN_CONTENT": cfg.html_main_content,
        "DOCREADER_PDF_RENDER_MAX_WORKERS": cfg.pdf_render_max_workers,
        "DOCREADER_PDF_RENDER_PARALLELISM": cfg.pdf_render_parallelism,
        "DOCREADER_PDF_RENDER_DPI": cfg.pdf_render_dpi,
        "DOCREADER_PDF_JPEG_QUALITY": cfg.pdf_jpeg_quality,
        "DOCREADER_PDF_RENDER_MAX_EDGE": cfg.pdf_render_max_edge,
        "DOCREADER_VIDEO_MAX_FRAMES": cfg.video_max_frames,
        "DOCREADER_VIDEO_SAMPLE_INTERVAL_SECONDS": cfg.video_sample_interval_seconds,
        "DOCREADER_VIDEO_SCENE_THRESHOLD": cfg.video_scene_threshold,
        "DOCREADER_VIDEO_DEDUPE_THRESHOLD": cfg.video_dedupe_threshold,
        "DOCREADER_VIDEO_MAX_CANDIDATES": cfg.video_max_candidates,
        "DOCREADER_VIDEO_MAX_EDGE": cfg.video_max_edge,
        "DOCREADER_VIDEO_JPEG_QUALITY": cfg.video_jpeg_quality,
        "DOCREADER_VIDEO_MAX_DURATION_SECONDS": cfg.video_max_duration_seconds,
        "DOCREADER_VIDEO_EXTRACT_SUBTITLES": cfg.video_extract_subtitles,
        "DOCREADER_VIDEO_FFMPEG_TIMEOUT_SECONDS": cfg.video_ffmpeg_timeout_seconds,
        "DOCREADER_PREPROCESS_MAX_WORKERS": cfg.preprocess_max_workers,
        "DOCREADER_PREPROCESS_TIMEOUT_SECONDS": cfg.preprocess_timeout_seconds,
        "DOCREADER_PREPROCESS_THREADS": cfg.preprocess_threads,
        "DOCREADER_PREPROCESS_MEMORY_MB": cfg.preprocess_memory_mb,
        "DOCREADER_PREPROCESS_MAX_PIXELS": cfg.preprocess_max_pixels,
        "DOCREADER_PREPROCESS_MAX_EDGE": cfg.preprocess_max_edge,
        "DOCREADER_PREPROCESS_PROBE_EDGE": cfg.preprocess_probe_edge,
        "DOCREADER_EXTERNAL_HTTP_PROXY": cfg.external_http_proxy,
        "DOCREADER_EXTERNAL_HTTPS_PROXY": cfg.external_https_proxy,
        "DOCREADER_IMAGE_OUTPUT_DIR": cfg.image_output_dir,
    }
    return d


def print_config() -> None:
    d = dump_config(mask_secrets=True)
    logger.info("DocReader env/config (effective values):")
    for k in sorted(d.keys()):
        logger.info("%s=%s", k, d[k])
