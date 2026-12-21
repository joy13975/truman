import base64
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from truman.cli import checksum, main
from truman.ios_broker import _panel_points, check_simulator_host, format_axe_command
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
            "touch -x 120 -y 340 --down --up --delay 0.6",
        )
        self.assertEqual(
            format_axe_command(
                {"op": "drag_hold", "start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40, "hold_ms": 500, "duration_ms": 400}
            ),
            "drag --start-x 10 --start-y 20 --end-x 30 --end-y 40 --hold 0.5 --duration 0.4 --steps 40",
        )
        self.assertEqual(
            format_axe_command({"op": "draw", "points": [[1, 2], [3, 4]], "duration_ms": 250}),
            "draw 1,2 3,4 --duration 0.25",
        )
        self.assertEqual(
            format_axe_command({"op": "gesture", "name": "pinch", "x": 200, "y": 400, "scale": 2}),
            "gesture pinch -x 200 -y 400 --scale 2",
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

    def test_app_alive_uses_host_process_table_for_simulator(self):
        from truman.ios_broker import IOSBroker

        broker = IOSBroker.__new__(IOSBroker)
        broker.target = "simulator"
        self.assertTrue(broker._app_alive({"pid": os.getpid()}))
        self.assertFalse(broker._app_alive({"pid": 99999999}))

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
