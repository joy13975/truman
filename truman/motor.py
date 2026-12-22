"""Seeded motor perturbation and timing jitter shared across visual devices."""

import random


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
        return (
            max(1, min(self.width - 1, round(x))),
            max(1, min(self.height - 1, round(y))),
        )

    def aim(self, x: float, y: float) -> tuple[int, int]:
        return self.clamp(
            float(x) + self.bias[0] + self.rng.gauss(0, self.sigma),
            float(y) + self.bias[1] + self.rng.gauss(0, self.sigma),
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
        if not isinstance(points, (list, tuple)) or not 2 <= len(points) <= 1000:
            raise ValueError("Path requires 2–1000 [x, y] points")
        drift_x = self.bias[0] + self.rng.gauss(0, self.sigma * 0.6)
        drift_y = self.bias[1] + self.rng.gauss(0, self.sigma * 0.6)
        out: list[list[int]] = []
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError("Each path point must be [x, y]")
            x, y = self.clamp(
                float(point[0]) + drift_x + self.rng.gauss(0, self.sigma * 0.4),
                float(point[1]) + drift_y + self.rng.gauss(0, self.sigma * 0.4),
            )
            out.append([x, y])
        return out

    def tap_ms(self) -> int:
        return round(self.rng.uniform(65, 105))

    def jitter_ms(self, ms: int, *, low: int = 50, high: int = 10000, spread: float = 0.06) -> int:
        return max(low, min(high, round(ms * self.rng.uniform(1 - spread, 1 + spread))))

    def scroll_delta(self, delta: int) -> int:
        return round(int(delta) * self.rng.uniform(0.91, 1.09))

    def scroll_ms(self) -> int:
        return round(self.rng.uniform(280, 420))
