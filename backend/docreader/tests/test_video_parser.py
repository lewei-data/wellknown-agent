"""Tests for the video parser: keyframe selection, timestamps, Markdown shape."""

import os
import shutil
import tempfile
import unittest

from docreader.parser.registry import BUILTIN_ENGINE, registry
from docreader.parser.video_parser import (
    VIDEO_FILE_TYPES,
    CandidateFrame,
    VideoInfo,
    VideoParser,
    extract_candidates_ffmpeg,
    fingerprint,
    format_timestamp,
    parse_srt,
    select_keyframes,
)


def _candidate(timestamp: float, shade: int) -> CandidateFrame:
    """Build a candidate whose fingerprint is one flat 32x32 grey level."""
    pixels = tuple([shade] * (32 * 32))
    return CandidateFrame(
        timestamp=timestamp,
        data=b"jpeg",
        fingerprint=pixels,
        brightness=float(shade),
    )


def _encode_jpeg(shade: int) -> bytes:
    from PIL import Image

    image = Image.new("L", (64, 36), shade)
    with tempfile.SpooledTemporaryFile() as buffer:
        image.save(buffer, format="JPEG")
        buffer.seek(0)
        return buffer.read()


class TimestampTest(unittest.TestCase):
    def test_formats_hours_minutes_seconds(self):
        self.assertEqual("00:00:00", format_timestamp(0))
        self.assertEqual("00:01:05", format_timestamp(65.9))
        self.assertEqual("01:02:05", format_timestamp(3725.4))

    def test_negative_values_are_clamped(self):
        self.assertEqual("00:00:00", format_timestamp(-3))


class KeyframeSelectionTest(unittest.TestCase):
    def test_first_frame_anchors_the_timeline(self):
        frames = [_candidate(index * 2.0, 40 + index * 10) for index in range(6)]
        selected = select_keyframes(frames, max_frames=4, scene_threshold=25, dedupe_threshold=0)
        self.assertEqual(0.0, selected[0].timestamp)
        self.assertLessEqual(len(selected), 4)

    def test_scene_cut_is_kept_and_labelled(self):
        static = [_candidate(index * 2.0, 20) for index in range(5)]
        cut = [_candidate(10.0 + index * 2.0, 220) for index in range(5)]
        selected = select_keyframes(
            static + cut, max_frames=4, scene_threshold=25, dedupe_threshold=2
        )
        cut_frames = [frame for frame in selected if frame.scene_cut]
        self.assertTrue(any(abs(frame.timestamp - 10.0) < 0.01 for frame in cut_frames))

    def test_static_video_does_not_fill_the_budget_with_duplicates(self):
        frames = [_candidate(index * 2.0, 128) for index in range(20)]
        selected = select_keyframes(
            frames, max_frames=12, scene_threshold=25, dedupe_threshold=4
        )
        self.assertEqual(1, len(selected))

    def test_respects_max_frames_on_busy_video(self):
        frames = [_candidate(index * 2.0, (index * 37) % 255) for index in range(30)]
        selected = select_keyframes(
            frames, max_frames=6, scene_threshold=25, dedupe_threshold=2
        )
        self.assertLessEqual(len(selected), 6)
        self.assertGreaterEqual(len(selected), 2)

    def test_never_exceeds_budget_even_without_deduping(self):
        frames = [_candidate(index * 2.0, (40 + index * 31) % 255) for index in range(30)]
        for budget in (1, 2, 5, 12):
            with self.subTest(budget=budget):
                selected = select_keyframes(
                    frames, max_frames=budget, scene_threshold=25, dedupe_threshold=0
                )
                self.assertLessEqual(len(selected), budget)
                self.assertEqual(0.0, selected[0].timestamp)

    def test_frames_stay_in_chronological_order(self):
        frames = [_candidate(index * 2.0, (index * 53) % 255) for index in range(10)]
        selected = select_keyframes(
            frames, max_frames=5, scene_threshold=20, dedupe_threshold=1
        )
        timestamps = [frame.timestamp for frame in selected]
        self.assertEqual(sorted(timestamps), timestamps)


class SubtitleTest(unittest.TestCase):
    def test_parses_cues_and_strips_markup(self):
        srt = (
            "1\n00:00:01,000 --> 00:00:03,000\n你好\n\n"
            "2\n00:00:04,500 --> 00:00:06,000\n<i>第二句</i>\n"
            "同一行\n\n"
            "3\n00:00:06,000 --> 00:00:08,000\n<font color=\"red\">第三句</font>\n"
        )
        cues = parse_srt(srt)
        self.assertEqual([1.0, 4.5, 6.0], [round(cue[0], 2) for cue in cues])
        self.assertEqual("你好", cues[0][1])
        self.assertEqual("第二句 同一行", cues[1][1])
        self.assertEqual("第三句", cues[2][1])

    def test_ignores_malformed_blocks(self):
        self.assertEqual([], parse_srt("not a cue\n\n00:00:xx --> 00:00:02\nx"))


class MarkdownTest(unittest.TestCase):
    def test_markdown_references_every_keyframe(self):
        from docreader.parser.video_parser import Keyframe, _render_markdown

        info = VideoInfo(
            duration=65.0,
            width=1920,
            height=1080,
            fps=29.97,
            video_codec="h264",
            audio_codec="aac",
            audio_channels=2,
            audio_sample_rate=44100,
        )
        keyframes = [
            (Keyframe(0.0, b"x", 0.0, False), "keyframes/clip_000000000_aaaaaa.jpg"),
            (Keyframe(12.0, b"x", 40.0, True), "keyframes/clip_000012000_bbbbbb.jpg"),
        ]
        markdown = _render_markdown("clip.mp4", info, keyframes, [(1.0, "你好")], 65.0)
        self.assertIn("# 视频：clip.mp4", markdown)
        self.assertIn("| 时长 | 00:01:05 |", markdown)
        self.assertIn("| 分辨率 | 1920×1080 |", markdown)
        self.assertIn("### 00:00:12 · 场景切换", markdown)
        for _, ref in keyframes:
            self.assertIn(f"]({ref})", markdown)
            self.assertIn(os.path.basename(ref).split("_")[0], markdown)
        self.assertIn("`00:00:01` 你好", markdown)
        self.assertIn("内嵌字幕", markdown)

    def test_fingerprint_is_stable_for_same_image(self):
        first, brightness = fingerprint(_encode_jpeg(120))
        second, _ = fingerprint(_encode_jpeg(120))
        self.assertEqual(first, second)
        self.assertAlmostEqual(120.0, brightness, delta=2.0)

    def test_color_cut_with_equal_luma_is_detected(self):
        """Red and green can share a luma value; the fingerprint must not."""
        from PIL import Image

        def encode_rgb(color):
            image = Image.new("RGB", (64, 36), color)
            with tempfile.SpooledTemporaryFile() as buffer:
                image.save(buffer, format="JPEG")
                buffer.seek(0)
                return buffer.read()

        red, red_luma = fingerprint(encode_rgb((254, 0, 0)))
        green, green_luma = fingerprint(encode_rgb((0, 129, 0)))
        self.assertAlmostEqual(red_luma, green_luma, delta=3.0)
        self.assertGreater(
            sum(abs(a - b) for a, b in zip(red, green)) / float(len(red)),
            25.0,
        )


class RegistryTest(unittest.TestCase):
    def test_builtin_engine_routes_every_video_extension_to_video_parser(self):
        for extension in VIDEO_FILE_TYPES:
            with self.subTest(extension=extension):
                self.assertIs(
                    VideoParser,
                    registry.get_parser_class(BUILTIN_ENGINE, extension),
                )


class EndToEndTest(unittest.TestCase):
    """Encode a tiny three-scene clip and parse it through the real pipeline."""

    def _make_video(self) -> str:
        try:
            import cv2
            import numpy as np
        except ImportError:  # pragma: no cover - image without OpenCV
            self.skipTest("OpenCV is not installed")
            return ""

        path = os.path.join(tempfile.gettempdir(), f"docreader_video_test_{os.getpid()}.mp4")
        writer = cv2.VideoWriter(
            path, cv2.VideoWriter_fourcc(*"mp4v"), 10, (320, 240)
        )
        if not writer.isOpened():
            writer.release()
            self.skipTest("OpenCV cannot encode mp4 in this environment")
        try:
            for shade in (30, 120, 230):
                frame = np.full((240, 320, 3), shade, dtype=np.uint8)
                for _ in range(18):
                    writer.write(frame)
        finally:
            writer.release()
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        return path

    def test_parses_video_into_keyframe_timeline(self):
        path = self._make_video()
        with open(path, "rb") as handle:
            payload = handle.read()

        document = VideoParser(file_name="演示.mp4", file_type="mp4").parse(payload)

        self.assertIn("# 视频：演示.mp4", document.content)
        self.assertIn("## 关键帧时间轴", document.content)
        self.assertGreaterEqual(len(document.images), 2)
        self.assertEqual(str(len(document.images)), document.metadata["keyframe_count"])
        for ref in document.images:
            self.assertTrue(ref.startswith("keyframes/"))
            self.assertIn(f"]({ref})", document.content)
            self.assertTrue(ref.endswith(".jpg"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires ffmpeg on PATH")
    def test_ffmpeg_candidates_carry_source_timestamps(self):
        path = self._make_video()
        with tempfile.TemporaryDirectory() as workdir:
            frames = extract_candidates_ffmpeg(path, workdir, 5.4, 2.0, 640, 80)
        self.assertIsNotNone(frames)
        timestamps = [round(timestamp, 1) for timestamp, _ in frames]
        self.assertEqual([0.0, 2.0, 4.0], timestamps[:3])


if __name__ == "__main__":
    unittest.main()
