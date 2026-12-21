"""Container-side iOS device proxy that computes seeded physical inputs and delegates to the host broker."""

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

_BUTTONS = {"home", "lock", "side-button", "siri"}


class IOSDevice:
    instructions = (
        "Native iOS screen in logical points (1:1 with screenshot pixels, origin upper left). "
        "Use JSON kind: observe; tap x y; hold x y ms; drag x y to_x to_y ms (optional hold_ms before moving); "
        "scroll x y dy (optional dx); gesture with name (pinch, rotate, double-tap, two-finger-tap, "
        "two-finger-hold, two-finger-swipe, swipe-from-left-edge, swipe-from-right-edge, "
        "swipe-from-top-edge, swipe-from-bottom-edge, swipe-from-top-right-corner) and its parameters; "
        "type text; key code; button name (home, lock, side-button, siri); wait ms. "
        "Optional think_ms is time considering the screen. Fields are separate JSON keys."
    )

    def __init__(self, slot: int, root, config: dict, call):
        self.slot = slot
        self.root = root
        self.config = config
        self.call = call
        self.accessibility = bool(config.get("accessibility", False))
        if self.accessibility:
            self.instructions += " Accessible navigation: a11y returns the iOS accessibility tree."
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
        kind = action["kind"]
        if kind == "observe":
            return {"op": "observe"}, 0, 0
        if kind == "wait":
            ms = int(action["ms"])
            if not 0 <= ms <= 60000:
                raise ValueError("Duration outside 0–60000 ms")
            return {"op": "wait", "ms": ms}, 0, ms
        if kind == "tap":
            x, y = self.motor.aim(action["x"], action["y"])
            delay_ms = self.motor.tap_ms()
            return {"op": "touch_hold", "x": x, "y": y, "delay_ms": delay_ms}, delay_ms, 0
        if kind == "hold":
            x, y = self.motor.aim(action["x"], action["y"])
            ms = int(action.get("ms", 700))
            if not 50 <= ms <= 10000:
                raise ValueError("Hold duration must be 50–10000 ms")
            delay_ms = self.motor.jitter_ms(ms)
            return {"op": "touch_hold", "x": x, "y": y, "delay_ms": delay_ms}, delay_ms, 0
        if kind == "drag":
            start = self.motor.aim(action["x"], action["y"])
            end = self.motor.aim(action["to_x"], action["to_y"])
            hold_ms = int(action.get("hold_ms", 0))
            dur_ms = int(action.get("ms", 450))
            if not 0 <= hold_ms <= 10000 or not 50 <= dur_ms <= 10000:
                raise ValueError("Drag hold_ms (0–10000) or ms (50–10000) out of range")
            actual_dur = self.motor.jitter_ms(dur_ms)
            if hold_ms > 0:
                actual_hold = self.motor.jitter_ms(hold_ms)
                return (
                    {
                        "op": "drag_hold",
                        "start_x": start[0],
                        "start_y": start[1],
                        "end_x": end[0],
                        "end_y": end[1],
                        "hold_ms": actual_hold,
                        "duration_ms": actual_dur,
                    },
                    actual_hold + actual_dur,
                    0,
                )
            pts = self.motor.arc_points(start, end)
            return {"op": "draw", "points": pts, "duration_ms": actual_dur}, actual_dur, 0
        if kind == "scroll":
            start = self.motor.aim(action["x"], action["y"])
            dy = self.motor.scroll_delta(action.get("dy", 0))
            dx = self.motor.scroll_delta(action.get("dx", 0))
            end = self.motor.clamp(start[0] - dx, start[1] - dy)
            dur_ms = self.motor.scroll_ms()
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
            for k in ("x", "y", "x2", "y2", "end_x", "end_y", "end_x2", "end_y2", "radius", "scale", "degrees", "hold", "duration", "distance"):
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
        if kind == "a11y" and self.accessibility:
            return {"op": "a11y"}, 0, 0
        raise ValueError(f"Unsupported iOS action: {kind}")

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
        emulation_limit = (
            "iOS Simulator cannot establish 120Hz ProMotion frame pacing, physical haptics, or hardware sensors"
            if self.target == "simulator"
            else None
        )
        self.last_event = {
            "intended": action,
            "delivered": delivered,
            "seed": self.seed,
            "clock": "live",
            "clock_distortion": "iOS app clock advances during model inference",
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
