"""Container-side iOS device proxy and shared iOS action command translation."""

import base64
import time

from .motor import MotorModel

_EDGE_PRESETS = {
    "scroll-up",
    "scroll-down",
    "scroll-left",
    "scroll-right",
    "swipe-from-left-edge",
    "swipe-from-right-edge",
    "swipe-from-top-edge",
    "swipe-from-bottom-edge",
    "swipe-from-top-right-corner",
}

_COORD_GESTURES = {
    "pinch",
    "double-tap",
    "rotate",
    "two-finger-tap",
    "two-finger-hold",
    "two-finger-swipe",
}

_GESTURE_FIELDS = (
    "x",
    "y",
    "x2",
    "y2",
    "end_x",
    "end_y",
    "end_x2",
    "end_y2",
    "radius",
    "scale",
    "degrees",
    "hold",
    "duration",
    "distance",
)

_BUTTONS = {"home", "lock", "side-button", "siri"}

IOS_CLOCK_DISTORTION = "iOS app clock advances during model inference"
IOS_SIMULATOR_EMULATION_LIMIT = (
    "iOS Simulator cannot establish 120Hz ProMotion frame pacing, physical haptics, or hardware sensors"
)
IOS_INSTRUCTIONS = (
    "Native iOS screen in logical points (1:1 with screenshot pixels, origin upper left). "
    "Use JSON kind: observe; tap x y; hold x y ms; drag x y to_x to_y ms (optional hold_ms before moving); "
    "path points ms (continuous multi-point stroke, points is [[x, y], ...]); "
    "scroll x y dy (optional dx); gesture with name (pinch, rotate, double-tap, two-finger-tap, "
    "two-finger-hold, two-finger-swipe, swipe-from-left-edge, swipe-from-right-edge, "
    "swipe-from-top-edge, swipe-from-bottom-edge, swipe-from-top-right-corner) and its parameters; "
    "type text; key code; button name (home, lock, side-button, siri); wait ms. "
    "Optional think_ms is time considering the screen. Fields are separate JSON keys."
)
IOS_A11Y_SUFFIX = " Accessible navigation: a11y returns the iOS accessibility tree."


def ios_instructions(accessibility: bool = False) -> str:
    return IOS_INSTRUCTIONS + IOS_A11Y_SUFFIX if accessibility else IOS_INSTRUCTIONS


def _clamp_point(x: float, y: float, width: int, height: int) -> tuple[int, int]:
    return (
        max(1, min(width - 1, round(x))),
        max(1, min(height - 1, round(y))),
    )


def action_to_broker_command(
    action: dict, *, accessibility: bool, width: int, height: int
) -> tuple[dict, int, int]:
    """Translate an already-perturbed iOS action dict into an _IOSBroker command."""
    kind = action["kind"]
    if kind == "observe":
        return {"op": "observe"}, 0, 0
    if kind == "wait":
        ms = int(action["ms"])
        if not 0 <= ms <= 60000:
            raise ValueError("Duration outside 0–60000 ms")
        return {"op": "wait", "ms": ms}, 0, ms
    if kind == "tap":
        x, y = _clamp_point(action["x"], action["y"], width, height)
        delay_ms = int(action.get("delay_ms", 85))
        return {"op": "touch_hold", "x": x, "y": y, "delay_ms": delay_ms}, delay_ms, 0
    if kind == "hold":
        x, y = _clamp_point(action["x"], action["y"], width, height)
        ms = int(action.get("ms", 700))
        if not 50 <= ms <= 10000:
            raise ValueError("Hold duration must be 50–10000 ms")
        return {"op": "touch_hold", "x": x, "y": y, "delay_ms": ms}, ms, 0
    if kind == "drag":
        start = _clamp_point(action["x"], action["y"], width, height)
        end = _clamp_point(action["to_x"], action["to_y"], width, height)
        hold_ms = int(action.get("hold_ms", 0))
        dur_ms = int(action.get("ms", 450))
        if not 0 <= hold_ms <= 10000 or not 50 <= dur_ms <= 10000:
            raise ValueError("Drag hold_ms (0–10000) or ms (50–10000) out of range")
        if hold_ms > 0:
            return (
                {
                    "op": "drag_hold",
                    "start_x": start[0],
                    "start_y": start[1],
                    "end_x": end[0],
                    "end_y": end[1],
                    "hold_ms": hold_ms,
                    "duration_ms": dur_ms,
                },
                hold_ms + dur_ms,
                0,
            )
        pts = action.get("points") or [[start[0], start[1]], [end[0], end[1]]]
        return {"op": "draw", "points": pts, "duration_ms": dur_ms}, dur_ms, 0
    if kind == "path":
        pts = action.get("points")
        if not isinstance(pts, (list, tuple)) or not 2 <= len(pts) <= 1000:
            raise ValueError("Path requires 2–1000 [x, y] points")
        clamped = [list(_clamp_point(p[0], p[1], width, height)) for p in pts]
        dur_ms = int(action.get("ms", 600))
        if not 50 <= dur_ms <= 30000:
            raise ValueError("Path ms must be 50–30000")
        return {"op": "draw", "points": clamped, "duration_ms": dur_ms}, dur_ms, 0
    if kind == "scroll":
        start = _clamp_point(action["x"], action["y"], width, height)
        dy = int(action.get("dy", 0))
        dx = int(action.get("dx", 0))
        end = _clamp_point(start[0] - dx, start[1] - dy, width, height)
        dur_ms = int(action.get("duration_ms", 350))
        return (
            {
                "op": "swipe",
                "start_x": start[0],
                "start_y": start[1],
                "end_x": end[0],
                "end_y": end[1],
                "duration_ms": dur_ms,
            },
            dur_ms,
            0,
        )
    if kind == "gesture":
        name = action.get("name")
        if name not in _EDGE_PRESETS and name not in _COORD_GESTURES:
            raise ValueError(f"Unsupported iOS gesture: {name}")
        payload = {"op": "gesture", "name": name}
        for k in _GESTURE_FIELDS:
            if k in action:
                payload[k] = action[k]
        return payload, round(float(action.get("duration", 0.5)) * 1000), 0
    if kind == "type":
        return {"op": "type", "text": str(action["text"])}, 0, 0
    if kind == "key":
        return {"op": "key", "key": str(action["key"])}, 0, 0
    if kind == "button":
        btn = str(action["name"])
        if btn not in _BUTTONS:
            raise ValueError(f"Unsupported iOS button: {btn}")
        return {"op": "button", "name": btn}, 0, 0
    if kind == "a11y" and accessibility:
        return {"op": "a11y"}, 0, 0
    raise ValueError(f"Unsupported iOS action: {kind}")


def build_ios_command(action: dict, motor: MotorModel, accessibility: bool) -> tuple[dict, int, int]:
    """Perturb a raw iOS action with motor variation and translate to an _IOSBroker command."""
    kind = action["kind"]
    perturbed = dict(action)
    if kind == "tap":
        perturbed["x"], perturbed["y"] = motor.aim(action["x"], action["y"])
        perturbed["delay_ms"] = motor.tap_ms()
    elif kind == "hold":
        perturbed["x"], perturbed["y"] = motor.aim(action["x"], action["y"])
        ms = int(action.get("ms", 700))
        if not 50 <= ms <= 10000:
            raise ValueError("Hold duration must be 50–10000 ms")
        perturbed["ms"] = motor.jitter_ms(ms)
    elif kind == "drag":
        start = motor.aim(action["x"], action["y"])
        end = motor.aim(action["to_x"], action["to_y"])
        hold_ms = int(action.get("hold_ms", 0))
        dur_ms = int(action.get("ms", 450))
        if not 0 <= hold_ms <= 10000 or not 50 <= dur_ms <= 10000:
            raise ValueError("Drag hold_ms (0–10000) or ms (50–10000) out of range")
        perturbed["x"], perturbed["y"] = start
        perturbed["to_x"], perturbed["to_y"] = end
        perturbed["ms"] = motor.jitter_ms(dur_ms)
        if hold_ms > 0:
            perturbed["hold_ms"] = motor.jitter_ms(hold_ms)
        else:
            perturbed["points"] = motor.arc_points(start, end)
    elif kind == "path":
        dur_ms = int(action.get("ms", 600))
        if not 50 <= dur_ms <= 30000:
            raise ValueError("Path ms must be 50–30000")
        perturbed["points"] = motor.path_points(action.get("points"))
        perturbed["ms"] = motor.jitter_ms(dur_ms, low=50, high=30000)
    elif kind == "scroll":
        perturbed["x"], perturbed["y"] = motor.aim(action["x"], action["y"])
        perturbed["dy"] = motor.scroll_delta(action.get("dy", 0))
        perturbed["dx"] = motor.scroll_delta(action.get("dx", 0))
        perturbed["duration_ms"] = motor.scroll_ms()
    return action_to_broker_command(
        perturbed, accessibility=accessibility, width=motor.width, height=motor.height
    )


class IOSDevice:
    instructions = IOS_INSTRUCTIONS

    def __init__(self, slot: int, root, config: dict, call):
        self.slot = slot
        self.root = root
        self.config = config
        self.call = call
        self.accessibility = bool(config.get("accessibility", False))
        self.instructions = ios_instructions(self.accessibility)
        self.seed = config.get("seed", 0)
        self.width = 402
        self.height = 874
        self.motor = MotorModel(self.seed, self.width, self.height)
        self.scale = 3
        self.target = "simulator"
        self.udid = None
        self.last_event = {}
        self.crashed = False
        self.step = 0

    async def __aenter__(self):
        info = await self.call("open", slot=self.slot, ios=self.config.get("ios", {}))
        self.width = int(info["width"])
        self.height = int(info["height"])
        self.motor.resize(self.width, self.height)
        self.scale = info.get("scale", 3)
        self.target = info.get("target", "simulator")
        self.udid = info.get("udid")
        return self

    async def __aexit__(self, *exc):
        await self.call("close", slot=self.slot)

    async def disconnect(self):
        await self.call("close", slot=self.slot)

    async def snapshot_container(self, sid: str, stage: int) -> dict[str, str]:
        return await self.call("snapshot", slot=self.slot, session=sid, stage=stage)

    def _build_command(self, action: dict) -> tuple[dict, int, int]:
        return build_ios_command(action, self.motor, self.accessibility)

    async def act(self, action: dict) -> tuple[str, bytes]:
        start = time.monotonic()
        self.step += 1
        think_ms = int(action.get("think_ms", 0))
        if not 0 <= think_ms <= 60000:
            raise ValueError("Duration outside 0–60000 ms")
        delivered, gesture_ms, wait_ms = self._build_command(action)
        reply = await self.call("act", slot=self.slot, step=self.step, command=delivered)
        if "width" in reply and "height" in reply:
            self.width = int(reply["width"])
            self.height = int(reply["height"])
            self.motor.resize(self.width, self.height)
        png = base64.b64decode(reply["image"])
        wall_ms = round(1000 * (time.monotonic() - start))
        crashed = bool(reply.get("crashed", False))
        self.crashed = crashed
        emulation_limit = IOS_SIMULATOR_EMULATION_LIMIT if self.target == "simulator" else None
        self.last_event = {
            "intended": action,
            "delivered": delivered,
            "seed": self.seed,
            "clock": "live",
            "clock_distortion": IOS_CLOCK_DISTORTION,
            "emulation_limit": emulation_limit,
            "modeled_user_ms": think_ms + gesture_ms,
            "intentional_wait_ms": wait_ms,
            "app_response_ms": max(0, wall_ms - wait_ms - gesture_ms),
            "wall_ms": wall_ms,
            "crashed": crashed,
        }
        info = f"iOS {self.width}x{self.height}pt ({self.target})"
        if reply.get("a11y"):
            info += "\n" + reply["a11y"]
        if crashed:
            info += " [App process exited unexpectedly]"
        return info, png
