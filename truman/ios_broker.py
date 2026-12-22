"""Host-side native iOS broker driving headless Simulators (or physical devices) via AXe and simctl."""

import base64
import fcntl
import json
import os
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from .ios_device import _BUTTONS, _COORD_GESTURES, _EDGE_PRESETS, _check_single_line_text
from .motor import finite_float, validate_points

DIAGNOSTIC_REPORTS = Path.home() / "Library" / "Logs" / "DiagnosticReports"
DEFAULT_KEYBOARDS = ["en_US@sw=QWERTY;hw=Automatic"]


def _cache_dir() -> Path:
    raw = os.environ.get("TRUMAN_CACHE_DIR")
    return Path(raw).expanduser() if raw else Path.home() / ".cache" / "truman"


def _run(cmd, *, timeout=60, env=None, check=True):
    return subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        timeout=timeout,
        env=env,
        check=check,
    )


def _read_default(domain: str, key: str) -> str | None:
    res = _run(["defaults", "read", domain, key], check=False)
    return res.stdout.strip() if res.returncode == 0 else None


def check_simulator_host():
    if not shutil.which("axe"):
        raise RuntimeError("AXe CLI not found on PATH. Install axe to run native iOS QA.")
    if not shutil.which("xcrun"):
        raise RuntimeError("xcrun not found on PATH. Xcode command line tools are required for iOS QA.")
    if _read_default("com.apple.iphonesimulator", "PasteboardAutomaticSync") != "0":
        raise RuntimeError(
            "Simulator syncs pasteboard with Mac. Disable it first: "
            "defaults write com.apple.iphonesimulator PasteboardAutomaticSync -bool false"
        )
    if _read_default("com.apple.iphonesimulator", "ConnectHardwareKeyboard") != "0":
        raise RuntimeError(
            "Simulator attaches Mac hardware keyboard. Disable it first: "
            "defaults write com.apple.iphonesimulator ConnectHardwareKeyboard -bool false"
        )


def resolve_bundle_id(app_path: Path, explicit: str | None = None) -> str:
    if explicit:
        return explicit
    plist = app_path / "Info.plist"
    if not plist.is_file():
        raise ValueError(f"App Info.plist not found at {plist}")
    res = _run(["plutil", "-extract", "CFBundleIdentifier", "raw", "-o", "-", str(plist)])
    return res.stdout.strip()


def resolve_device_and_runtime(device_type: str, runtime_name: str | None = None) -> tuple[str, str]:
    data = json.loads(_run(["xcrun", "simctl", "list", "-j", "devicetypes", "runtimes"]).stdout)
    dt = next(
        (d["identifier"] for d in data["devicetypes"] if d["name"] == device_type or d["identifier"] == device_type),
        None,
    )
    if not dt:
        raise ValueError(f"Unknown iOS Simulator device type: {device_type}")
    ios_runtimes = [
        r for r in data["runtimes"] if r.get("isAvailable") and r.get("platform") == "iOS"
    ]
    if not ios_runtimes:
        raise RuntimeError("No available iOS Simulator runtime found")
    if runtime_name:
        rt = next(
            (r["identifier"] for r in ios_runtimes if r["name"] == runtime_name or r["identifier"] == runtime_name),
            None,
        )
        if not rt:
            raise ValueError(f"Unavailable iOS Simulator runtime: {runtime_name}")
    else:
        rt = ios_runtimes[-1]["identifier"]
    return dt, rt


def _simulator_state(udid: str) -> str | None:
    res = _run(["xcrun", "simctl", "list", "-j", "devices"], check=False, timeout=20)
    if res.returncode != 0:
        return None
    devices = json.loads(res.stdout).get("devices") or {}
    for entries in devices.values():
        for dev in entries:
            if dev.get("udid") == udid:
                return dev.get("state")
    return None


def _apply_base_defaults(udid: str, keyboards: list[str] | None = None):
    for key in ("DidShowGestureKeyboardIntroduction", "DidShowContinuousPathIntroduction"):
        _run(
            ["xcrun", "simctl", "spawn", udid, "defaults", "write", "com.apple.keyboard.preferences", key, "-bool", "true"],
            check=False,
        )
    _run(
        ["xcrun", "simctl", "spawn", udid, "defaults", "write", "-g", "AppleKeyboards", "-array", *(keyboards or DEFAULT_KEYBOARDS)],
        check=False,
    )
    _run(["xcrun", "simctl", "spawn", udid, "defaults", "write", "-g", "AppleLanguages", "-array", "en"], check=False)


def _boot_simulator(udid: str):
    _run(["xcrun", "simctl", "boot", udid], timeout=60)
    _run(["xcrun", "simctl", "bootstatus", udid, "-b"], timeout=120)


def _destroy_simulator(udid: str):
    _run(["xcrun", "simctl", "shutdown", udid], check=False, timeout=30)
    _run(["xcrun", "simctl", "delete", udid], check=False, timeout=30)
    _terminate_hid_brokers(udid)


def _stop_video(proc):
    if proc and proc.poll() is None:
        with suppress(OSError):
            proc.send_signal(signal.SIGINT)
        with suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=8)
        if proc.poll() is None:
            with suppress(OSError):
                proc.kill()
            with suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=3)


def ensure_cached_base_simulator(device_type: str, runtime_name: str | None = None) -> str:
    """Return a clean shutdown base Simulator UDID for APFS cloning, creating it once per (device_type, runtime)."""
    dt, rt = resolve_device_and_runtime(device_type, runtime_name)
    key = f"{dt}::{rt}"
    cache = _cache_dir()
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    index_path = cache / "ios-bases.json"
    lock_path = cache / "ios-bases.lock"
    with lock_path.open("a+") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            index = {}
            if index_path.is_file():
                try:
                    loaded = json.loads(index_path.read_text())
                    if isinstance(loaded, dict):
                        index = loaded
                except json.JSONDecodeError:
                    index = {}
            existing = index.get(key)
            if existing:
                state = _simulator_state(existing)
                if state == "Shutdown":
                    return existing
                if state == "Booted":
                    _run(["xcrun", "simctl", "shutdown", existing], check=False, timeout=30)
                    if _simulator_state(existing) == "Shutdown":
                        return existing
                if state is not None:
                    _destroy_simulator(existing)
            name = f"truman-base-{uuid.uuid4().hex[:8]}"
            udid = _run(["xcrun", "simctl", "create", name, dt, rt], timeout=60).stdout.strip()
            try:
                _boot_simulator(udid)
                _apply_base_defaults(udid)
                _run(["xcrun", "simctl", "shutdown", udid], timeout=30)
            except BaseException:
                _destroy_simulator(udid)
                raise
            index[key] = udid
            tmp = index_path.with_suffix("." + uuid.uuid4().hex)
            tmp.write_text(json.dumps(index, indent=2))
            tmp.replace(index_path)
            return udid
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def _matches_hid_broker(cmd: str, udid: str) -> bool:
    try:
        tokens = shlex.split(cmd)
    except ValueError:
        tokens = cmd.split()
    if not tokens or os.path.basename(tokens[0]) != "axe" or "hid-broker" not in tokens[1:]:
        return False
    for idx, tok in enumerate(tokens[1:], start=1):
        if tok == f"--udid={udid}":
            return True
        if tok == "--udid" and idx + 1 < len(tokens) and tokens[idx + 1] == udid:
            return True
    return False


def _terminate_hid_brokers(udid: str):
    """Terminate any axe hid-broker daemon bound to this exact simulator UDID."""
    res = _run(["ps", "-axo", "pid,command"], check=False, timeout=10)
    if res.returncode != 0:
        return
    pids = []
    for line in res.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        if _matches_hid_broker(parts[1], udid):
            pids.append(int(parts[0]))
    for pid in pids:
        with suppress(ProcessLookupError, PermissionError):
            os.kill(pid, signal.SIGTERM)


class _AxeSession:
    def __init__(self, udid: str):
        self.udid = udid
        self.lock = threading.Lock()
        self.proc = subprocess.Popen(
            ["axe", "serve", "--udid", udid],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            ready = self._read_reply()
            if ready.get("didError") or not (ready.get("data") or {}).get("result", {}).get("ready"):
                raise RuntimeError(f"axe serve failed to start for {udid}: {ready}")
        except BaseException:
            self.close()
            raise

    def _read_reply(self) -> dict:
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"axe serve exited unexpectedly: {err[:400]}")
        return json.loads(line)

    def run(self, command: str) -> dict:
        if not isinstance(command, str) or not command.strip():
            raise ValueError("AXe command must be a non-empty single line")
        _check_single_line_text(command, "axe command")
        with self.lock:
            self.proc.stdin.write(command + "\n")
            self.proc.stdin.flush()
            reply = self._read_reply()
        if reply.get("didError"):
            raise RuntimeError(f"AXe command failed ({command}): {reply}")
        return (reply.get("data") or {}).get("result") or {}

    def close(self):
        with suppress(OSError):
            if self.proc.stdin:
                self.proc.stdin.close()
        with suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=4)
        if self.proc.poll() is None:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(self.proc.pid, signal.SIGTERM)
            with suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=2)
        if self.proc.poll() is None:
            with suppress(ProcessLookupError, PermissionError, OSError):
                os.killpg(self.proc.pid, signal.SIGKILL)
            with suppress(subprocess.TimeoutExpired):
                self.proc.wait(timeout=3)
        _terminate_hid_brokers(self.udid)


def _fmt_num(value, field: str, *, non_negative: bool = False) -> str:
    num = finite_float(value, field)
    if non_negative and num < 0:
        raise ValueError(f"{field} must be non-negative")
    return str(int(num)) if isinstance(value, int) and not isinstance(value, bool) else str(num)


def _fmt_ms_as_s(value, field: str) -> str:
    ms = finite_float(value, field)
    if ms < 0:
        raise ValueError(f"{field} must be non-negative")
    return str(round(ms / 1000, 3))


@dataclass(frozen=True)
class _AxeCommand:
    """Structured AXe invocation separating options from positional args."""

    subcommand: str
    options: tuple[str, ...] = ()
    positionals: tuple[str, ...] = ()
    use_end_of_options: bool = False

    def to_argv(self, *, udid: str | None = None) -> list[str]:
        tokens = [self.subcommand, *self.options]
        if udid is not None:
            tokens.append(f"--udid={udid}")
        if self.positionals:
            if self.use_end_of_options:
                tokens.append("--")
            tokens.extend(self.positionals)
        return tokens

    def to_serve_line(self) -> str:
        line = " ".join(shlex.quote(tok) for tok in self.to_argv())
        return _check_single_line_text(line, "axe command")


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


def _build_axe_command(cmd: dict) -> _AxeCommand | None:
    if not isinstance(cmd, dict) or "op" not in cmd:
        raise ValueError("AXe command dict requires op")
    op = cmd["op"]
    if op == "observe":
        return None
    if op == "touch_hold":
        x = round(finite_float(cmd.get("x"), "x"))
        y = round(finite_float(cmd.get("y"), "y"))
        if x < 0 or y < 0:
            raise ValueError("touch coordinates must be non-negative")
        delay = _fmt_ms_as_s(cmd.get("delay_ms"), "delay_ms")
        return _AxeCommand("touch", ("-x", str(x), "-y", str(y), "--down", "--up", f"--delay={delay}"))
    if op == "drag_hold":
        sx = round(finite_float(cmd.get("start_x"), "start_x"))
        sy = round(finite_float(cmd.get("start_y"), "start_y"))
        ex = round(finite_float(cmd.get("end_x"), "end_x"))
        ey = round(finite_float(cmd.get("end_y"), "end_y"))
        if min(sx, sy, ex, ey) < 0:
            raise ValueError("drag coordinates must be non-negative")
        hold = _fmt_ms_as_s(cmd.get("hold_ms"), "hold_ms")
        dur = _fmt_ms_as_s(cmd.get("duration_ms"), "duration_ms")
        return _AxeCommand(
            "drag",
            (
                f"--start-x={sx}",
                f"--start-y={sy}",
                f"--end-x={ex}",
                f"--end-y={ey}",
                f"--hold={hold}",
                f"--duration={dur}",
                "--steps=40",
            ),
        )
    if op == "draw":
        dur = _fmt_ms_as_s(cmd.get("duration_ms"), "duration_ms")
        parsed = validate_points(cmd.get("points"), field="draw.points")
        pts = []
        for x, y in parsed:
            rx, ry = round(x), round(y)
            if rx < 0 or ry < 0:
                raise ValueError("draw coordinates must be non-negative")
            pts.append(f"{rx},{ry}")
        return _AxeCommand("draw", (f"--duration={dur}",), tuple(pts), use_end_of_options=True)
    if op == "swipe":
        sx = round(finite_float(cmd.get("start_x"), "start_x"))
        sy = round(finite_float(cmd.get("start_y"), "start_y"))
        ex = round(finite_float(cmd.get("end_x"), "end_x"))
        ey = round(finite_float(cmd.get("end_y"), "end_y"))
        if min(sx, sy, ex, ey) < 0:
            raise ValueError("swipe coordinates must be non-negative")
        dur = _fmt_ms_as_s(cmd.get("duration_ms"), "duration_ms")
        return _AxeCommand(
            "swipe",
            (f"--start-x={sx}", f"--start-y={sy}", f"--end-x={ex}", f"--end-y={ey}", f"--duration={dur}"),
        )
    if op == "gesture":
        name = cmd.get("name")
        if not isinstance(name, str) or (name not in _EDGE_PRESETS and name not in _COORD_GESTURES):
            raise ValueError(f"Unsupported iOS gesture: {name}")
        options: list[str] = []
        for key, flag, non_negative in _GESTURE_OPTIONS:
            if key in cmd:
                val = _fmt_num(cmd[key], f"gesture.{key}", non_negative=non_negative)
                if flag.startswith("--"):
                    options.append(f"{flag}={val}")
                else:
                    options.extend([flag, val])
        return _AxeCommand("gesture", tuple(options), (name,), use_end_of_options=True)
    if op == "type":
        raw_text = cmd.get("text")
        if not isinstance(raw_text, str):
            raise ValueError("type.text must be a string")
        _check_single_line_text(raw_text, "type.text")
        return _AxeCommand("type", (), (raw_text,), use_end_of_options=True)
    if op == "key":
        raw_key = cmd.get("key")
        if isinstance(raw_key, bool) or not (
            isinstance(raw_key, int) or (isinstance(raw_key, str) and raw_key.isdigit())
        ):
            raise ValueError(f"key must be an integer HID keycode (0–255), got {raw_key!r}")
        code = int(raw_key)
        if not 0 <= code <= 255:
            raise ValueError("key must be 0–255")
        return _AxeCommand("key", (), (str(code),), use_end_of_options=True)
    if op == "button":
        btn = cmd.get("name")
        if not isinstance(btn, str) or btn not in _BUTTONS:
            raise ValueError(f"Unsupported iOS button: {btn}")
        return _AxeCommand("button", (), (btn,), use_end_of_options=True)
    if op == "a11y":
        return _AxeCommand("describe-ui", ("--minimal-keys",))
    raise ValueError(f"Unsupported iOS broker op: {op}")


def format_axe_command(cmd: dict) -> str | None:
    built = _build_axe_command(cmd)
    return built.to_serve_line() if built is not None else None


def _panel_points(displays_result: dict) -> tuple[int, int, float]:
    panel = displays_result.get("activePanel") or {}
    scale = float(panel.get("pointScale") or 3)
    w_px = float(panel.get("boundsWidth") or panel.get("nativePixelWidth") or 1206)
    h_px = float(panel.get("boundsHeight") or panel.get("nativePixelHeight") or 2622)
    return round(w_px / scale), round(h_px / scale), scale


class _IOSBroker:
    def __init__(self, review: dict, out: Path):
        self.review = review
        self.out = out
        self.ios = dict(review.get("ios") or {})
        self.target = self.ios.get("target", "simulator")
        self.slots = {}
        self._active_udids: set[str] = set()
        self._closing = False
        self.lock = threading.Lock()
        self.started_at = time.time()
        if self.target == "simulator":
            check_simulator_host()
        elif self.target == "device":
            if not self.ios.get("udid"):
                raise ValueError("Physical iOS target requires ios.udid")
            _run(["axe", "doctor", "--udid", self.ios["udid"]], timeout=30)
        else:
            raise ValueError(f"Unsupported iOS target: {self.target}")

    def _create_simulator(self, slot: int) -> tuple[str, bool, bool]:
        name = f"truman-{self.out.name[:8]}-{slot}-{uuid.uuid4().hex[:4]}"
        base_udid = self.ios.get("base_udid")
        if base_udid:
            udid = _run(["xcrun", "simctl", "clone", base_udid, name], timeout=60).stdout.strip()
            return udid, True, False
        device_type = self.ios.get("device_type", "iPhone 17 Pro")
        runtime = self.ios.get("runtime")
        if self.ios.get("cache_base", True):
            cached = ensure_cached_base_simulator(device_type, runtime)
            udid = _run(["xcrun", "simctl", "clone", cached, name], timeout=60).stdout.strip()
            return udid, True, True
        dt, rt = resolve_device_and_runtime(device_type, runtime)
        udid = _run(["xcrun", "simctl", "create", name, dt, rt], timeout=60).stdout.strip()
        return udid, True, False

    def _configure_simulator(self, udid: str, bundle_id: str, *, from_cached_base: bool = False):
        _boot_simulator(udid)
        if not from_cached_base or self.ios.get("keyboards"):
            _apply_base_defaults(udid, self.ios.get("keyboards"))
        if appearance := self.ios.get("appearance"):
            _run(["xcrun", "simctl", "ui", udid, "appearance", appearance], check=False)
        for service, action in (self.ios.get("permissions") or {}).items():
            _run(["xcrun", "simctl", "privacy", udid, action, service, bundle_id], check=False)

    def _launch_app(self, udid: str, app_path: Path | None, bundle_id: str) -> int | None:
        args = [str(a) for a in (self.ios.get("launch_args") or [])]
        if self.target == "simulator":
            if app_path is not None:
                _run(["xcrun", "simctl", "install", udid, str(app_path)], timeout=120)
            if app_data := self.ios.get("app_data"):
                _run(["xcrun", "simctl", "install_app_data", udid, str(Path(app_data).resolve())], timeout=60)
            env = dict(os.environ)
            for k, v in (self.ios.get("launch_env") or {}).items():
                env[f"SIMCTL_CHILD_{k}"] = str(v)
            res = _run(["xcrun", "simctl", "launch", udid, bundle_id, *args], env=env, timeout=60)
            tokens = res.stdout.strip().split()
            return int(tokens[-1]) if tokens and tokens[-1].isdigit() else None
        if app_path is not None:
            _run(["xcrun", "devicectl", "device", "install", "app", "--device", udid, str(app_path)], timeout=120)
        cmd = ["xcrun", "devicectl", "device", "process", "launch", "--device", udid, bundle_id]
        if args:
            cmd.extend(["--", *args])
        _run(cmd, timeout=60)
        return None

    def _app_alive(self, state: dict) -> bool:
        pid = state.get("pid")
        if self.target != "simulator" or not pid:
            return True
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def _screenshot_1x(self, state: dict, step: int) -> bytes:
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / "full.png"
            scaled = Path(tmp) / "scaled.png"
            if state.get("axe"):
                state["axe"].run(f"screenshot --output {shlex.quote(str(full))}")
            else:
                _run(["axe", "screenshot", "--udid", state["udid"], "--output", str(full)], timeout=30)
            w_pt, h_pt = state["width"], state["height"]
            if self.out.is_dir():
                archive = self.out / f"ios-slot-{state['slot']}-step-{step}-full.png"
                shutil.copyfile(full, archive)
            if shutil.which("sips"):
                _run(["sips", "-z", str(h_pt), str(w_pt), str(full), "--out", str(scaled)], timeout=15)
                return scaled.read_bytes()
            return full.read_bytes()

    def _open(self, slot: int) -> dict:
        app_raw = self.ios.get("app")
        app_path = Path(app_raw).expanduser().resolve() if app_raw else None
        if app_path is not None and not app_path.exists():
            raise ValueError(f"iOS app bundle not found: {app_path}")
        bundle_id = resolve_bundle_id(app_path, self.ios.get("bundle_id")) if app_path else self.ios.get("bundle_id")
        if not bundle_id:
            raise ValueError("Specify ios.app or ios.bundle_id")
        if self.target == "simulator":
            with self.lock:
                if self._closing:
                    raise RuntimeError("iOS broker is closing")
            udid, owned, from_cached_base = self._create_simulator(slot)
            with self.lock:
                self._active_udids.add(udid)
            axe_session = None
            video_proc = None
            try:
                self._configure_simulator(udid, bundle_id, from_cached_base=from_cached_base)
                pid = self._launch_app(udid, app_path, bundle_id)
                axe_session = _AxeSession(udid)
                displays = axe_session.run("displays --verbose")
                width, height, scale = _panel_points(displays)
                if self.ios.get("record_video"):
                    video_path = self.out / f"ios-slot-{slot}.mp4"
                    video_proc = subprocess.Popen(
                        ["xcrun", "simctl", "io", udid, "recordVideo", "--codec=h264", "--force", str(video_path)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                state = {
                    "slot": slot,
                    "udid": udid,
                    "owned": owned,
                    "bundle_id": bundle_id,
                    "pid": pid,
                    "axe": axe_session,
                    "width": width,
                    "height": height,
                    "scale": scale,
                    "video": video_proc,
                }
                with self.lock:
                    if self._closing:
                        raise RuntimeError("iOS broker is closing")
                    self.slots[slot] = state
            except BaseException:
                _stop_video(video_proc)
                if axe_session:
                    axe_session.close()
                _destroy_simulator(udid)
                with self.lock:
                    self._active_udids.discard(udid)
                raise
        else:
            udid = self.ios["udid"]
            owned = False
            pid = self._launch_app(udid, app_path, bundle_id)
            width, height, scale = 390, 844, 3
            state = {
                "slot": slot,
                "udid": udid,
                "owned": owned,
                "bundle_id": bundle_id,
                "pid": pid,
                "axe": None,
                "width": width,
                "height": height,
                "scale": scale,
                "video": None,
            }
            with self.lock:
                if self._closing:
                    raise RuntimeError("iOS broker is closing")
                self.slots[slot] = state
        return {
            "udid": udid,
            "target": self.target,
            "width": width,
            "height": height,
            "scale": scale,
            "bundle_id": bundle_id,
        }

    def _act(self, slot: int, step: int, command: dict) -> dict:
        with self.lock:
            state = self.slots[slot]
        if command["op"] == "wait":
            time.sleep(command["ms"] / 1000)
            a11y = None
        else:
            axe_cmd = _build_axe_command(command)
            a11y = None
            if axe_cmd is not None:
                if state.get("axe"):
                    res = state["axe"].run(axe_cmd.to_serve_line())
                else:
                    raw = _run(["axe", "--output", "json", *axe_cmd.to_argv(udid=state["udid"])], timeout=30)
                    res = (json.loads(raw.stdout).get("data") or {}).get("result")
                if command["op"] == "a11y":
                    a11y = json.dumps(res, ensure_ascii=False)[:16000]
            time.sleep(0.18)
        png = self._screenshot_1x(state, step)
        crashed = not self._app_alive(state)
        return {
            "image": base64.b64encode(png).decode(),
            "width": state["width"],
            "height": state["height"],
            "a11y": a11y,
            "crashed": crashed,
        }

    def _snapshot(self, slot: int, session: str, stage: int) -> dict[str, str]:
        with self.lock:
            state = self.slots.get(slot)
        if not state or self.target != "simulator":
            return {}
        collected = {}
        dest_dir = self.out / session / str(stage)
        dest_dir.mkdir(parents=True, exist_ok=True)
        res = _run(
            ["xcrun", "simctl", "get_app_container", state["udid"], state["bundle_id"], "data"],
            check=False,
            timeout=15,
        )
        if res.returncode == 0 and res.stdout.strip():
            data_root = Path(res.stdout.strip())
            for rel in self.ios.get("capture_paths") or ["Documents"]:
                target = (data_root / rel).resolve()
                if not target.is_relative_to(data_root.resolve()) or not target.exists():
                    continue
                files = [target] if target.is_file() else [p for p in target.rglob("*") if p.is_file() and not p.is_symlink()]
                for f in files:
                    data = f.read_bytes()
                    if len(data) > 8 << 20:
                        continue
                    rel_name = str(f.relative_to(data_root)).replace("/", "__")
                    (dest_dir / rel_name).write_bytes(data)
                    collected[rel_name] = data.decode(errors="replace")
        if DIAGNOSTIC_REPORTS.is_dir():
            for crash in DIAGNOSTIC_REPORTS.glob("*.ips"):
                with suppress(OSError):
                    if crash.stat().st_mtime >= self.started_at:
                        text = crash.read_text(errors="replace")
                        if state["bundle_id"] in text[:4096]:
                            name = f"crash__{crash.name}"
                            (dest_dir / name).write_text(text)
                            collected[name] = text[:16000]
        return collected

    def _close(self, slot: int):
        with self.lock:
            state = self.slots.pop(slot, None)
        if not state:
            return
        _stop_video(state.get("video"))
        if state.get("axe"):
            state["axe"].close()
        if self.target == "simulator":
            _run(["xcrun", "simctl", "terminate", state["udid"], state["bundle_id"]], check=False, timeout=15)
            if state.get("owned"):
                _destroy_simulator(state["udid"])
                with self.lock:
                    self._active_udids.discard(state["udid"])
                return
        _terminate_hid_brokers(state["udid"])

    def begin_close(self):
        with self.lock:
            self._closing = True

    def handle(self, event: dict):
        sub = event["sub"]
        if sub == "open":
            return self._open(int(event["slot"]))
        if sub == "act":
            return self._act(int(event["slot"]), int(event["step"]), event["command"])
        if sub == "snapshot":
            return self._snapshot(int(event["slot"]), event["session"], int(event["stage"]))
        if sub == "close":
            self._close(int(event["slot"]))
            return {"closed": True}
        raise ValueError(f"Unknown iOS broker sub-op: {sub}")

    def close_all(self):
        with self.lock:
            self._closing = True
            slots = list(self.slots.keys())
        for slot in slots:
            self._close(slot)
        with self.lock:
            stray = list(self._active_udids)
            self._active_udids.clear()
        for udid in stray:
            _destroy_simulator(udid)


def __getattr__(name: str):
    if name == "IOSBroker":
        raise ImportError(
            "IOSBroker is private to Truman's host broker and cannot be imported directly. "
            "Use `truman run --surface ios` or `truman.IOSDeviceAdapter` inside `truman.run_study()` / `truman.replay_study()`."
        )
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
