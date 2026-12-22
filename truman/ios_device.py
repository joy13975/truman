"""Container-side iOS device proxy and shared iOS action command translation."""

import base64
import time

from .motor import (
    DRAG_HOLD_MS_RANGE,
    DRAG_MS_RANGE,
    GESTURE_DURATION_S_RANGE,
    HOLD_MS_RANGE,
    PATH_MS_RANGE,
    WAIT_MS_RANGE,
    MotorModel,
    bounded_int,
    clamp_point,
    finite_float,
    validate_points,
)

DEFAULT_IOS_VIEWPORT = (402, 874)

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

_GESTURE_OPTIONS: tuple[tuple[str, str, bool], ...] = (
    ("x", "-x", True),
    ("y", "-y", True),
    ("x2", "--x2", True),
    ("y2", "--y2", True),
    ("end_x", "--end-x", True),
    ("end_y", "--end-y", True),
    ("end_x2", "--end-x2", True),
    ("end_y2", "--end-y2", True),
    ("radius", "--radius", True),
    ("scale", "--scale", True),
    ("degrees", "--degrees", False),
    ("hold", "--hold", True),
    ("duration", "--duration", True),
    ("distance", "--distance", True),
)
_GESTURE_FIELDS = tuple(key for key, _, _ in _GESTURE_OPTIONS)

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


def format_ios_observation(width: int, height: int, target: str, reply: dict) -> str:
    info = f"iOS {width}x{height}pt ({target})"
    if reply.get("a11y"):
        info += "\n" + reply["a11y"]
    if reply.get("crashed"):
        info += " [App process exited unexpectedly]"
    return info


def _require_field(action: dict, key: str):
    if key not in action or action[key] is None:
        raise ValueError(f"Missing required field: {key}")
    return action[key]


def _check_single_line_text(value: str, field: str) -> str:
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError(f"{field} contains forbidden control character")
    return value


def action_to_broker_command(
    action: dict, *, accessibility: bool, width: int, height: int
) -> tuple[dict, int, int]:
    """Validate and translate an already-perturbed iOS action dict into an _IOSBroker command."""
    if not isinstance(action, dict) or not isinstance(action.get("kind"), str) or not action["kind"]:
        raise ValueError("Action must be a dict with non-empty string kind")
    kind = action["kind"]
    if kind == "observe":
        return {"op": "observe"}, 0, 0
    if kind == "wait":
        ms = bounded_int(_require_field(action, "ms"), "ms", *WAIT_MS_RANGE)
        return {"op": "wait", "ms": ms}, 0, ms
    if kind == "tap":
        x, y = clamp_point(_require_field(action, "x"), _require_field(action, "y"), width, height)
        delay_ms = bounded_int(action.get("delay_ms", 85), "delay_ms", 0, HOLD_MS_RANGE[1])
        return {"op": "touch_hold", "x": x, "y": y, "delay_ms": delay_ms}, delay_ms, 0
    if kind == "hold":
        x, y = clamp_point(_require_field(action, "x"), _require_field(action, "y"), width, height)
        ms = bounded_int(action.get("ms", 700), "ms", *HOLD_MS_RANGE)
        return {"op": "touch_hold", "x": x, "y": y, "delay_ms": ms}, ms, 0
    if kind == "drag":
        start = clamp_point(_require_field(action, "x"), _require_field(action, "y"), width, height)
        end = clamp_point(_require_field(action, "to_x"), _require_field(action, "to_y"), width, height)
        hold_ms = bounded_int(action.get("hold_ms", 0), "hold_ms", *DRAG_HOLD_MS_RANGE)
        dur_ms = bounded_int(action.get("ms", 450), "ms", *DRAG_MS_RANGE)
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
        if "points" in action and action["points"] is not None:
            parsed = validate_points(action["points"], field="drag.points")
            pts = [list(clamp_point(px, py, width, height)) for px, py in parsed]
        else:
            pts = [[start[0], start[1]], [end[0], end[1]]]
        return {"op": "draw", "points": pts, "duration_ms": dur_ms}, dur_ms, 0
    if kind == "path":
        parsed = validate_points(action.get("points"), field="path.points")
        clamped = [list(clamp_point(px, py, width, height)) for px, py in parsed]
        dur_ms = bounded_int(action.get("ms", 600), "ms", *PATH_MS_RANGE)
        return {"op": "draw", "points": clamped, "duration_ms": dur_ms}, dur_ms, 0
    if kind == "scroll":
        start = clamp_point(_require_field(action, "x"), _require_field(action, "y"), width, height)
        dy = round(finite_float(action.get("dy", 0), "dy"))
        dx = round(finite_float(action.get("dx", 0), "dx"))
        end = clamp_point(start[0] - dx, start[1] - dy, width, height)
        dur_ms = bounded_int(action.get("duration_ms", 350), "duration_ms", *DRAG_MS_RANGE)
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
        if not isinstance(name, str) or (name not in _EDGE_PRESETS and name not in _COORD_GESTURES):
            raise ValueError(f"Unsupported iOS gesture: {name}")
        payload: dict = {"op": "gesture", "name": name}
        for k in _GESTURE_FIELDS:
            if k in action:
                val = finite_float(action[k], f"gesture.{k}")
                payload[k] = int(val) if isinstance(action[k], int) and not isinstance(action[k], bool) else val
        dur_s = finite_float(payload.get("duration", 0.5), "gesture.duration")
        if not GESTURE_DURATION_S_RANGE[0] <= dur_s <= GESTURE_DURATION_S_RANGE[1]:
            raise ValueError(
                f"gesture duration must be {GESTURE_DURATION_S_RANGE[0]}–{GESTURE_DURATION_S_RANGE[1]} s"
            )
        return payload, round(dur_s * 1000), 0
    if kind == "type":
        raw_text = _require_field(action, "text")
        if not isinstance(raw_text, str):
            raise ValueError("type.text must be a string")
        return {"op": "type", "text": _check_single_line_text(raw_text, "type.text")}, 0, 0
    if kind == "key":
        raw_key = _require_field(action, "key")
        if isinstance(raw_key, bool):
            raise ValueError("key must be an integer HID keycode (0–255)")
        if isinstance(raw_key, int):
            code = raw_key
        elif isinstance(raw_key, str) and raw_key.isdigit():
            code = int(raw_key)
        else:
            raise ValueError(f"key must be an integer HID keycode (0–255), got {raw_key!r}")
        if not 0 <= code <= 255:
            raise ValueError("key must be 0–255")
        return {"op": "key", "key": str(code)}, 0, 0
    if kind == "button":
        btn = _require_field(action, "name")
        if not isinstance(btn, str) or btn not in _BUTTONS:
            raise ValueError(f"Unsupported iOS button: {btn}")
        return {"op": "button", "name": btn}, 0, 0
    if kind == "a11y" and accessibility:
        return {"op": "a11y"}, 0, 0
    raise ValueError(f"Unsupported iOS action: {kind}")


def build_ios_command(action: dict, motor: MotorModel, accessibility: bool) -> tuple[dict, int, int]:
    """Perturb a raw iOS action via MotorModel.perturb and translate to an _IOSBroker command."""
    perturbed, gesture_ms, wait_ms = motor.perturb(action)
    delivered, cmd_gesture_ms, cmd_wait_ms = action_to_broker_command(
        perturbed, accessibility=accessibility, width=motor.width, height=motor.height
    )
    return delivered, gesture_ms or cmd_gesture_ms, wait_ms or cmd_wait_ms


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
        self.width, self.height = DEFAULT_IOS_VIEWPORT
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
        think_ms = bounded_int(action.get("think_ms", 0), "think_ms", *WAIT_MS_RANGE)
        delivered, gesture_ms, wait_ms = self._build_command(action)
        self.step += 1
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
        return format_ios_observation(self.width, self.height, self.target, reply), png
