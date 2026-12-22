import shutil
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw

from truman.media import (
    FrameSample,
    extract_audio,
    extract_frames,
    render_storyboard,
    sample_frames,
    scrub_clip,
)


def _frame(color: tuple[int, int, int], *, box: tuple[int, int, int, int, tuple[int, int, int]] | None = None) -> bytes:
    im = Image.new("RGB", (320, 180), color)
    if box is not None:
        x0, y0, x1, y1, fill = box
        ImageDraw.Draw(im).rectangle([x0, y0, x1, y1], fill=fill)
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


class MediaSamplingTest(unittest.TestCase):
    def test_change_and_hybrid_catch_brief_ui_flash_missed_by_even(self):
        base = _frame((240, 244, 248))
        toast = _frame((240, 244, 248), box=(180, 12, 310, 56, (220, 38, 38)))
        frames = [
            FrameSample(timestamp_ms=i * 100, image=toast if i == 23 else base)
            for i in range(51)
        ]

        even = sample_frames(frames, strategy="even", max_frames=6)
        change = sample_frames(frames, strategy="change", max_frames=6)
        hybrid = sample_frames(frames, strategy="hybrid", max_frames=6)

        self.assertNotIn(2300, [f.timestamp_ms for f in even.frames])
        self.assertIn(2300, [f.timestamp_ms for f in change.frames])
        self.assertIn(2300, [f.timestamp_ms for f in hybrid.frames])
        self.assertEqual([f.timestamp_ms for f in even.frames], [0, 1000, 2000, 3000, 4000, 5000])

        board = render_storyboard(change, thumb_width=200)
        with Image.open(BytesIO(board)) as img:
            self.assertGreater(img.width, 400)
            self.assertGreater(img.height, 200)
            self.assertIn((220, 38, 38), {color for _, color in img.convert("RGB").getcolors(img.width * img.height)})

    def test_hybrid_leaves_a_smaller_blind_spot_than_change_when_changes_cluster(self):
        frames = [
            FrameSample(
                timestamp_ms=i * 100,
                image=_frame((240, 244, 248), box=(40 * (i % 7), 10, 40 * (i % 7) + 60, 100, (200, 30 * (i % 7), 40)))
                if 2 <= i <= 9
                else _frame((240, 244, 248)),
            )
            for i in range(51)
        ]

        def blind_spot(strategy):
            ts = [f.timestamp_ms for f in sample_frames(frames, strategy=strategy, max_frames=8).frames]
            return max(b - a for a, b in zip(ts, ts[1:]))

        self.assertLess(blind_spot("hybrid"), blind_spot("change"))

    def test_even_provides_uniform_coverage_across_continuous_motion(self):
        frames = [
            FrameSample(
                timestamp_ms=i * 100,
                image=_frame((20, 24, 32), box=(i * 5, 60, i * 5 + 30, 110, (56, 189, 248))),
            )
            for i in range(41)
        ]
        even = sample_frames(frames, strategy="even", max_frames=5)
        ts = [f.timestamp_ms for f in even.frames]
        gaps = [b - a for a, b in zip(ts, ts[1:])]
        self.assertEqual(max(gaps), 1000)
        self.assertEqual(min(gaps), 1000)

    def test_scrub_recovers_unsampled_frame_from_burst_and_mp4_with_audio(self):
        base = _frame((240, 244, 248))
        secret = _frame((240, 244, 248), box=(10, 10, 120, 90, (16, 185, 129)))
        frames = [FrameSample(timestamp_ms=i * 100, image=secret if i == 17 else base) for i in range(31)]

        clips, meta = scrub_clip(source_frames=frames, at_ms=1680)
        self.assertEqual(meta["timestamps_ms"], [1700])
        self.assertEqual(clips[0].data, secret)

        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            res = subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=duration=2:size=320x180:rate=10",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=2",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    str(mp4),
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr.decode(errors="replace"))
            extracted = extract_frames(mp4, fps=5.0)
            self.assertGreaterEqual(len(extracted), 9)
            audio = extract_audio(mp4)
            self.assertIsNotNone(audio)
            self.assertEqual(audio.mime, "audio/wav")
            self.assertGreater(len(audio.data), 1000)
            self.assertAlmostEqual(extract_audio(mp4, start_ms=1500, end_ms=9000).duration_ms, 500, delta=100)

            range_clips, range_meta = scrub_clip(
                video_path=mp4, start_ms=500, end_ms=1500, strategy="even", max_frames=3, include_audio=True
            )
            self.assertEqual(len(range_meta["timestamps_ms"]), 3)
            self.assertEqual([c.kind for c in range_clips], ["image", "image", "audio"])
