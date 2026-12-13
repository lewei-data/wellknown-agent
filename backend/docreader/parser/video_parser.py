"""Video parser: metadata, scene-aware keyframes, embedded subtitles.

A video has no searchable text. This parser turns one into a compact document:

* a metadata table (duration, resolution, frame rate, codecs, audio track),
* a keyframe timeline — representative frames at scene changes plus frames
  spread over the whole timeline, each labelled with its timestamp so a reader
  can jump back to that moment,
* the text of an embedded subtitle track, when the file carries one.

Frame extraction prefers ``ffmpeg``/``ffprobe``: fast input seeking, subtitle
demuxing and rotation metadata. OpenCV is the fallback so the parser still
works in images without a system ffmpeg (the Python wheels bundle a decoder).

Keyframe selection is deliberately format-agnostic: every candidate frame is
fingerprinted as a small RGB image, consecutive fingerprints are compared, and
frames above the scene threshold are treated as cuts. RGB rather than grayscale
matters: a cut from a saturated red shot to a green one can keep almost the
same luminance, and a grayscale fingerprint would silently drop it. This keeps
the same behaviour for the ffmpeg and OpenCV paths and makes the selection
unit-testable without decoding a video.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from PIL import Image

from docreader.config import CONFIG
from docreader.models.document import Document
from docreader.parser.base_parser import BaseParser

logger = logging.getLogger(__name__)

# Video containers this parser accepts. Kept in sync with the Go engine
# declaration (internal/infrastructure/docparser/engines.go) and the import
# extension whitelist.
VIDEO_FILE_TYPES = ("mp4", "mov", "m4v", "mkv", "webm", "avi")

_FINGERPRINT_EDGE = 16
_BLACK_LEVEL = 12.0  # mean luminance below this is a fade/cut-to-black frame
_MIN_ANALYSIS_SECONDS = 1.0


@dataclass
class VideoInfo:
    """Container/stream facts read from ffprobe or OpenCV."""

    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    video_codec: str = ""
    bit_rate: int = 0
    audio_codec: str = ""
    audio_channels: int = 0
    audio_sample_rate: int = 0
    subtitle_streams: int = 0
    subtitle_languages: Tuple[str, ...] = ()
    size_bytes: int = 0

    @property
    def has_audio(self) -> bool:
        return bool(self.audio_codec)


@dataclass
class CandidateFrame:
    """One sampled frame, ready for selection."""

    timestamp: float
    data: bytes
    fingerprint: Tuple[int, ...]
    brightness: float


@dataclass
class Keyframe:
    """A selected frame plus why it was selected."""

    timestamp: float
    data: bytes
    score: float
    scene_cut: bool


def format_timestamp(seconds: float) -> str:
    """Format seconds as HH:MM:SS (hours are kept for long recordings).

    Floors rather than rounds: a cue or frame at 12.9s happened during the
    twelfth second, and a floored label never claims a later moment than the
    content actually shows.
    """
    total = max(0, int(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _human_size(size_bytes: int) -> str:
    if size_bytes <= 0:
        return ""
    value = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return ""


def _format_fps(fps: float) -> str:
    if fps <= 0:
        return ""
    if abs(fps - round(fps)) < 0.01:
        return f"{int(round(fps))} fps"
    return f"{fps:.2f} fps"


def _which(binary: str) -> str:
    return shutil.which(binary) or ""


def _run(cmd: Sequence[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        check=False,
    )


def _parse_rate(value: str) -> float:
    """Parse ffprobe's ``30000/1001`` style frame rate."""
    if not value:
        return 0.0
    try:
        if "/" in value:
            num, den = value.split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else 0.0
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _float(value: object, default: float = 0.0) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _int(value: object, default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def probe_with_ffprobe(path: str, ffprobe: str, timeout: float) -> Optional[VideoInfo]:
    """Read stream/format metadata with ffprobe. None when it cannot run."""
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        path,
    ]
    try:
        completed = _run(cmd, timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("ffprobe failed for %s: %s", path, exc)
        return None
    if completed.returncode != 0:
        logger.warning(
            "ffprobe exited %d for %s: %s",
            completed.returncode,
            path,
            completed.stderr.decode("utf-8", "replace")[:500],
        )
        return None
    try:
        payload = json.loads(completed.stdout.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return None

    fmt = payload.get("format") or {}
    streams = payload.get("streams") or []
    info = VideoInfo(
        duration=_float(fmt.get("duration")),
        bit_rate=_int(fmt.get("bit_rate")),
    )

    subtitle_languages: List[str] = []
    for stream in streams:
        codec_type = stream.get("codec_type")
        if codec_type == "video" and info.width == 0:
            width = _int(stream.get("width"))
            height = _int(stream.get("height"))
            # A phone recording stores landscape pixels plus a rotation flag;
            # report the orientation the viewer sees.
            rotation = 0
            for side_data in stream.get("side_data_list") or []:
                rotation = _int(side_data.get("rotation"), rotation)
            rotation = _int((stream.get("tags") or {}).get("rotate"), rotation)
            if abs(rotation) % 180 == 90:
                width, height = height, width
            info.width = width
            info.height = height
            info.fps = _parse_rate(stream.get("avg_frame_rate") or "")
            if info.fps <= 0:
                info.fps = _parse_rate(stream.get("r_frame_rate") or "")
            info.video_codec = str(stream.get("codec_name") or "")
            if info.duration <= 0:
                info.duration = _float(stream.get("duration"))
            if info.bit_rate <= 0:
                info.bit_rate = _int(stream.get("bit_rate"))
        elif codec_type == "audio" and not info.audio_codec:
            info.audio_codec = str(stream.get("codec_name") or "")
            info.audio_channels = _int(stream.get("channels"))
            info.audio_sample_rate = _int(stream.get("sample_rate"))
        elif codec_type == "subtitle":
            info.subtitle_streams += 1
            language = str((stream.get("tags") or {}).get("language") or "")
            if language:
                subtitle_languages.append(language)

    info.subtitle_languages = tuple(dict.fromkeys(subtitle_languages))
    return info


def probe_with_cv2(path: str) -> Optional[VideoInfo]:
    """Fallback metadata read through OpenCV."""
    try:
        import cv2  # noqa: F401  (import kept local so images without it still start)
    except ImportError:
        return None

    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        return None
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    finally:
        cap.release()

    duration = frames / fps if fps > 0 and frames > 0 else 0.0
    return VideoInfo(
        duration=duration,
        width=width,
        height=height,
        fps=fps,
    )


def _analysis_window(info: VideoInfo) -> float:
    """Seconds of the video to analyse (0 means the whole file)."""
    limit = float(CONFIG.video_max_duration_seconds or 0)
    if limit > 0 and info.duration > 0:
        return min(limit, info.duration)
    return info.duration


def _resize_frame(frame, max_edge: int):
    import cv2

    height, width = frame.shape[:2]
    longest = max(width, height)
    if longest <= max_edge or longest == 0:
        return frame
    scale = max_edge / float(longest)
    return cv2.resize(
        frame,
        (max(2, int(round(width * scale))), max(2, int(round(height * scale)))),
        interpolation=cv2.INTER_AREA,
    )


def extract_candidates_ffmpeg(
    path: str,
    workdir: str,
    duration: float,
    interval: float,
    max_edge: int,
    jpeg_quality: int,
) -> Optional[List[Tuple[float, bytes]]]:
    """Sample frames with one ffmpeg pass, returning (timestamp, JPEG).

    ``showinfo`` reports the timestamp of every frame that survives the
    filters, so labels follow the sampler even when the source is variable
    frame rate. ``round=up`` makes a sample taken exactly on a cut use the
    first frame of the new shot instead of the last frame of the old one;
    otherwise a two-second scene can be missed entirely at interval
    boundaries.
    """
    ffmpeg = _which("ffmpeg")
    if not ffmpeg:
        return None

    pattern = os.path.join(workdir, "candidate_%05d.jpg")
    qscale = max(2, min(31, int(round((100 - jpeg_quality) / 4.0))))
    scale = (
        f"scale='if(gt(iw,{max_edge}),{max_edge},iw)':"
        f"'if(gt(ih,{max_edge}),{max_edge},ih)':force_original_aspect_ratio=decrease"
    )
    vf = f"fps=1/{interval:.6g}:round=up,{scale},showinfo"
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "info",
        "-i",
        path,
        "-an",
        "-sn",
    ]
    if duration > 0:
        cmd += ["-t", f"{duration:.3f}"]
    else:
        # Unknown length: do not let a broken header turn into thousands of
        # candidate files. The interval already gives an approximate cap.
        cmd += ["-frames:v", str(int(CONFIG.video_max_candidates))]
    cmd += [
        "-vf",
        vf,
        # The fps filter already emits one frame per interval, so no
        # frame-rate conversion flag is needed (and -vsync is gone in
        # ffmpeg 8+, while -fps_mode is absent in older builds).
        "-q:v",
        str(qscale),
        "-y",
        pattern,
    ]

    try:
        completed = _run(cmd, float(CONFIG.video_ffmpeg_timeout_seconds))
    except subprocess.TimeoutExpired:
        logger.warning("ffmpeg frame extraction timed out for %s", path)
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("ffmpeg frame extraction failed for %s: %s", path, exc)
        return None

    if completed.returncode != 0:
        logger.warning(
            "ffmpeg exited %d for %s: %s",
            completed.returncode,
            path,
            completed.stderr.decode("utf-8", "replace")[-800:],
        )
        # Partial output can still be usable for truncated files.

    frame_paths = sorted(
        os.path.join(workdir, name)
        for name in os.listdir(workdir)
        if name.startswith("candidate_") and name.endswith(".jpg")
    )
    if not frame_paths:
        return None

    stderr = completed.stderr.decode("utf-8", "replace")
    times = [float(match) for match in re.findall(r"pts_time:\s*([0-9]+(?:\.[0-9]+)?)", stderr)]
    if len(times) != len(frame_paths):
        times = [index * interval for index in range(len(frame_paths))]
    # A container may start at a non-zero PTS; viewers still see the first
    # frame at 00:00:00, so shift the whole timeline to its first sample.
    if times:
        origin = times[0]
        times = [max(0.0, timestamp - origin) for timestamp in times]

    frames: List[Tuple[float, bytes]] = []
    for timestamp, frame_path in zip(times, frame_paths):
        try:
            with open(frame_path, "rb") as handle:
                frames.append((timestamp, handle.read()))
        except OSError:
            continue
    return frames or None


def extract_candidates_cv2(
    path: str,
    info: VideoInfo,
    duration: float,
    interval: float,
    max_edge: int,
    jpeg_quality: int,
) -> Optional[List[Tuple[float, bytes]]]:
    """Sample frames with OpenCV, seeking to each timestamp."""
    try:
        import cv2
    except ImportError:
        logger.warning("OpenCV is not installed; cannot decode video %s", path)
        return None

    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        cap.release()
        return None

    try:
        fps = info.fps or float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if duration <= 0:
            frames = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
            duration = frames / fps if fps > 0 else 0.0
        if duration <= 0:
            # Unknown length: read sequentially until EOF at the sample stride.
            return _read_sequential(cv2, cap, fps, interval, max_edge, jpeg_quality)

        timestamps: List[float] = []
        timestamp = 0.0
        while timestamp <= duration + 1e-6:
            timestamps.append(timestamp)
            timestamp += interval
        if not timestamps:
            timestamps = [0.0]

        frames_out: List[Tuple[float, bytes]] = []
        for timestamp in timestamps:
            cap.set(cv2.CAP_PROP_POS_MSEC, timestamp * 1000.0)
            ok, frame = cap.read()
            if not ok or frame is None:
                continue
            frame = _resize_frame(frame, max_edge)
            encoded, buffer = cv2.imencode(
                ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)]
            )
            if encoded:
                frames_out.append((timestamp, buffer.tobytes()))
        return frames_out or None
    finally:
        cap.release()


def _read_sequential(
    cv2, cap, fps: float, interval: float, max_edge: int, jpeg_quality: int
) -> Optional[List[Tuple[float, bytes]]]:
    """Read a video of unknown duration, keeping every Nth frame."""
    if fps <= 0:
        fps = 25.0
    stride = max(1, int(round(fps * interval)))
    frames_out: List[Tuple[float, bytes]] = []
    index = 0
    sampled = 0
    while True:
        ok, frame = cap.read()
        if not ok or frame is None:
            break
        if index % stride == 0:
            if sampled >= CONFIG.video_max_candidates:
                break
            resized = _resize_frame(frame, max_edge)
            encoded, buffer = cv2.imencode(
                ".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), int(jpeg_quality)]
            )
            if encoded:
                frames_out.append((index / fps, buffer.tobytes()))
                sampled += 1
        index += 1
    return frames_out or None


def fingerprint(jpeg_bytes: bytes) -> Tuple[Tuple[int, ...], float]:
    """Return a small RGB fingerprint and its mean luminance.

    RGB is intentional: a red-to-green cut can leave the luma plane nearly
    unchanged, and a grayscale fingerprint would then look static.
    """
    resampling = getattr(Image, "Resampling", Image)
    with Image.open(io.BytesIO(jpeg_bytes)) as image:
        rgb = image.convert("RGB").resize(
            (_FINGERPRINT_EDGE, _FINGERPRINT_EDGE), resampling.BILINEAR
        )
        pixels = tuple(rgb.tobytes())
    brightness = sum(
        0.299 * pixels[index] + 0.587 * pixels[index + 1] + 0.114 * pixels[index + 2]
        for index in range(0, len(pixels), 3)
    ) / float(_FINGERPRINT_EDGE * _FINGERPRINT_EDGE)
    return pixels, brightness


def mean_abs_diff(left: Sequence[int], right: Sequence[int]) -> float:
    """Mean absolute difference between two equal-length fingerprints."""
    if len(left) != len(right) or not left:
        return 0.0
    return sum(abs(a - b) for a, b in zip(left, right)) / float(len(left))


def select_keyframes(
    candidates: Sequence[CandidateFrame],
    max_frames: int,
    scene_threshold: float,
    dedupe_threshold: float,
) -> List[Keyframe]:
    """Pick representative frames from sampled candidates.

    Selection combines three rules so the timeline stays useful at any length:

    1. the first frame always anchors the timeline;
    2. the timeline is split into ``max_frames`` buckets and each bucket
       contributes its most distinctive frame, so quiet stretches still get
       coverage;
    3. frames at or above the scene threshold are treated as cuts and kept in
       preference to bucket picks.

    Frames that look identical to their predecessor (mean difference below
    ``dedupe_threshold``) and are not cuts are dropped, which stops a static
    shot from filling the budget with duplicates.
    """
    if not candidates or max_frames <= 0:
        return []

    scores: List[float] = [0.0]
    for index in range(1, len(candidates)):
        scores.append(
            mean_abs_diff(
                candidates[index - 1].fingerprint, candidates[index].fingerprint
            )
        )
    cuts = {
        index
        for index in range(1, len(candidates))
        if scores[index] >= scene_threshold
    }
    bright_exists = any(c.brightness >= _BLACK_LEVEL for c in candidates)

    selected = {0}
    total = len(candidates)
    if max_frames <= 1:
        return [
            Keyframe(
                timestamp=candidates[0].timestamp,
                data=candidates[0].data,
                score=0.0,
                scene_cut=False,
            )
        ]
    # The opening frame already anchors the first bucket, so coverage uses the
    # remaining budget; otherwise the set could exceed max_frames by one.
    bucket_count = min(max_frames - 1, total)
    for bucket in range(bucket_count):
        start = bucket * total // bucket_count
        end = max(start + 1, (bucket + 1) * total // bucket_count)
        indexes = [
            index
            for index in range(start, end)
            if candidates[index].brightness >= _BLACK_LEVEL or not bright_exists
        ]
        if not indexes:
            indexes = list(range(start, end))
        selected.add(max(indexes, key=lambda index: (scores[index], -index)))

    if len(selected) < max_frames:
        for index in sorted(cuts, key=lambda index: (-scores[index], index)):
            if len(selected) >= max_frames:
                break
            selected.add(index)

    ordered = sorted(selected)
    if bright_exists:
        bright_ordered = [
            index for index in ordered if candidates[index].brightness >= _BLACK_LEVEL
        ]
        if bright_ordered:
            ordered = bright_ordered

    kept: List[int] = []
    for index in ordered:
        if not kept:
            kept.append(index)
            continue
        previous = kept[-1]
        is_cut = index in cuts
        if (
            not is_cut
            and index != 0
            and mean_abs_diff(
                candidates[previous].fingerprint, candidates[index].fingerprint
            )
            < dedupe_threshold
        ):
            # Near-duplicate: keep whichever carries the stronger transition,
            # but never displace the opening frame.
            if scores[index] > scores[previous] and previous != 0:
                kept[-1] = index
            continue
        kept.append(index)

    if not kept:
        kept = [0]

    return [
        Keyframe(
            timestamp=candidates[index].timestamp,
            data=candidates[index].data,
            score=scores[index],
            scene_cut=index in cuts,
        )
        for index in kept
    ]


def _parse_srt_timestamp(value: str) -> Optional[float]:
    match = re.match(r"\s*(\d+):(\d{2}):(\d{2})[,.](\d{1,3})", value)
    if not match:
        return None
    hours, minutes, seconds, fraction = match.groups()
    return (
        int(hours) * 3600
        + int(minutes) * 60
        + int(seconds)
        + int(fraction.ljust(3, "0")) / 1000.0
    )


def parse_srt(text: str, max_cues: int = 400) -> List[Tuple[float, str]]:
    """Parse SRT cues into (start_seconds, single-line text)."""
    cues: List[Tuple[float, str]] = []
    blocks = re.split(r"\r?\n\r?\n+", text.strip())
    for block in blocks:
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        timing_index = 0
        if "-->" not in lines[0] and len(lines) > 1:
            timing_index = 1
        if timing_index >= len(lines) or "-->" not in lines[timing_index]:
            continue
        start_raw = lines[timing_index].split("-->", 1)[0]
        start = _parse_srt_timestamp(start_raw)
        if start is None:
            continue
        body = " ".join(lines[timing_index + 1 :])
        body = re.sub(r"<[^>]+>", "", body)
        body = re.sub(r"\{\\[^}]+\}", "", body)
        # ASS hard/soft line breaks survive the SRT conversion as literal \N.
        body = body.replace("\\N", " ").replace("\\n", " ")
        body = re.sub(r"\s+", " ", body).strip()
        if not body:
            continue
        if cues and cues[-1][1] == body:
            continue
        cues.append((start, body))
        if len(cues) >= max_cues:
            break
    return cues


def extract_subtitles(
    path: str, ffmpeg: str, timeout: float, max_cues: int = 400
) -> List[Tuple[float, str]]:
    """Extract the first embedded subtitle track as SRT cues."""
    if not ffmpeg:
        return []
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-v",
        "error",
        "-i",
        path,
        "-map",
        "0:s:0",
        "-f",
        "srt",
        "-",
    ]
    try:
        completed = _run(cmd, timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("subtitle extraction failed for %s: %s", path, exc)
        return []
    if completed.returncode != 0 or not completed.stdout.strip():
        return []
    return parse_srt(completed.stdout.decode("utf-8", "replace"), max_cues=max_cues)


def _safe_slug(value: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "_", value or "").strip("._-")
    return (slug or "video")[:48]


def _render_markdown(
    file_name: str,
    info: VideoInfo,
    keyframes: Sequence[Tuple[Keyframe, str]],
    subtitles: Sequence[Tuple[float, str]],
    analyzed_seconds: float,
) -> str:
    """Build the searchable Markdown document.

    ``keyframes`` pairs every selected frame with the image reference that
    already exists in ``Document.images``.
    """
    name = (file_name or "video").replace("\r", " ").replace("\n", " ")
    lines: List[str] = [f"# 视频：{name}", ""]

    rows: List[Tuple[str, str]] = []
    if info.duration > 0:
        rows.append(("时长", format_timestamp(info.duration)))
    if info.width and info.height:
        rows.append(("分辨率", f"{info.width}×{info.height}"))
    if info.fps > 0:
        rows.append(("帧率", _format_fps(info.fps)))
    if info.video_codec:
        rows.append(("视频编码", info.video_codec))
    if info.has_audio:
        audio = info.audio_codec
        if info.audio_channels:
            audio += f" · {info.audio_channels} 声道"
        if info.audio_sample_rate:
            audio += f" · {info.audio_sample_rate / 1000:.1f} kHz"
        rows.append(("音轨", audio))
    else:
        rows.append(("音轨", "无"))
    if info.bit_rate > 0:
        rows.append(("码率", f"{info.bit_rate / 1_000_000:.2f} Mbps"))
    if info.size_bytes > 0:
        rows.append(("文件大小", _human_size(info.size_bytes)))
    if keyframes:
        cuts = sum(1 for keyframe, _ in keyframes if keyframe.scene_cut)
        rows.append(("关键帧", f"{len(keyframes)} 张（场景切换 {cuts} 张）"))
    if subtitles:
        languages = [
            language
            for language in info.subtitle_languages
            if language.lower() not in ("und", "unknown")
        ]
        language_suffix = f" · {', '.join(languages)}" if languages else ""
        rows.append(("内嵌字幕", f"{len(subtitles)} 条{language_suffix}"))

    lines += ["| 属性 | 值 |", "| --- | --- |"]
    for key, value in rows:
        lines.append(f"| {key} | {value} |")
    lines.append("")

    if analyzed_seconds > 0 and info.duration > 0 and analyzed_seconds + 1 < info.duration:
        lines.append(
            f"> 仅分析了前 {format_timestamp(analyzed_seconds)}，"
            f"其余 {format_timestamp(info.duration - analyzed_seconds)} 未生成关键帧。"
        )
        lines.append("")

    if keyframes:
        lines += ["## 关键帧时间轴", ""]
        for keyframe, ref_path in keyframes:
            stamp = format_timestamp(keyframe.timestamp)
            reason = "场景切换" if keyframe.scene_cut else "间隔采样"
            if keyframe.timestamp <= 0.5:
                reason = "起始帧"
            lines += [
                f"### {stamp} · {reason}",
                "",
                f"![关键帧 {stamp}]({ref_path})",
                "",
            ]
    else:
        lines += ["## 关键帧时间轴", "", "未能从该视频中提取到关键帧。", ""]

    if subtitles:
        lines += ["## 内嵌字幕", ""]
        for start, text in subtitles:
            lines.append(f"- `{format_timestamp(start)}` {text}")
        lines.append("")

    return "\n".join(lines).strip() + "\n"


class VideoParser(BaseParser):
    """Parse a video into a timestamped keyframe timeline."""

    def parse_into_text(self, content: bytes) -> Document:
        file_type = (self.file_type or "").lower().lstrip(".")
        safe_type = re.sub(r"[^a-z0-9]", "", file_type) or "mp4"
        suffix = f".{safe_type}"
        logger.info(
            "Parsing video file=%s, type=%s, size=%d bytes",
            self.file_name,
            file_type,
            len(content),
        )

        with tempfile.TemporaryDirectory(prefix="docreader-video-") as workdir:
            path = os.path.join(workdir, f"source{suffix}")
            with open(path, "wb") as handle:
                handle.write(content)

            ffprobe = _which("ffprobe")
            timeout = float(CONFIG.video_ffmpeg_timeout_seconds)
            info: Optional[VideoInfo] = None
            if ffprobe:
                info = probe_with_ffprobe(path, ffprobe, timeout)
            if info is None or info.duration <= 0 or info.fps <= 0 or info.width == 0:
                # ffprobe can be absent, or a stream can omit duration/fps.
                # OpenCV fills those gaps without changing what ffprobe read.
                fallback = probe_with_cv2(path)
                if fallback is not None:
                    if info is None:
                        info = fallback
                    else:
                        info.width = info.width or fallback.width
                        info.height = info.height or fallback.height
                        info.fps = info.fps or fallback.fps
                        info.duration = info.duration or fallback.duration
            if info is not None:
                info.size_bytes = len(content)

            if info is None or (info.width == 0 and info.height == 0):
                raise ValueError(
                    "未找到可解析的视频流：文件可能只有音频轨、已损坏，"
                    "或运行环境缺少 ffmpeg/OpenCV 解码器"
                )

            analyzed = _analysis_window(info)
            interval = float(CONFIG.video_sample_interval_seconds)
            if info.duration > 0:
                # Cap the candidate count for long files instead of decoding
                # thousands of frames we would only discard later.
                interval = max(
                    interval,
                    info.duration / float(max(1, CONFIG.video_max_candidates)),
                )
            interval = max(interval, _MIN_ANALYSIS_SECONDS)

            candidates_raw = extract_candidates_ffmpeg(
                path,
                workdir,
                analyzed,
                interval,
                int(CONFIG.video_max_edge),
                int(CONFIG.video_jpeg_quality),
            )
            if not candidates_raw:
                candidates_raw = extract_candidates_cv2(
                    path,
                    info,
                    analyzed,
                    interval,
                    int(CONFIG.video_max_edge),
                    int(CONFIG.video_jpeg_quality),
                )
            if not candidates_raw:
                raise ValueError(
                    "未能从视频中解码出帧：文件可能损坏，或环境缺少 ffmpeg/OpenCV 解码器"
                )

            candidates: List[CandidateFrame] = []
            for timestamp, data in candidates_raw:
                try:
                    pixels, brightness = fingerprint(data)
                except Exception as exc:  # noqa: BLE001 - one bad frame must not fail the file
                    logger.warning("Skipping undecodable candidate frame: %s", exc)
                    continue
                candidates.append(
                    CandidateFrame(
                        timestamp=timestamp,
                        data=data,
                        fingerprint=pixels,
                        brightness=brightness,
                    )
                )
            if not candidates:
                raise ValueError("视频帧无法解码为图片，未生成关键帧")

            keyframes = select_keyframes(
                candidates,
                int(CONFIG.video_max_frames),
                float(CONFIG.video_scene_threshold),
                float(CONFIG.video_dedupe_threshold),
            )

            slug = _safe_slug(os.path.splitext(self.file_name or "video")[0])
            images: Dict[str, str] = {}
            keyframes_with_refs: List[Tuple[Keyframe, str]] = []
            for keyframe in keyframes:
                # Milliseconds keep the reference unique even for 1s sampling,
                # and the timestamp is readable in logs.
                millis = int(round(keyframe.timestamp * 1000))
                ref_path = f"keyframes/{slug}_{millis:09d}_{uuid.uuid4().hex[:6]}.jpg"
                images[ref_path] = base64.b64encode(keyframe.data).decode("ascii")
                keyframes_with_refs.append((keyframe, ref_path))

            subtitles: List[Tuple[float, str]] = []
            if CONFIG.video_extract_subtitles and info.subtitle_streams > 0:
                subtitles = extract_subtitles(path, _which("ffmpeg"), timeout)

            markdown = _render_markdown(
                self.file_name or f"video.{file_type or 'mp4'}",
                info,
                keyframes_with_refs,
                subtitles,
                analyzed,
            )

            metadata = {
                "media_type": "video",
                "duration_seconds": f"{info.duration:.1f}",
                "width": str(info.width),
                "height": str(info.height),
                "fps": f"{info.fps:.3f}",
                "video_codec": info.video_codec,
                "audio_codec": info.audio_codec,
                "keyframe_count": str(len(keyframes)),
                "scene_cut_count": str(sum(1 for k in keyframes if k.scene_cut)),
                "subtitle_cue_count": str(len(subtitles)),
            }

        logger.info(
            "Video parsed: %d keyframes (%d scene cuts), %d subtitle cues",
            len(keyframes),
            sum(1 for keyframe in keyframes if keyframe.scene_cut),
            len(subtitles),
        )
        return Document(content=markdown, images=images, metadata=metadata)
