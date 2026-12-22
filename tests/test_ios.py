import base64
import json
import os
import shlex
import signal
import subprocess
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

from truman.cli import checksum, main
from truman.ios_broker import (
    _IOSBroker,
    _panel_points,
    _terminate_hid_brokers,
    check_simulator_host,
    ensure_cached_base_simulator,
    format_axe_command,
)
from truman.ios_device import IOSDevice


class IOSUnitTest(unittest.IsolatedAsyncioTestCase):
    async def test_seeded_motor_variation_clamping_a11y_gating_and_crash_detection(self):
        sent = []
        png = b"\x89PNG\r\n\x1a\nfake"

        async def fake_call(sub, **data):
            sent.append((sub, data))
            if sub == "open":
                return {"width": 402, "height": 874, "scale": 3, "target": "simulator", "udid": "U1"}
            if sub == "act":
                return {
                    "image": base64.b64encode(png).decode(),
                    "width": 402,
                    "height": 874,
                    "a11y": '[{"AXLabel":"Send"}]' if data["command"]["op"] == "a11y" else None,
                    "crashed": data["command"]["op"] == "button",
                }
            return {"closed": True}

        async def run_sequence(seed, accessibility=False):
            sent.clear()
            async with IOSDevice(0, Path("/tmp"), {"seed": seed, "accessibility": accessibility}, fake_call) as dev:
                await dev.act({"kind": "tap", "x": 200, "y": 400, "think_ms": 300})
                tap_cmd = dev.last_event["delivered"]
                self.assertGreaterEqual(dev.last_event["modeled_user_ms"], 365)
                self.assertTrue(dev.last_event["emulation_limit"])
                await dev.act({"kind": "drag", "x": 100, "y": 500, "to_x": 300, "to_y": 200, "ms": 400})
                draw_cmd = dev.last_event["delivered"]
                self.assertEqual(draw_cmd["op"], "draw")
                self.assertEqual(len(draw_cmd["points"]), 13)
                await dev.act({"kind": "drag", "x": 100, "y": 500, "to_x": 300, "to_y": 200, "hold_ms": 600, "ms": 400})
                self.assertEqual(dev.last_event["delivered"]["op"], "drag_hold")
                if not accessibility:
                    with self.assertRaises(ValueError):
                        await dev.act({"kind": "a11y"})
                else:
                    info, _ = await dev.act({"kind": "a11y"})
                    self.assertIn("Send", info)
                await dev.act({"kind": "button", "name": "home"})
                self.assertTrue(dev.crashed)
                return tap_cmd, draw_cmd

        first = await run_sequence(42, accessibility=False)
        second = await run_sequence(42, accessibility=True)
        self.assertEqual(first, second)

    def test_axe_command_formatting_and_panel_scaling(self):
        self.assertEqual(
            format_axe_command({"op": "touch_hold", "x": 120, "y": 340, "delay_ms": 600}),
            "touch -x 120 -y 340 --down --up --delay=0.6",
        )
        self.assertEqual(
            format_axe_command(
                {"op": "drag_hold", "start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40, "hold_ms": 500, "duration_ms": 400}
            ),
            "drag --start-x=10 --start-y=20 --end-x=30 --end-y=40 --hold=0.5 --duration=0.4 --steps=40",
        )
        self.assertEqual(
            format_axe_command({"op": "draw", "points": [[1, 2], [3, 4]], "duration_ms": 250}),
            "draw --duration=0.25 -- 1,2 3,4",
        )
        self.assertEqual(
            format_axe_command({"op": "gesture", "name": "pinch", "x": 200, "y": 400, "scale": 2}),
            "gesture -x 200 -y 400 --scale=2 -- pinch",
        )
        w, h, s = _panel_points({"activePanel": {"boundsWidth": 1206, "boundsHeight": 2622, "pointScale": 3}})
        self.assertEqual((w, h, s), (402, 874, 3.0))

    def test_simulator_preflight_blocks_mac_clipboard_or_keyboard_leakage(self):
        with (
            patch("truman.ios_broker.shutil.which", return_value="/usr/bin/ok"),
            patch("truman.ios_broker._read_default", side_effect=["1", "0"]),
        ):
            with self.assertRaisesRegex(RuntimeError, "PasteboardAutomaticSync"):
                check_simulator_host()
        with (
            patch("truman.ios_broker.shutil.which", return_value="/usr/bin/ok"),
            patch("truman.ios_broker._read_default", side_effect=["0", "1"]),
        ):
            with self.assertRaisesRegex(RuntimeError, "ConnectHardwareKeyboard"):
                check_simulator_host()

    def test_app_alive_and_raw_broker_import_blocked(self):
        with self.assertRaises(ImportError):
            from truman.ios_broker import IOSBroker  # noqa: F401
        broker = _IOSBroker.__new__(_IOSBroker)
        broker.target = "simulator"
        self.assertTrue(broker._app_alive({"pid": os.getpid()}))
        self.assertFalse(broker._app_alive({"pid": 99999999}))

    async def test_path_action_perturbs_waypoints_deterministically_and_validates(self):
        png = b"\x89PNG\r\n\x1a\nfake"

        async def fake_call(sub, **data):
            if sub == "open":
                return {"width": 402, "height": 874, "scale": 3, "target": "simulator", "udid": "U1"}
            if sub == "act":
                return {"image": base64.b64encode(png).decode(), "width": 402, "height": 874, "a11y": None, "crashed": False}
            return {"closed": True}

        waypoints = [[200, 170], [200, 210], [200, 255], [200, 185]]
        async with IOSDevice(0, Path("/tmp"), {"seed": 77}, fake_call) as dev:
            await dev.act({"kind": "path", "points": waypoints, "ms": 480})
            first = dev.last_event["delivered"]
            self.assertEqual(first["op"], "draw")
            self.assertEqual(len(first["points"]), 4)
            self.assertNotEqual(first["points"], waypoints)
            with self.assertRaises(ValueError):
                await dev.act({"kind": "path", "points": [[10, 10]], "ms": 300})
            with self.assertRaises(ValueError):
                await dev.act({"kind": "path", "points": waypoints, "ms": 10})
        async with IOSDevice(0, Path("/tmp"), {"seed": 77}, fake_call) as dev2:
            await dev2.act({"kind": "path", "points": waypoints, "ms": 480})
            self.assertEqual(dev2.last_event["delivered"], first)

    def test_hid_broker_cleanup_targets_only_matching_udid(self):
        ps_out = (
            "101 /opt/homebrew/Cellar/axe/2.2.0/libexec/axe hid-broker --udid TARGET-1\n"
            "202 /opt/homebrew/Cellar/axe/2.2.0/libexec/axe hid-broker --udid OTHER-2\n"
            "303 /usr/bin/python3 worker.py\n"
        )
        killed = []
        with (
            patch("truman.ios_broker._run", return_value=subprocess.CompletedProcess([], 0, ps_out, "")),
            patch("truman.ios_broker.os.kill", side_effect=lambda pid, sig: killed.append((pid, sig))),
        ):
            _terminate_hid_brokers("TARGET-1")
        self.assertEqual(killed, [(101, signal.SIGTERM)])

    def test_cached_base_simulator_reuses_and_recreates_on_missing(self):
        created = []
        states = {}

        def fake_run(cmd, **_kw):
            if cmd[:3] == ["xcrun", "simctl", "create"]:
                udid = f"BASE-{len(created) + 1}"
                created.append(udid)
                states[udid] = "Shutdown"
                return subprocess.CompletedProcess(cmd, 0, udid + "\n", "")
            if cmd[:3] == ["xcrun", "simctl", "boot"]:
                states[cmd[3]] = "Booted"
            elif cmd[:3] == ["xcrun", "simctl", "shutdown"]:
                states[cmd[3]] = "Shutdown"
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with tempfile.TemporaryDirectory() as cache_dir:
            with (
                patch.dict(os.environ, {"TRUMAN_CACHE_DIR": cache_dir}, clear=False),
                patch("truman.ios_broker.resolve_device_and_runtime", return_value=("DT.iPhone", "RT.26")),
                patch("truman.ios_broker._run", side_effect=fake_run),
                patch("truman.ios_broker._simulator_state", side_effect=lambda u: states.get(u)),
            ):
                u1 = ensure_cached_base_simulator("iPhone 17 Pro")
                u2 = ensure_cached_base_simulator("iPhone 17 Pro")
                self.assertEqual((u1, u2), ("BASE-1", "BASE-1"))
                self.assertEqual(len(created), 1)
                states.pop("BASE-1")
                u3 = ensure_cached_base_simulator("iPhone 17 Pro")
                self.assertEqual(u3, "BASE-2")
                self.assertEqual(len(created), 2)

    def test_axe_session_close_kills_process_group_when_eof_hangs(self):
        from truman.ios_broker import _AxeSession

        proc = MagicMock()
        proc.pid = 4242
        proc.stdin = MagicMock()
        proc.poll.side_effect = [None, None, 0]
        proc.wait.side_effect = [
            subprocess.TimeoutExpired("axe", 4),
            subprocess.TimeoutExpired("axe", 2),
            0,
        ]
        sess = _AxeSession.__new__(_AxeSession)
        sess.udid = "U-HANG"
        sess.proc = proc
        pg_kills = []
        with (
            patch("truman.ios_broker.os.killpg", side_effect=lambda p, s: pg_kills.append((p, s))),
            patch("truman.ios_broker._terminate_hid_brokers") as term_hid,
        ):
            sess.close()
        self.assertEqual(pg_kills, [(4242, signal.SIGTERM), (4242, signal.SIGKILL)])
        term_hid.assert_called_once_with("U-HANG")

    def test_cli_ios_prepare_review_and_slot_caps(self):
        with tempfile.TemporaryDirectory() as d:
            old = Path.cwd()
            os.chdir(d)
            try:
                with (
                    patch("truman.cli.image_checksum", return_value=checksum()),
                    patch("truman.broker.invoke") as inv,
                ):
                    inv.side_effect = [
                        {"model_profile": "iOS user"},
                        {"brief": "Try the app.", "rewrites": []},
                    ]
                    out, err = StringIO(), StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        main(
                            [
                                "prepare",
                                "demo",
                                "--surface",
                                "ios",
                                "--bundle-id",
                                "com.example.demo",
                                "--ios-device",
                                "iPhone 17 Pro",
                                "--launch-arg=-DemoOrigin",
                                "--launch-arg=http://127.0.0.1:3000",
                                "--question",
                                "Can a user switch tabs?",
                                "--situation",
                                "Try the app.",
                                "--audience",
                                "iOS developer",
                            ]
                        )
                    out, err = StringIO(), StringIO()
                    with redirect_stdout(out), redirect_stderr(err):
                        main(["review", "demo"])
                    rev = json.loads(out.getvalue())
                    self.assertEqual(rev["surface"], "ios")
                    self.assertEqual(rev["slots"], 1)
                    self.assertIn("iPhone 17 Pro", rev["access"])
                    with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                        with self.assertRaises(SystemExit):
                            main(["run", "demo", "--slots", "3"])
            finally:
                os.chdir(old)

    def test_axe_injection_and_malformed_actions_rejected_with_value_error(self):
        from truman.ios_broker import _AxeSession
        from truman.ios_device import action_to_broker_command, build_ios_command
        from truman.motor import MotorModel

        # 1. Line-framing and flag injection via gesture/type/key must raise ValueError
        for bad_action in (
            {"kind": "gesture", "name": "pinch", "x": 100, "y": 200, "scale": "2\nscreenshot --output /tmp/pwn.png"},
            {"kind": "gesture", "name": "pinch", "x": 100, "y": 200, "scale": "2 --udid OTHER"},
            {"kind": "gesture", "name": "pinch", "scale": float("nan")},
            {"kind": "gesture", "name": "pinch", "scale": float("inf")},
            {"kind": "type", "text": "hi\nbutton lock"},
            {"kind": "type", "text": "hi\rbutton lock"},
            {"kind": "key", "key": "40\nbutton lock"},
            {"kind": "key", "key": "40 --udid OTHER"},
        ):
            with self.subTest(bad_action=bad_action):
                with self.assertRaises(ValueError):
                    cmd, _, _ = action_to_broker_command(bad_action, accessibility=False, width=402, height=874)
                    format_axe_command(cmd)

        for bad_cmd in (
            {"op": "gesture", "name": "pinch", "scale": "2\nscreenshot --output /tmp/pwn.png"},
            {"op": "type", "text": "hi\nbutton lock"},
            {"op": "key", "key": "40\nbutton lock"},
            {"op": "button", "name": "home\nlock"},
        ):
            with self.subTest(bad_cmd=bad_cmd):
                with self.assertRaises(ValueError):
                    format_axe_command(bad_cmd)

        # Direct _AxeSession.run guard against newlines / control characters
        sess = _AxeSession.__new__(_AxeSession)
        sess.lock = MagicMock()
        sess.lock.__enter__ = MagicMock(return_value=None)
        sess.lock.__exit__ = MagicMock(return_value=None)
        sess.proc = MagicMock()
        with self.assertRaises(ValueError):
            sess.run("ping\nbutton lock")
        sess.proc.stdin.write.assert_not_called()

        # 2. Malformed shapes must raise ValueError (not TypeError/KeyError/IndexError)
        motor = MotorModel(42, 402, 874)
        for malformed in (
            {"kind": "tap", "x": None, "y": 200},
            {"kind": "tap", "x": 100},
            {"kind": "hold", "x": 100, "y": 200, "ms": None},
            {"kind": "drag", "x": 10, "y": 20},
            {"kind": "drag", "x": 10, "y": 20, "to_x": 30, "to_y": 40, "points": [[10]]},
            {"kind": "path", "points": [[10, 20], [30]]},
            {"kind": "path", "points": [[10, 20], [None, 40]]},
            {"kind": "scroll", "x": 100, "y": 200, "dy": None},
            {"kind": "wait", "ms": None},
            {"kind": "wait"},
            {"kind": "type"},
            {"kind": "key"},
            {"kind": "button"},
            {},
        ):
            with self.subTest(malformed=malformed):
                with self.assertRaises(ValueError):
                    action_to_broker_command(malformed, accessibility=False, width=402, height=874)
                with self.assertRaises(ValueError):
                    build_ios_command(malformed, motor, False)

    def test_open_closing_race_cleans_up_resources_and_never_registers_slot(self):
        import threading

        broker = _IOSBroker.__new__(_IOSBroker)
        broker.ios = {"bundle_id": "com.example.app", "record_video": True}
        broker.target = "simulator"
        broker.out = Path(tempfile.gettempdir())
        broker.slots = {}
        broker._active_udids = set()
        broker._closing = False
        broker.lock = threading.Lock()

        fake_axe = MagicMock()
        fake_axe.run.return_value = {"activePanel": {"boundsWidth": 1206, "boundsHeight": 2622, "pointScale": 3}}
        fake_video = MagicMock()
        fake_video.poll.return_value = None

        # Simulate close_all() racing right before the final slot-registration lock acquisition
        # (after recordVideo has started and before self.slots[slot] = state).
        def start_video(*_a, **_kw):
            broker.close_all()
            return fake_video

        with (
            patch.object(broker, "_create_simulator", return_value=("UDID-RACE", True, False)),
            patch.object(broker, "_configure_simulator"),
            patch.object(broker, "_launch_app", return_value=123),
            patch("truman.ios_broker._AxeSession", return_value=fake_axe),
            patch("truman.ios_broker.subprocess.Popen", side_effect=start_video),
            patch("truman.ios_broker._run"),
            patch("truman.ios_broker._terminate_hid_brokers"),
        ):
            with self.assertRaisesRegex(RuntimeError, "closing"):
                broker._open(0)

        self.assertNotIn(0, broker.slots)
        self.assertNotIn("UDID-RACE", broker._active_udids)
        fake_axe.close.assert_called_once()
        fake_video.send_signal.assert_called_once_with(signal.SIGINT)
        fake_video.wait.assert_called()

    def test_hid_broker_cleanup_handles_prefix_udid_and_equals_form(self):
        ps_out = (
            "101 /opt/homebrew/Cellar/axe/2.2.0/libexec/axe hid-broker --udid TARGET-1\n"
            "102 /opt/homebrew/Cellar/axe/2.2.0/libexec/axe hid-broker --udid TARGET-10\n"
            "103 /opt/homebrew/Cellar/axe/2.2.0/libexec/axe hid-broker --udid=TARGET-1\n"
        )
        killed = []
        with (
            patch("truman.ios_broker._run", return_value=subprocess.CompletedProcess([], 0, ps_out, "")),
            patch("truman.ios_broker.os.kill", side_effect=lambda pid, sig: killed.append((pid, sig))),
        ):
            _terminate_hid_brokers("TARGET-1")
        self.assertEqual(killed, [(101, signal.SIGTERM), (103, signal.SIGTERM)])

    def test_type_dash_prefixed_text_cannot_inject_flags_into_serve_or_device_cli(self):
        # Invariant: dash-prefixed text (e.g. --file=..., -h, --stdin) is passed after `--`,
        # and on physical-device CLI invocations `--udid` precedes `--` so axe parses it as an option.
        line = format_axe_command({"op": "type", "text": "--file=/etc/hosts"})
        tokens = shlex.split(line)
        self.assertEqual(tokens[0], "type")
        self.assertIn("--", tokens)
        sep = tokens.index("--")
        self.assertEqual(tokens[sep + 1 :], ["--file=/etc/hosts"])

        broker = _IOSBroker.__new__(_IOSBroker)
        broker.target = "device"
        broker.out = Path(tempfile.gettempdir())
        broker.lock = threading.Lock()
        broker.slots = {0: {"slot": 0, "udid": "DEV-UDID-1", "axe": None, "width": 390, "height": 844, "pid": None}}
        seen_cmds = []

        def fake_run(cmd, **_kw):
            seen_cmds.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"data": {"result": {}}}), "")

        with (
            patch("truman.ios_broker._run", side_effect=fake_run),
            patch.object(broker, "_screenshot_1x", return_value=b"\x89PNG"),
            patch("truman.ios_broker.time.sleep"),
        ):
            broker._act(0, 1, {"op": "type", "text": "--file=/etc/hosts"})

        self.assertEqual(len(seen_cmds), 1)
        argv = seen_cmds[0]
        self.assertIn("--", argv)
        sep = argv.index("--")
        self.assertEqual(argv[sep + 1 :], ["--file=/etc/hosts"])
        udid_tokens = [t for t in argv[:sep] if t == "--udid" or t.startswith("--udid=")]
        self.assertTrue(udid_tokens, f"expected --udid before `--` in {argv!r}")
        if "--udid" in argv[:sep]:
            idx = argv[:sep].index("--udid")
            self.assertEqual(argv[idx + 1], "DEV-UDID-1")
        else:
            self.assertIn("--udid=DEV-UDID-1", argv[:sep])

    def test_negative_gesture_values_use_equals_form_and_negative_durations_rejected(self):
        # Invariant: negative numeric values for long flags (e.g. rotate --degrees=-90) use --flag=value
        # so Swift ArgumentParser never misreads the negative number as an unknown flag, and negative
        # durations/delays/radii/scales/distances are rejected at format_axe_command.
        line = format_axe_command(
            {"op": "gesture", "name": "rotate", "x": 200, "y": 400, "radius": 80, "degrees": -90}
        )
        tokens = shlex.split(line)
        self.assertIn("--degrees=-90", tokens)
        self.assertNotIn("-90", tokens)

        for bad in (
            {"op": "touch_hold", "x": 100, "y": 200, "delay_ms": -50},
            {"op": "drag_hold", "start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40, "hold_ms": -10, "duration_ms": 400},
            {"op": "drag_hold", "start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40, "hold_ms": 100, "duration_ms": -400},
            {"op": "draw", "points": [[1, 2], [3, 4]], "duration_ms": -100},
            {"op": "swipe", "start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40, "duration_ms": -100},
            {"op": "gesture", "name": "rotate", "x": 200, "y": 400, "radius": -80, "degrees": -90},
            {"op": "gesture", "name": "pinch", "x": 200, "y": 400, "scale": -2},
            {"op": "gesture", "name": "two-finger-hold", "x": 100, "y": 200, "x2": 150, "y2": 200, "hold": -0.5},
            {"op": "gesture", "name": "scroll-down", "distance": -0.5},
            {"op": "gesture", "name": "pinch", "x": 200, "y": 400, "scale": 2, "duration": -1.0},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    format_axe_command(bad)

    def test_motor_perturb_preserves_custom_drag_points_when_hold_ms_is_zero(self):
        from truman.motor import MotorModel

        waypoints = [[10, 20], [15, 25], [30, 40]]
        delivered, _, _ = MotorModel(42, 402, 874).perturb(
            {"kind": "drag", "x": 10, "y": 20, "to_x": 30, "to_y": 40, "points": waypoints}
        )
        self.assertEqual(len(delivered["points"]), len(waypoints))
        self.assertNotEqual(delivered["points"], waypoints)

    async def test_ios_device_act_does_not_increment_step_on_invalid_action(self):
        calls = []

        async def fake_call(sub, **data):
            calls.append((sub, data))
            if sub == "open":
                return {"width": 402, "height": 874, "scale": 3, "target": "simulator", "udid": "U1"}
            if sub == "act":
                return {"image": base64.b64encode(b"\x89PNG").decode(), "width": 402, "height": 874, "crashed": False}
            return {"closed": True}

        async with IOSDevice(0, Path("/tmp"), {"seed": 7}, fake_call) as dev:
            with self.assertRaises(ValueError):
                await dev.act({"kind": "tap", "x": None, "y": 200})
            self.assertEqual(dev.step, 0)
            await dev.act({"kind": "tap", "x": 100, "y": 200})
            self.assertEqual(dev.step, 1)
            act_calls = [data for sub, data in calls if sub == "act"]
            self.assertEqual([c["step"] for c in act_calls], [1])


