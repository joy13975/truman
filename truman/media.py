"""Sensory media primitives, video frame sampling strategies, storyboards, and scrubbing."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

VALID_MODALITIES = frozenset({"text", "image", "audio", "video"})
SAMPLING_STRATEGIES = ("even", "change", "hybrid")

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


@dataclass(frozen=True)
class MediaClip:
    kind: Literal["image", "audio", "video"]
    mime: str
    data: bytes
    duration_ms: int | None = None
    fps: float | None = None
    timestamps_ms: tuple[int, ...] = ()
    label: str = ""
    clip_id: str | None = None

    def extension(self) -> str:
        if self.mime in _MIME_EXTENSIONS:
            return _MIME_EXTENSIONS[self.mime]
        subtype = self.mime.split("/", 1)[-1].split(";", 1)[0].strip().lower()
        return f".{subtype}" if subtype.isalnum() else ".bin"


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
    selected_indices: tuple[int, ...]
    change_scores: tuple[float, ...]


def _require_pil():
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError("Pillow is required for video frame sampling and storyboards") from exc
    return Image, ImageDraw, ImageFont


def _require_binary(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"{name} is required on PATH for video/audio extraction")
    return path


def _luma_grid(image_bytes: bytes, size: int = 64) -> bytes:
    Image, _, _ = _require_pil()
    with Image.open(BytesIO(image_bytes)) as img:
        return img.convert("L").resize((size, size), Image.Resampling.BILINEAR).tobytes()


def _frame_distance(a: bytes, b: bytes, size: int = 64, tiles: int = 8) -> float:
    """Blend global MAD with max tile MAD so localized UI flashes register clearly."""
    total = 0
    tile_step = size // tiles
    tile_sums = [0] * (tiles * tiles)
    for idx, (pa, pb) in enumerate(zip(a, b)):
        diff = abs(pa - pb)
        total += diff
        ty = (idx // size) // tile_step
        tx = (idx % size) // tile_step
        tile_sums[ty * tiles + tx] += diff
    global_mad = total / (size * size * 255.0)
    tile_area = tile_step * tile_step * 255.0
    max_tile_mad = max(tile_sums) / tile_area
    return 0.3 * global_mad + 0.7 * max_tile_mad


def _even_indices(count: int, k: int) -> list[int]:
    if k >= count:
        return list(range(count))
    if k == 1:
        return [count - 1]
    return [round(i * (count - 1) / (k - 1)) for i in range(k)]


def _novelty_to_selected(idx: int, selected: set[int], grids: list[bytes]) -> float:
    return min(_frame_distance(grids[idx], grids[s]) for s in selected)


def _backfill_gaps(selected: set[int], count: int, k: int, ordered: list[FrameSample]) -> None:
    while len(selected) < min(k, count):
        s_list = sorted(selected)
        best_idx = None
        best_gap = -1
        for left, right in zip(s_list, s_list[1:]):
            if right - left <= 1:
                continue
            mid = (left + right) // 2
            gap = ordered[right].timestamp_ms - ordered[left].timestamp_ms
            if gap > best_gap:
                best_gap = gap
                best_idx = mid
        if best_idx is None:
            for candidate in range(count):
                if candidate not in selected:
                    best_idx = candidate
                    break
        if best_idx is None:
            break
        selected.add(best_idx)


def sample_frames(
    frames: Sequence[FrameSample],
    *,
    strategy: str = "hybrid",
    max_frames: int = 6,
    min_gap_ms: int = 0,
) -> SampledFrames:
    if strategy not in SAMPLING_STRATEGIES:
        raise ValueError(f"Unsupported sampling strategy: {strategy}. Choose from {SAMPLING_STRATEGIES}")
    if max_frames < 1:
        raise ValueError("max_frames must be >= 1")
    if not frames:
        raise ValueError("frames must be non-empty")

    ordered = sorted(frames, key=lambda f: f.timestamp_ms)
    count = len(ordered)
    duration_ms = max(0, ordered[-1].timestamp_ms - ordered[0].timestamp_ms)
    grids = [_luma_grid(f.image) for f in ordered]
    scores = [0.0] + [_frame_distance(grids[i - 1], grids[i]) for i in range(1, count)]

    if max_frames >= count:
        chosen = list(range(count))
    elif strategy == "even":
        chosen = _even_indices(count, max_frames)
    else:
        selected: set[int] = {count - 1} if max_frames == 1 else {0, count - 1}
        remaining = max_frames - len(selected)
        gap_reserve = max(1, remaining // 3) if (strategy == "hybrid" and remaining >= 2) else 0
        change_budget = remaining - gap_reserve
        eff_min_gap = (
            min_gap_ms
            if min_gap_ms > 0
            else (duration_ms // (max_frames * 2) if strategy == "hybrid" and duration_ms > 0 else 0)
        )

        for _ in range(change_budget):
            best_idx = None
            best_val = 0.0
            for idx in range(1, count - 1):
                if idx in selected:
                    continue
                if eff_min_gap > 0 and any(
                    abs(ordered[idx].timestamp_ms - ordered[s].timestamp_ms) < eff_min_gap
                    for s in selected
                ):
                    continue
                novelty = _novelty_to_selected(idx, selected, grids)
                # Combine transition spike and visual novelty so brief flash-ON beats flash-OFF.
                val = novelty * (0.25 + scores[idx])
                if val > best_val:
                    best_val = val
                    best_idx = idx
            if best_idx is None or best_val < 1e-4:
                break
            selected.add(best_idx)

        _backfill_gaps(selected, count, max_frames, ordered)
        chosen = sorted(selected)

    return SampledFrames(
        strategy=strategy,
        frames=tuple(ordered[i] for i in chosen),
        total_frames=count,
        duration_ms=duration_ms,
        selected_indices=tuple(chosen),
        change_scores=tuple(round(s, 5) for s in scores),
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
    cols: int | None = None,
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
    grid_cols = cols or (1 if n == 1 else 2 if n <= 4 else 3)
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
            "format=duration:stream=codec_type,width,height,r_frame_rate",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {video_path}: {res.stderr.strip()}")
    payload = json.loads(res.stdout)
    streams = payload.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur_s = float((payload.get("format") or {}).get("duration") or 0.0)
    return {
        "duration_ms": round(dur_s * 1000),
        "width": int(vstream["width"]) if vstream and vstream.get("width") else None,
        "height": int(vstream["height"]) if vstream and vstream.get("height") else None,
        "has_audio": astream is not None,
    }


def extract_frames(
    video_path: Path,
    *,
    fps: float = 10.0,
    start_ms: int | None = None,
    end_ms: int | None = None,
    max_width: int = 960,
) -> list[FrameSample]:
    if fps <= 0:
        raise ValueError("fps must be > 0")
    ffmpeg = _require_binary("ffmpeg")
    start_offset = max(0, start_ms or 0)
    vf = f"fps={fps},scale='min({max_width},iw)':-2"
    with tempfile.TemporaryDirectory() as tmp:
        out_pattern = str(Path(tmp) / "f_%06d.png")
        cmd = [ffmpeg, "-v", "error"]
        if start_ms is not None and start_ms > 0:
            cmd.extend(["-ss", f"{start_ms / 1000:.3f}"])
        cmd.extend(["-i", str(video_path)])
        if end_ms is not None:
            dur = max(1, end_ms - start_offset)
            cmd.extend(["-t", f"{dur / 1000:.3f}"])
        cmd.extend(["-vf", vf, out_pattern])
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"ffmpeg frame extraction failed: {res.stderr.strip()}")
        files = sorted(Path(tmp).glob("f_*.png"))
        step_ms = 1000.0 / fps
        return [
            FrameSample(timestamp_ms=start_offset + round(idx * step_ms), image=p.read_bytes())
            for idx, p in enumerate(files)
        ]


def extract_frame_at(video_path: Path, at_ms: int) -> FrameSample:
    if at_ms < 0:
        raise ValueError("at_ms must be >= 0")
    ffmpeg = _require_binary("ffmpeg")
    res = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-ss",
            f"{at_ms / 1000:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-vcodec",
            "png",
            "pipe:1",
        ],
        capture_output=True,
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"ffmpeg single-frame scrub failed at {at_ms}ms: {res.stderr.decode(errors='replace')}")
    return FrameSample(timestamp_ms=at_ms, image=res.stdout)


def extract_audio(
    video_path: Path,
    *,
    start_ms: int | None = None,
    end_ms: int | None = None,
    sample_rate: int = 16000,
) -> MediaClip | None:
    info = probe_video(video_path)
    if not info["has_audio"]:
        return None
    ffmpeg = _require_binary("ffmpeg")
    start_offset = max(0, start_ms or 0)
    cmd = [ffmpeg, "-v", "error"]
    if start_ms is not None and start_ms > 0:
        cmd.extend(["-ss", f"{start_ms / 1000:.3f}"])
    cmd.extend(["-i", str(video_path)])
    if end_ms is not None:
        dur = max(1, end_ms - start_offset)
        cmd.extend(["-t", f"{dur / 1000:.3f}"])
    cmd.extend(["-vn", "-ac", "1", "-ar", str(sample_rate), "-f", "wav", "pipe:1"])
    res = subprocess.run(cmd, capture_output=True, check=False)
    if res.returncode != 0 or not res.stdout:
        raise RuntimeError(f"ffmpeg audio extraction failed: {res.stderr.decode(errors='replace')}")
    dur_ms = (end_ms - start_offset) if end_ms is not None else info["duration_ms"]
    return MediaClip(kind="audio", mime="audio/wav", data=res.stdout, duration_ms=max(0, dur_ms), label="audio")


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
    if source_frames is None and video_path is None:
        raise ValueError("scrub requires source_frames or video_path")
    if at_ms is None and (start_ms is None or end_ms is None):
        raise ValueError("scrub requires at_ms or both start_ms and end_ms")

    if at_ms is not None:
        if at_ms < 0:
            raise ValueError("at_ms must be >= 0")
        if source_frames:
            frame = min(source_frames, key=lambda f: abs(f.timestamp_ms - at_ms))
        else:
            assert video_path is not None
            frame = extract_frame_at(video_path, at_ms)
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

    if source_frames:
        window = [f for f in source_frames if start_ms <= f.timestamp_ms <= end_ms]
        if not window:
            window = [min(source_frames, key=lambda f: abs(f.timestamp_ms - (start_ms + end_ms) // 2))]
    else:
        assert video_path is not None
        window = extract_frames(video_path, fps=fps, start_ms=start_ms, end_ms=end_ms)
        if not window:
            window = [extract_frame_at(video_path, start_ms)]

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
    if include_audio and video_path is not None:
        audio = extract_audio(video_path, start_ms=start_ms, end_ms=end_ms)
        if audio is not None:
            clips.append(audio)
    return clips, {
        "mode": "range",
        "start_ms": start_ms,
        "end_ms": end_ms,
        "strategy": strategy,
        "total_frames": sampled.total_frames,
        "timestamps_ms": timestamps,
    }
