"""Sensory media primitives, video frame sampling strategies, storyboards, and scrubbing."""

from __future__ import annotations

import base64
import json
import math
import shutil
import subprocess
import tempfile
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

VALID_MODALITIES = frozenset({"text", "image", "audio", "video"})
SAMPLING_STRATEGIES = ("even", "change", "hybrid")
MAX_SAMPLED_FRAMES = 9

_MIME_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/webm": ".webm",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}


class MediaError(RuntimeError):
    """A recording failed or cannot be delivered intact, so the session must stop.

    A request that a readable recording cannot answer is never this. It is clamped or raises ValueError.
    """


@dataclass(frozen=True)
class MediaClip:
    kind: Literal["image", "audio", "video"]
    mime: str
    data: bytes
    duration_ms: int | None = None
    timestamps_ms: tuple[int, ...] = ()
    label: str = ""
    clip_id: str | None = None

    def extension(self) -> str:
        if self.mime in _MIME_EXTENSIONS:
            return _MIME_EXTENSIONS[self.mime]
        subtype = self.mime.split("/", 1)[-1].split(";", 1)[0].strip().lower()
        return f".{subtype}" if subtype.isalnum() else ".bin"

    def base64(self) -> str:
        return base64.b64encode(self.data).decode()

    def data_url(self) -> str:
        return f"data:{self.mime};base64,{self.base64()}"

    def record(self, path: str) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "mime": self.mime,
            "path": path,
            "label": self.label,
            "duration_ms": self.duration_ms,
            "timestamps_ms": list(self.timestamps_ms),
            "clip_id": self.clip_id,
        }


@dataclass(frozen=True)
class FrameSample:
    timestamp_ms: int
    image: bytes


@dataclass(frozen=True)
class SampledFrames:
    strategy: str
    frames: tuple[FrameSample, ...]
    total_frames: int
    duration_ms: int


def _require_pil():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError("Pillow is required for video frame sampling and storyboards") from exc
    return Image, ImageDraw, ImageFont


def _require_binary(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise ValueError(f"{name} is required on PATH to read recorded video or audio")
    return path


def _seconds(ms: int) -> str:
    """ffmpeg exits with an error for a time beyond its clock, so a far request is capped at a million seconds."""
    return f"{min(ms, 10**9) / 1000:.3f}"


def _ffmpeg(path: Path, *output: str) -> subprocess.CompletedProcess[bytes]:
    """Decode a recording from its start, because a cut before the input lands where the container can seek to."""
    # One filter graph for the whole recording, because a rebuilt graph drops the moment before a size change.
    cmd = [_require_binary("ffmpeg"), "-v", "error", "-reinit_filter", "0", "-i", str(path), *output]
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, check=False)


def _scale(width: int, height: int) -> str:
    """Give every frame one size, whose pixels at three bytes each stay under the 8 MiB one session file may hold."""
    shrink = min(1, 960 / width, 2880 / height)
    return f"scale={max(1, round(width * shrink))}:{max(1, round(height * shrink))},format=rgb24"


def _decode(path: Path, *skip: str) -> tuple[list[Fraction], int, str]:
    """Decode a recording and return when each of its frames starts, when the last one ends, and how to scale it."""
    # The default time base is a guessed frame rate, which moves timestamps when the frames are uneven.
    res = _ffmpeg(path, "-sn", *skip, "-enc_time_base:v", "1:1000000", "-f", "framecrc", "pipe:1")
    units, starts, ends, scale = {}, [], [], ""
    for line in res.stdout.decode().splitlines():
        if line.startswith("#tb "):
            stream, unit = line[4:].split(":")
            units[stream] = 1000 * Fraction(unit.strip())
        elif line.startswith("#dimensions "):
            scale = _scale(*map(int, line.split(":")[1].split("x")))
        elif not line.startswith("#"):
            stream, _, start, length, *_ = (field.strip() for field in line.split(","))
            starts.append(int(start) * units[stream])
            ends.append((int(start) + int(length)) * units[stream])
    if res.returncode != 0 or not starts:
        raise MediaError(f"No frame of {path} can be decoded: {res.stderr.decode(errors='replace').strip()}")
    return sorted(starts), round(max(ends)), scale


def _luma_grid(image_bytes: bytes) -> Any:
    Image, _, _ = _require_pil()
    with Image.open(BytesIO(image_bytes)) as img:
        return img.convert("L").resize((64, 64), Image.Resampling.BILINEAR)


def _frame_distance(a: Any, b: Any) -> float:
    """Blend global MAD with max tile MAD so localized UI flashes register clearly."""
    from PIL import Image, ImageChops

    tiles = ImageChops.difference(a, b).convert("F").resize((8, 8), Image.Resampling.BOX)
    tiles = memoryview(tiles.tobytes()).cast("f")
    return (0.3 * sum(tiles) / len(tiles) + 0.7 * max(tiles)) / 255


def _even_indices(count: int, k: int) -> list[int]:
    if k >= count:
        return list(range(count))
    if k == 1:
        return [count - 1]
    return [round(i * (count - 1) / (k - 1)) for i in range(k)]


def _backfill_gaps(selected: set[int], k: int, ordered: list[FrameSample]) -> None:
    while len(selected) < k:
        s_list = sorted(selected)
        left, right = max(
            ((a, b) for a, b in zip(s_list, s_list[1:]) if b - a > 1),
            key=lambda gap: ordered[gap[1]].timestamp_ms - ordered[gap[0]].timestamp_ms,
        )
        selected.add((left + right) // 2)


def _changed_indices(ordered: list[FrameSample], k: int, *, reserve_gaps: bool) -> list[int]:
    count = len(ordered)
    if k == 1:
        return [count - 1]
    grids = [_luma_grid(f.image) for f in ordered]
    scores = [0.0] + [_frame_distance(grids[i - 1], grids[i]) for i in range(1, count)]
    novelty = [math.inf] * count
    selected: set[int] = set()

    def select(chosen: int) -> None:
        selected.add(chosen)
        for idx, grid in enumerate(grids):
            novelty[idx] = min(novelty[idx], _frame_distance(grid, grids[chosen]))

    select(0)
    select(count - 1)
    budget = k - 2
    min_gap = 0
    if reserve_gaps:
        budget -= max(1, budget // 3) if budget >= 2 else 0
        min_gap = (ordered[-1].timestamp_ms - ordered[0].timestamp_ms) // (k * 2)
    for _ in range(budget):
        best_idx = None
        best_val = 1e-4
        for idx in range(1, count - 1):
            if idx in selected or any(
                abs(ordered[idx].timestamp_ms - ordered[s].timestamp_ms) < min_gap for s in selected
            ):
                continue
            # Combine transition spike and visual novelty so brief flash-ON beats flash-OFF.
            val = novelty[idx] * (0.25 + scores[idx])
            if val > best_val:
                best_val = val
                best_idx = idx
        if best_idx is None:
            break
        select(best_idx)
    _backfill_gaps(selected, k, ordered)
    return sorted(selected)


def _check_strategy(strategy: str) -> str:
    if strategy not in SAMPLING_STRATEGIES:
        raise ValueError(f"Unsupported sampling strategy: {strategy}. Choose from {SAMPLING_STRATEGIES}")
    return strategy


def sampling_options(action: dict[str, Any], strategy: str, max_frames: int) -> tuple[str, int]:
    """Read the participant's sampling choice over the device's defaults."""
    return (
        _check_strategy(str(action.get("strategy") or strategy)),
        min(MAX_SAMPLED_FRAMES, max(1, int(action.get("max_frames") or max_frames))),
    )


def sample_frames(
    frames: Sequence[FrameSample],
    *,
    strategy: str = "hybrid",
    max_frames: int = 6,
) -> SampledFrames:
    _check_strategy(strategy)
    if max_frames < 1:
        raise ValueError("max_frames must be >= 1")
    if not frames:
        raise ValueError("frames must be non-empty")

    ordered = sorted(frames, key=lambda f: f.timestamp_ms)
    if strategy == "even" or max_frames >= len(ordered):
        chosen = _even_indices(len(ordered), max_frames)
    else:
        chosen = _changed_indices(ordered, max_frames, reserve_gaps=strategy == "hybrid")
    return SampledFrames(
        strategy=strategy,
        frames=tuple(ordered[i] for i in chosen),
        total_frames=len(ordered),
        duration_ms=ordered[-1].timestamp_ms - ordered[0].timestamp_ms,
    )


def _load_font(ImageFont: Any, size: int) -> Any:
    for candidate in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/System/Library/Fonts/Menlo.ttc",
        "/System/Library/Fonts/SFNSMono.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def render_storyboard(
    sampled: SampledFrames,
    *,
    thumb_width: int = 360,
) -> bytes:
    """Render timestamped reading-order contact sheet PNG for image-only model video inspection."""
    Image, ImageDraw, ImageFont = _require_pil()
    frames = sampled.frames
    if not frames:
        raise ValueError("Cannot render empty storyboard")

    decoded = []
    for sample in frames:
        with Image.open(BytesIO(sample.image)) as im:
            rgb = im.convert("RGB")
            scale = thumb_width / max(1, rgb.width)
            th = max(1, round(rgb.height * scale))
            decoded.append((sample.timestamp_ms, rgb.resize((thumb_width, th), Image.Resampling.LANCZOS)))

    n = len(decoded)
    grid_cols = 1 if n == 1 else 2 if n <= 4 else 3
    grid_rows = math.ceil(n / grid_cols)
    cell_w = thumb_width
    cell_h = max(im.height for _, im in decoded)
    header_h = 26
    pad = 8
    top_banner = 30
    total_w = pad + grid_cols * (cell_w + pad)
    total_h = top_banner + pad + grid_rows * (cell_h + header_h + pad)

    canvas = Image.new("RGB", (total_w, total_h), (18, 22, 28))
    draw = ImageDraw.Draw(canvas)
    font = _load_font(ImageFont, 14)
    banner_text = (
        f"Storyboard ({sampled.strategy})  {n}/{sampled.total_frames} frames  "
        f"{sampled.duration_ms / 1000:.2f}s  [left-to-right, top-to-bottom]"
    )
    draw.text((pad, 7), banner_text, fill=(224, 234, 246), font=font)

    for idx, (ts_ms, im) in enumerate(decoded):
        r, c = divmod(idx, grid_cols)
        x = pad + c * (cell_w + pad)
        y = top_banner + pad + r * (cell_h + header_h + pad)
        draw.rectangle([x - 1, y - 1, x + cell_w, y + header_h + cell_h], outline=(72, 86, 104))
        draw.rectangle([x, y, x + cell_w - 1, y + header_h - 1], fill=(32, 41, 54))
        draw.text((x + 6, y + 5), f"#{idx + 1}  t={ts_ms / 1000:.2f}s ({ts_ms}ms)", fill=(245, 248, 252), font=font)
        canvas.paste(im, (x, y + header_h))

    buf = BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def probe_video(video_path: Path) -> dict[str, Any]:
    ffprobe = _require_binary("ffprobe")
    res = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise MediaError(f"ffprobe failed on {video_path}: {res.stderr.strip()}")
    payload = json.loads(res.stdout)
    stated_ms = round(1000 * float((payload.get("format") or {}).get("duration") or 0))
    return {
        "duration_ms": stated_ms or _decode(video_path)[1],
        "has_audio": any(s.get("codec_type") == "audio" for s in payload.get("streams") or []),
    }


def _duration_ms(path: Path) -> int | None:
    """Measure a clip that is delivered as it is. A host without the tools delivers it with an unknown length."""
    if not (shutil.which("ffprobe") and shutil.which("ffmpeg")):
        return None
    return probe_video(path)["duration_ms"]


def _measured(clip: MediaClip) -> MediaClip:
    """Replace whatever duration a sound claims with the length of the sound it holds."""
    if clip.kind != "audio":
        return clip
    try:
        with wave.open(BytesIO(clip.data)) as wav:
            size = wav.getnchannels() * wav.getsampwidth()
            # A WAV written to a pipe carries a placeholder frame count, so count what is there.
            seconds = len(wav.readframes(wav.getnframes())) / size / wav.getframerate()
        return replace(clip, duration_ms=round(1000 * seconds))
    except (wave.Error, EOFError):
        with tempfile.NamedTemporaryFile(suffix=clip.extension()) as f:
            f.write(clip.data)
            f.flush()
            return replace(clip, duration_ms=_duration_ms(Path(f.name)))


def extract_frames(
    video_path: Path,
    *,
    fps: float = 10.0,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> list[FrameSample]:
    """Return the screen at each tick of the recording's clock inside a range, stamped with that tick.

    Ticks are a whole number of milliseconds apart, so a stamp is the exact moment that was read. A last screen that
    appears after the final tick is returned too, stamped with the moment it appears, and a range too short to hold a
    tick returns the screen at its start.
    """
    if fps <= 0:
        raise ValueError("fps must be > 0")
    cut = f"start={_seconds(start_ms or 0)}" + (f":end={_seconds(end_ms)}" if end_ms is not None else "")
    starts, end, scale = _decode(video_path, "-an")
    # Rounding up holds each frame until the next one starts, so no tick shows a frame from after it.
    vf = f"fps=1000/{max(1, int(1000 / fps))}:round=up,settb=1/1000,trim={cut},{scale}"
    with tempfile.TemporaryDirectory() as tmp:
        named_by_ms = ["-fps_mode", "passthrough", "-enc_time_base", "1:1000", "-frame_pts", "1", f"{tmp}/%d.png"]
        res = _ffmpeg(video_path, "-vf", vf, *named_by_ms)
        if res.returncode != 0:
            raise MediaError(f"ffmpeg frame extraction failed: {res.stderr.decode(errors='replace').strip()}")
        ticks = sorted((int(p.stem), p) for p in Path(tmp).iterdir())
        frames = [FrameSample(timestamp_ms=ms, image=p.read_bytes()) for ms, p in ticks]
    first_ms = start_ms or 0
    last = max((ms for ms in map(math.ceil, starts) if end_ms is None or ms < end_ms), default=-1)
    if last > (frames[-1].timestamp_ms if frames else first_ms - 1):
        frames.append(extract_frame_at(video_path, last))
    elif not frames and starts[0] <= first_ms < min(end, end if end_ms is None else end_ms):
        frames.append(replace(extract_frame_at(video_path, first_ms), timestamp_ms=first_ms))
    return frames


def extract_frame_at(video_path: Path, at_ms: int) -> FrameSample:
    """Return the frame on screen at a moment, stamped with the first millisecond it is shown.

    After the recording ends that is its last frame, and before its first frame it is the first.
    """
    if at_ms < 0:
        raise ValueError("at_ms must be >= 0")
    starts, _, scale = _decode(video_path, "-an")
    shown = max((start for start in starts if start <= at_ms), default=starts[0])
    cut = ["-ss", f"{float(shown) / 1000:.6f}", "-frames:v", "1"]
    res = _ffmpeg(video_path, *cut, "-vf", scale, "-f", "image2pipe", "-vcodec", "png", "pipe:1")
    if res.returncode != 0 or not res.stdout:
        raise MediaError(f"ffmpeg single-frame scrub failed at {at_ms}ms: {res.stderr.decode(errors='replace')}")
    return FrameSample(timestamp_ms=math.ceil(shown), image=res.stdout)


def extract_audio(
    video_path: Path,
    *,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> MediaClip | None:
    if not probe_video(video_path)["has_audio"]:
        return None
    start_offset = max(0, start_ms or 0)
    cut = ["-ss", _seconds(start_offset)]
    if end_ms is not None:
        dur = max(1, end_ms - start_offset)
        cut.extend(["-t", _seconds(dur)])
    res = _ffmpeg(video_path, *cut, "-vn", "-ac", "1", "-ar", "16000", "-f", "wav", "pipe:1")
    if res.returncode != 0 or not res.stdout:
        raise MediaError(f"ffmpeg audio extraction failed: {res.stderr.decode(errors='replace')}")
    return _measured(MediaClip(kind="audio", mime="audio/wav", data=res.stdout, label="audio"))


def scrub_clip(
    *,
    source_frames: Sequence[FrameSample] | None = None,
    video_path: Path | None = None,
    at_ms: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    strategy: str = "even",
    max_frames: int = 4,
    fps: float = 10.0,
    include_audio: bool = False,
) -> tuple[list[MediaClip], dict[str, Any]]:
    """Inspect a specific timestamp or time range from an archived clip without mutating app state."""
    if not source_frames and video_path is None:
        raise ValueError("scrub requires source_frames or video_path")
    if at_ms is None and (start_ms is None or end_ms is None):
        raise ValueError("scrub requires at_ms or both start_ms and end_ms")

    if at_ms is not None:
        if at_ms < 0:
            raise ValueError("at_ms must be >= 0")
        if video_path is not None:
            frame = extract_frame_at(video_path, at_ms)
        else:
            frame = min(source_frames, key=lambda f: abs(f.timestamp_ms - at_ms))
        clip = MediaClip(
            kind="image",
            mime="image/png",
            data=frame.image,
            timestamps_ms=(frame.timestamp_ms,),
            label=f"scrub@{frame.timestamp_ms}ms",
        )
        return [clip], {"mode": "point", "requested_ms": at_ms, "timestamps_ms": [frame.timestamp_ms]}

    assert start_ms is not None and end_ms is not None
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("scrub range requires 0 <= start_ms < end_ms")

    if video_path is not None:
        window = extract_frames(video_path, fps=fps, start_ms=start_ms, end_ms=end_ms)
        if not window:
            window = [extract_frame_at(video_path, start_ms)]
    else:
        window = [f for f in source_frames if start_ms <= f.timestamp_ms <= end_ms]
        if not window:
            window = [min(source_frames, key=lambda f: abs(f.timestamp_ms - (start_ms + end_ms) // 2))]

    sampled = sample_frames(window, strategy=strategy, max_frames=max_frames)
    clips: list[MediaClip] = []
    timestamps = [f.timestamp_ms for f in sampled.frames]
    if len(sampled.frames) == 1:
        clips.append(
            MediaClip(
                kind="image",
                mime="image/png",
                data=sampled.frames[0].image,
                timestamps_ms=(sampled.frames[0].timestamp_ms,),
                label=f"scrub@{sampled.frames[0].timestamp_ms}ms",
            )
        )
    else:
        clips.append(
            MediaClip(
                kind="image",
                mime="image/png",
                data=render_storyboard(sampled),
                duration_ms=sampled.duration_ms,
                timestamps_ms=tuple(timestamps),
                label=f"scrub-storyboard-{start_ms}-{end_ms}ms",
            )
        )
        clips.append(
            MediaClip(
                kind="image",
                mime="image/png",
                data=sampled.frames[-1].image,
                timestamps_ms=(sampled.frames[-1].timestamp_ms,),
                label=f"scrub-end@{sampled.frames[-1].timestamp_ms}ms",
            )
        )
    if include_audio:
        audio = extract_audio(video_path, start_ms=start_ms, end_ms=end_ms) if video_path is not None else None
        if audio is None or not audio.duration_ms:
            raise ValueError("This clip has no sound to scrub")
        clips.append(audio)
    return clips, {
        "mode": "range",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "strategy": strategy,
        "total_frames": sampled.total_frames,
        "timestamps_ms": timestamps,
    }


@dataclass(frozen=True)
class Recording:
    frames: tuple[FrameSample, ...]
    video_path: Path | None


@dataclass(frozen=True)
class Delivery:
    clips: tuple[MediaClip, ...]
    meta: dict[str, Any]
    text: str = ""
    limit: str | None = None

    @property
    def screen(self) -> MediaClip | None:
        """What the participant is left looking at."""
        return next((c for c in reversed(self.clips) if c.kind == "image"), None)


def deliver(
    recordings: dict[str, Recording],
    clips: Sequence[MediaClip],
    frames: Sequence[FrameSample] = (),
    *,
    strategy: str,
    max_frames: int,
    modalities: frozenset[str],
    archive: Callable[[MediaClip], Path] | None = None,
    fps: float = 10.0,
) -> Delivery:
    """Turn everything one action recorded into what the participant receives. A clip is delivered or raises."""
    video, *extra = [c for c in clips if c.kind == "video"] or [None]
    if extra:
        raise MediaError(f"One action returned {len(extra) + 1} videos and only one can be delivered")
    rest = [_measured(c) for c in clips if c.kind != "video"]
    if video is None and not frames:
        return Delivery(tuple(rest), {})

    clip_id = (video.clip_id if video else None) or f"clip-{len(recordings) + 1}"
    video_path = info = None
    if video is not None:
        video_path = archive(video)
        if "video" in modalities:
            recordings[clip_id] = Recording(tuple(frames), video_path)
            raw = replace(video, clip_id=clip_id, duration_ms=_duration_ms(video_path))
            return Delivery((raw, *rest), {"clip_id": clip_id})
        info = probe_video(video_path)
        frames = frames or extract_frames(video_path, fps=fps)
        if not frames:
            raise MediaError(f"Video {clip_id} yielded no decodable frames")
    recordings[clip_id] = Recording(tuple(frames), video_path)

    sampled = sample_frames(frames, strategy=strategy, max_frames=max_frames)
    timestamps = tuple(f.timestamp_ms for f in sampled.frames)
    share = f"{len(sampled.frames)}/{sampled.total_frames}"
    limit = f"Video {clip_id} ({sampled.duration_ms}ms) sampled to {share} frames via '{strategy}' strategy"
    if info and info["has_audio"] and not any(c.kind == "audio" for c in rest):
        if "audio" in modalities:
            rest.append(extract_audio(video_path))
        else:
            limit += ", without its sound"
    if not any(c.kind == "image" for c in rest):
        rest.append(
            MediaClip(
                kind="image",
                mime="image/png",
                data=sampled.frames[-1].image,
                timestamps_ms=timestamps[-1:],
                label="final-frame",
                clip_id=clip_id,
            )
        )
    board = MediaClip(
        kind="image",
        mime="image/png",
        data=render_storyboard(sampled),
        duration_ms=sampled.duration_ms,
        timestamps_ms=timestamps,
        label=f"storyboard-{strategy}",
        clip_id=clip_id,
    )
    return Delivery(
        (board, *rest),
        {
            "clip_id": clip_id,
            "sampling": {
                "strategy": strategy,
                "total_frames": sampled.total_frames,
                "duration_ms": sampled.duration_ms,
                "timestamps_ms": list(timestamps),
            },
        },
        text=(
            f"[clip_id={clip_id} duration={sampled.duration_ms}ms strategy={strategy} "
            f"sampled={share} at {', '.join(f'{t}ms' for t in timestamps)}; "
            f"scrub with kind='scrub' clip_id='{clip_id}' at_ms=... or start_ms=... end_ms=...]"
        ),
        limit=limit,
    )


def scrub_recording(
    recordings: dict[str, Recording], action: dict[str, Any], *, modalities: frozenset[str]
) -> Delivery:
    """Answer a scrub action from what the session already recorded."""
    if not recordings:
        raise ValueError("No recorded video clip available to scrub")
    clip_id = str(action.get("clip_id") or list(recordings)[-1])
    recording = recordings.get(clip_id)
    if recording is None:
        raise ValueError(f"Unknown clip_id: {clip_id}. Available: {sorted(recordings)}")
    if action.get("include_audio") and "audio" not in modalities:
        raise ValueError("This session cannot receive sound")
    strategy, max_frames = sampling_options(action, "even", 4)
    at_ms, start_ms, end_ms = (
        int(action[k]) if action.get(k) is not None else None for k in ("at_ms", "start_ms", "end_ms")
    )
    clips, meta = scrub_clip(
        source_frames=recording.frames,
        video_path=recording.video_path,
        at_ms=at_ms,
        start_ms=start_ms,
        end_ms=end_ms,
        strategy=strategy,
        max_frames=max_frames,
        include_audio=bool(action.get("include_audio")),
    )
    stamps = ", ".join(f"{t}ms" for t in meta["timestamps_ms"])
    return Delivery(
        tuple(clips),
        {"clip_id": clip_id, "scrub": meta},
        text=f"Scrubbed {clip_id} ({meta['mode']}): frame(s) at {stamps}.",
    )


def mcp_content(clip: MediaClip) -> Any:
    from mcp.types import AudioContent, ImageContent

    content = {"image": ImageContent, "audio": AudioContent}.get(clip.kind)
    if content is None:
        raise MediaError(f"MCP cannot carry a raw {clip.kind} clip")
    return content(type=clip.kind, data=clip.base64(), mimeType=clip.mime)
