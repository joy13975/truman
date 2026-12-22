"""Seeded motor perturbation, action bounds, and timing jitter shared across visual devices."""

import math
import random

WAIT_MS_RANGE = (0, 60000)
HOLD_MS_RANGE = (50, 10000)
DRAG_HOLD_MS_RANGE = (0, 10000)
DRAG_MS_RANGE = (50, 10000)
PATH_MS_RANGE = (50, 30000)
PATH_POINTS_RANGE = (2, 1000)
GESTURE_DURATION_S_RANGE = (0.0, 10.0)


def finite_float(value, field: str) -> float:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Expected finite number for {field}")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Expected finite number for {field}") from exc
    if not math.isfinite(num):
        raise ValueError(f"Expected finite number for {field}")
    return num


def bounded_int(value, field: str, low: int, high: int) -> int:
    num = finite_float(value, field)
    result = round(num)
    if not low <= result <= high:
        raise ValueError(f"{field} must be {low}–{high}")
    return result


def clamp_point(x: float, y: float, width: int, height: int) -> tuple[int, int]:
    fx = finite_float(x, "x")
    fy = finite_float(y, "y")
    return (
        max(1, min(width - 1, round(fx))),
        max(1, min(height - 1, round(fy))),
    )


def validate_points(points, *, field: str = "points") -> list[tuple[float, float]]:
    if not isinstance(points, (list, tuple)) or not PATH_POINTS_RANGE[0] <= len(points) <= PATH_POINTS_RANGE[1]:
        raise ValueError(f"Path requires {PATH_POINTS_RANGE[0]}–{PATH_POINTS_RANGE[1]} [x, y] points")
    out: list[tuple[float, float]] = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError(f"Each point in {field} must be [x, y]")
        out.append((finite_float(point[0], f"{field}[x]"), finite_float(point[1], f"{field}[y]")))
    return out


class MotorModel:
    def __init__(self, seed: int, width: int, height: int, *, sigma: float = 2.5):
        self.seed = seed
        self.width = width
        self.height = height
        self.sigma = sigma
        self.rng = random.Random(seed)
        self.bias = [self.rng.gauss(0, sigma / 2) for _ in range(2)]

    def resize(self, width: int, height: int) -> None:
        self.width = int(width)
        self.height = int(height)

    def clamp(self, x: float, y: float) -> tuple[int, int]:
        return clamp_point(x, y, self.width, self.height)

    def aim(self, x: float, y: float) -> tuple[int, int]:
        fx = finite_float(x, "x")
        fy = finite_float(y, "y")
        return self.clamp(
            fx + self.bias[0] + self.rng.gauss(0, self.sigma),
            fy + self.bias[1] + self.rng.gauss(0, self.sigma),
        )

    def arc_points(
        self, start: tuple[int, int], end: tuple[int, int], steps: int = 12
    ) -> list[list[int]]:
        arc = self.rng.uniform(-10, 10)
        pts = [[start[0], start[1]]]
        for step in range(1, steps + 1):
            u = step / steps
            t = u * u * (3 - 2 * u)
            x, y = self.clamp(
                start[0] + (end[0] - start[0]) * t + arc * t * (1 - t),
                start[1] + (end[1] - start[1]) * t + arc * t * (1 - t),
            )
            pts.append([x, y])
        return pts

    def path_points(self, points) -> list[list[int]]:
        parsed = validate_points(points)
        drift_x = self.bias[0] + self.rng.gauss(0, self.sigma * 0.6)
        drift_y = self.bias[1] + self.rng.gauss(0, self.sigma * 0.6)
        out: list[list[int]] = []
        for px, py in parsed:
            x, y = self.clamp(
                px + drift_x + self.rng.gauss(0, self.sigma * 0.4),
                py + drift_y + self.rng.gauss(0, self.sigma * 0.4),
            )
            out.append([x, y])
        return out

    def tap_ms(self) -> int:
        return round(self.rng.uniform(65, 105))

    def jitter_ms(self, ms: int, *, low: int = HOLD_MS_RANGE[0], high: int = HOLD_MS_RANGE[1], spread: float = 0.06) -> int:
        return max(low, min(high, round(ms * self.rng.uniform(1 - spread, 1 + spread))))

    def scroll_delta(self, delta: int) -> int:
        return round(round(finite_float(delta, "delta")) * self.rng.uniform(0.91, 1.09))

    def scroll_ms(self) -> int:
        return round(self.rng.uniform(280, 420))

    def perturb(self, action: dict) -> tuple[dict, int, int]:
        """Validate and apply seeded motor variation to a raw device action."""
        if not isinstance(action, dict) or not isinstance(action.get("kind"), str) or not action["kind"]:
            raise ValueError("Action must be a dict with non-empty string kind")
        kind = action["kind"]
        delivered = dict(action)
        if kind == "wait":
            if "ms" not in action:
                raise ValueError("wait requires ms")
            ms = bounded_int(action["ms"], "ms", *WAIT_MS_RANGE)
            delivered["ms"] = ms
            return delivered, 0, ms
        if kind == "path":
            dur_ms = bounded_int(action.get("ms", 600), "ms", *PATH_MS_RANGE)
            delivered["points"] = self.path_points(action.get("points"))
            gesture_ms = self.jitter_ms(dur_ms, low=PATH_MS_RANGE[0], high=PATH_MS_RANGE[1])
            delivered["ms"] = gesture_ms
            return delivered, gesture_ms, 0
        if kind in ("tap", "click"):
            if "x" not in action or "y" not in action:
                raise ValueError(f"{kind} requires x and y")
            delivered["x"], delivered["y"] = self.aim(action["x"], action["y"])
            gesture_ms = self.tap_ms()
            delivered["delay_ms"] = gesture_ms
            return delivered, gesture_ms, 0
        if kind == "hold":
            if "x" not in action or "y" not in action:
                raise ValueError("hold requires x and y")
            delivered["x"], delivered["y"] = self.aim(action["x"], action["y"])
            ms = bounded_int(action.get("ms", 700), "ms", *HOLD_MS_RANGE)
            gesture_ms = self.jitter_ms(ms, low=HOLD_MS_RANGE[0], high=HOLD_MS_RANGE[1])
            delivered["ms"] = gesture_ms
            return delivered, gesture_ms, 0
        if kind == "drag":
            for req in ("x", "y", "to_x", "to_y"):
                if req not in action:
                    raise ValueError(f"drag requires {req}")
            custom_points = action.get("points")
            if custom_points is not None:
                validate_points(custom_points, field="drag.points")
            start = self.aim(action["x"], action["y"])
            end = self.aim(action["to_x"], action["to_y"])
            hold_ms = bounded_int(action.get("hold_ms", 0), "hold_ms", *DRAG_HOLD_MS_RANGE)
            dur_ms = bounded_int(action.get("ms", 450), "ms", *DRAG_MS_RANGE)
            delivered["x"], delivered["y"] = start
            delivered["to_x"], delivered["to_y"] = end
            actual_dur = self.jitter_ms(dur_ms, low=DRAG_MS_RANGE[0], high=DRAG_MS_RANGE[1])
            delivered["ms"] = actual_dur
            if hold_ms > 0:
                actual_hold = self.jitter_ms(hold_ms, low=HOLD_MS_RANGE[0], high=HOLD_MS_RANGE[1])
                delivered["hold_ms"] = actual_hold
                return delivered, actual_hold + actual_dur, 0
            delivered["points"] = (
                self.path_points(custom_points) if custom_points is not None else self.arc_points(start, end)
            )
            return delivered, actual_dur, 0
        if kind == "scroll":
            if "x" in action or "y" in action:
                if "x" not in action or "y" not in action:
                    raise ValueError("scroll with coordinates requires both x and y")
                delivered["x"], delivered["y"] = self.aim(action["x"], action["y"])
                if "dy" in action:
                    delivered["dy"] = self.scroll_delta(action["dy"])
                if "dx" in action:
                    delivered["dx"] = self.scroll_delta(action["dx"])
                gesture_ms = self.scroll_ms()
                delivered["duration_ms"] = gesture_ms
                return delivered, gesture_ms, 0
            return delivered, 0, 0
        if kind == "gesture":
            dur_s = finite_float(action.get("duration", 0.5), "duration")
            if not GESTURE_DURATION_S_RANGE[0] <= dur_s <= GESTURE_DURATION_S_RANGE[1]:
                raise ValueError(
                    f"gesture duration must be {GESTURE_DURATION_S_RANGE[0]}–{GESTURE_DURATION_S_RANGE[1]} s"
                )
            return delivered, round(dur_s * 1000), 0
        if "x" in action and "y" in action:
            delivered["x"], delivered["y"] = self.aim(action["x"], action["y"])
        return delivered, 0, 0
