import itertools
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from truman.media import (
    FrameSample,
    MediaClip,
    deliver,
    extract_audio,
    extract_frame_at,
    extract_frames,
    render_storyboard,
    sample_frames,
    scrub_clip,
    scrub_recording,
)
from truman.sdk import MAX_FILE_BYTES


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

            unindexed = Path(tmp) / "clip.ts"
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-c", "copy", str(unindexed)], check=True)
            for path in (mp4, unindexed):
                with self.subTest(path.suffix):
                    range_clips, range_meta = scrub_clip(
                        video_path=path, start_ms=500, end_ms=1500, strategy="even", max_frames=3, include_audio=True
                    )
                    self.assertEqual(len(range_meta["timestamps_ms"]), 3)
                    self.assertEqual([c.kind for c in range_clips], ["image", "image", "audio"])
                    with self.assertRaises(ValueError):
                        scrub_clip(video_path=path, start_ms=10**6, end_ms=10**7, include_audio=True)

    def test_a_frame_read_from_a_recording_was_on_screen_at_the_time_it_is_stamped_with(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        still_red_until_blue_at_5s = (
            "color=red:s=64x64:r=10:d=5.2[r];color=blue:s=64x64:r=10:d=5.2[b];"
            "[r][b]overlay=enable='gte(t,5)',select='lt(n,2)+gte(n,50)'"
        )

        def blue(png: bytes) -> bool:
            with Image.open(BytesIO(png)) as im:
                r, _, b = im.convert("RGB").getpixel((0, 0))
            return b > r

        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            make = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", still_red_until_blue_at_5s, "-fps_mode", "vfr"]
            subprocess.run([*make, "-pix_fmt", "yuv420p", str(mp4)], check=True)
            for at in (2000, 4999, 5000, 9000):
                (clip,), meta = scrub_clip(video_path=mp4, at_ms=at)
                (stamp,) = meta["timestamps_ms"]
                self.assertLessEqual(stamp, at)
                self.assertEqual((blue(clip.data), stamp >= 5000), (at >= 5000, at >= 5000), at)
            self.assertEqual(
                [f.timestamp_ms for f in extract_frames(mp4, start_ms=1040, end_ms=1440)], [1100, 1200, 1300, 1400]
            )
            ticks = extract_frames(mp4, start_ms=1050, end_ms=9000)
            self.assertEqual({blue(f.image) for f in ticks}, {False, True})
            for f in ticks:
                self.assertGreaterEqual(f.timestamp_ms, 1050)
                self.assertEqual(blue(f.image), f.timestamp_ms >= 5000, f.timestamp_ms)

    def test_the_last_screen_of_a_recording_is_kept_however_late_it_appears(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        with tempfile.TemporaryDirectory() as tmp:
            for first_blue, suffix in itertools.product(range(50, 60), ("mp4", "webm")):
                clip = Path(tmp) / f"{first_blue}.{suffix}"
                source = (
                    f"color=red:s=1920x64:r=30:d=2[r];color=blue:s=1920x64:r=30:d=2[b];"
                    f"[r][b]overlay=enable='gte(n,{first_blue})',select='eq(n,0)+eq(n,{first_blue})'"
                )
                make = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-fps_mode", "vfr"]
                subprocess.run([*make, "-pix_fmt", "yuv420p", str(clip)], check=True)
                appears = 1000 * first_blue / 30
                for fps in (10, 15, 30, 60):
                    with self.subTest(first_blue=first_blue, suffix=suffix, fps=fps):
                        frames = [*extract_frames(clip, fps=fps), extract_frame_at(clip, 9000)]
                        screens = []
                        for frame in frames:
                            with Image.open(BytesIO(frame.image)) as im:
                                red, _, blue = im.convert("RGB").getpixel((0, 0))
                                screens.append((frame.timestamp_ms, blue > red, im.width))
                        self.assertTrue(screens[-2][1])
                        # Matroska stores a frame's time to the nearest millisecond.
                        self.assertFalse([s for s in screens if abs(s[0] - appears) > 1 and s[1] != (s[0] > appears)])
                        self.assertEqual({width for *_, width in screens}, {960})

    def record(self, name, source, *encode, pixels=None):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / name
        given = ("-f", "lavfi", "-i", source) if isinstance(source, str) else source
        subprocess.run(["ffmpeg", "-v", "error", *given, *encode, str(path)], input=pixels, check=True)
        return path

    def test_a_scrub_reads_the_recording_and_not_the_frames_first_sampled_from_it(self):
        # Blue is on screen from 1040 to 1080 ms, between two of the moments that delivery samples.
        source = "color=red:s=64x64:r=25:d=2[r];color=blue:s=64x64:r=25:d=2[b];[r][b]overlay=enable='eq(n,26)'"
        path = self.record("clip.mp4", source, "-pix_fmt", "yuv420p")
        modalities = frozenset({"image"})
        recordings = {}
        video = MediaClip(kind="video", mime="video/mp4", data=path.read_bytes())
        deliver(recordings, [video], strategy="even", max_frames=4, modalities=modalities, archive=lambda _: path)
        for action, blue_expected in (
            ({"at_ms": 1060}, True),
            ({"start_ms": 1045, "end_ms": 1075}, True),
            ({"start_ms": 1010, "end_ms": 1035}, False),
        ):
            with self.subTest(action):
                screen = scrub_recording(recordings, action, modalities=modalities).screen
                with Image.open(BytesIO(screen.data)) as im:
                    red, _, blue = im.convert("RGB").getpixel((0, 0))
                self.assertEqual(blue > red, blue_expected)
                if "start_ms" in action:
                    self.assertTrue(all(action["start_ms"] <= t < action["end_ms"] for t in screen.timestamps_ms))

    def test_a_frame_of_a_dense_recording_fits_the_limit_that_ends_a_session(self):
        for raw, kept, width, height in (("rgb48le", "gbrp10le", 960, 2600), ("rgb24", "gbrp", 960, 3400)):
            with self.subTest(kept):
                source = ("-f", "rawvideo", "-pix_fmt", raw, "-s", f"{width}x{height}", "-i", "pipe:0")
                noise = os.urandom(width * height * (6 if raw == "rgb48le" else 3))
                path = self.record("clip.mkv", source, "-c:v", "ffv1", "-pix_fmt", kept, pixels=noise)
                for frame in (*extract_frames(path), extract_frame_at(path, 0)):
                    self.assertLessEqual(len(frame.image), MAX_FILE_BYTES)

    def test_reading_a_recording_leaves_the_input_of_its_host_alone(self):
        # ffmpeg first looks at its input after half a second of work, so the recording is a long one.
        path = self.record("clip.mp4", "testsrc2=s=1920x1080:r=30:d=60", "-preset", "ultrafast", "-pix_fmt", "yuv420p")
        script = (
            "import sys; from pathlib import Path; from truman.media import extract_frames;"
            "print(len(extract_frames(Path(sys.argv[1]))), len(sys.stdin.read()))"
        )
        host = subprocess.run(
            [sys.executable, "-c", script, str(path)], input="q" * 500, capture_output=True, text=True, check=True
        )
        self.assertEqual(host.stdout.split(), ["601", "500"])

    def test_every_frame_is_read_at_the_rate_it_was_recorded(self):
        for fps in (15, 24, 60, 144):
            with self.subTest(fps=fps):
                shade = "geq=lum='20+mod(N\\,16)*12':cb=128:cr=128"
                path = self.record("clip.mkv", f"color=black:s=32x32:r={fps}:d=1,{shade}", "-c:v", "ffv1")
                screens = [f.image for f in extract_frames(path, fps=fps)]
                self.assertEqual(sum(a != b for a, b in itertools.pairwise(screens)), fps - 1)

    def test_a_range_stops_before_its_end(self):
        path = self.record("clip.mp4", "testsrc=s=64x64:r=30:d=1", "-pix_fmt", "yuv420p")
        self.assertEqual([f.timestamp_ms for f in extract_frames(path, start_ms=0, end_ms=34)], [0])

    def test_a_recording_that_changes_size_keeps_every_moment(self):
        parts = [
            self.record(f"{size}.ts", f"testsrc=s={size}:r=10:d=1", "-c:v", "libx264", "-pix_fmt", "yuv420p").read_bytes()
            for size in ("320x240", "240x320")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "both.ts"
            path.write_bytes(b"".join(parts))
            stamps = [f.timestamp_ms for f in extract_frames(path)]
        self.assertEqual({b - a for a, b in itertools.pairwise(stamps)}, {100})

    def test_a_recording_without_a_stated_duration_is_measured(self):
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")
        for kind, source in (("audio", "sine=d=2"), ("video", "testsrc=d=2:s=160x90:r=10")):
            with self.subTest(kind), tempfile.TemporaryDirectory() as tmp:
                streamed = subprocess.run(
                    ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-f", "webm", "pipe:1"],
                    capture_output=True,
                    check=True,
                ).stdout
                path = Path(tmp) / "clip.webm"
                path.write_bytes(streamed)
                (clip,) = deliver(
                    {},
                    [MediaClip(kind=kind, mime=f"{kind}/webm", data=streamed)],
                    strategy="even",
                    max_frames=4,
                    modalities=frozenset({kind}),
                    archive=lambda _, path=path: path,
                ).clips
                self.assertAlmostEqual(clip.duration_ms, 2000, delta=50)

    def test_a_host_without_ffmpeg_still_delivers_what_needs_no_conversion(self):
        recordings = {}
        clips = [
            MediaClip(kind="video", mime="video/mp4", data=b"mp4", duration_ms=7),
            MediaClip(kind="audio", mime="audio/mpeg", data=b"mp3", duration_ms=7),
        ]
        modalities = frozenset({"image", "audio", "video"})
        with patch("truman.media.shutil.which", return_value=None):
            delivery = deliver(
                recordings,
                clips,
                strategy="even",
                max_frames=4,
                modalities=modalities,
                archive=lambda _: Path("clip.mp4"),
            )
            self.assertEqual([(c.data, c.duration_ms) for c in delivery.clips], [(b"mp4", None), (b"mp3", None)])
            with self.assertRaises(ValueError):
                scrub_recording(recordings, {"at_ms": 0}, modalities=modalities)
