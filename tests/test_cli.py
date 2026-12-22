import json
import os
import tempfile
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from truman.cli import checksum, main


class Host(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temp.name)
        Path(".qa").mkdir()
        self.overlay = Path(".qa/spring.json")
        self.overlay.write_text(
            json.dumps(
                dict(
                    surface="terminal",
                    question="Find the export?",
                    situation="Send a report.",
                    participant="agent",
                )
            )
        )
        image = patch("truman.cli.image_checksum", return_value=checksum())
        image.start()
        self.addCleanup(image.stop)
        broker = patch("truman.broker.invoke")
        self.invoke = broker.start()
        self.addCleanup(broker.stop)
        self.invoke.return_value = dict(brief="Send a report.", rewrites=[])
        self.call("prepare", "spring")

    def call(self, *args):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
            main(list(args))
        return out.getvalue()

    def test_changed_inputs_require_review(self):
        self.overlay.write_text("{}")
        with self.assertRaises(SystemExit):
            self.call("run", "spring")
        self.assertEqual(self.invoke.call_count, 1)

    def test_restart_keeps_interrupted_attempt_and_approved_brief(self):
        self.invoke.side_effect = KeyboardInterrupt()
        with self.assertRaises(SystemExit) as interrupted:
            self.call("run", "spring")
        self.assertEqual(interrupted.exception.code, 130)
        (attempt,) = Path(".truman/runs").iterdir()
        prior = (attempt / "report.json").read_bytes()
        self.assertIn(b"interrupted", prior)
        self.invoke.side_effect = None
        self.invoke.return_value = [dict(id="fresh", snapshots=[], answers=[], interview=[])]
        report = self.call("restart", attempt.name)
        self.assertIn(attempt.name, report)
        self.assertEqual((attempt / "report.json").read_bytes(), prior)
        self.assertEqual(self.invoke.call_args.args[0]["review"]["brief"], "Send a report.")

    def test_check_sees_deliverables_after_run_and_cannot_become_a_device_tool(self):
        config = json.loads(self.overlay.read_text())
        config["check"] = [
            "python3",
            "-c",
            "import sys,json; print(json.dumps({'status': 'wrong' if json.load(sys.stdin)['snapshots'][0]['receipt']=='0' else 'correct'}))",
        ]
        self.overlay.write_text(json.dumps(config))
        self.call("prepare", "spring")
        self.invoke.return_value = [
            dict(id="a", snapshots=[{"receipt": "0"}], answers=["done"], interview=[])
        ]
        self.assertIn("wrong", self.call("run", "spring"))
        self.assertNotIn("check", self.invoke.call_args.args[0]["review"])

    def test_stale_image_stops_before_inference(self):
        with patch("truman.cli.image_checksum", return_value="old-build"):
            with self.assertRaises(SystemExit):
                self.call("run", "spring")
        self.assertEqual(self.invoke.call_count, 1)

    def test_replay_keeps_revision_and_seed(self):
        self.invoke.return_value = [dict(id="a", seed=401, snapshots=[], answers=[], interview=[])]
        report = json.loads(self.call("run", "spring"))
        log = Path(".truman/runs") / report["id"] / "events.jsonl"
        events = [
            dict(op="before", session="a", action={"kind": "observe"}),
            dict(op="followup", session="a"),
            dict(op="before", session="a", action={"kind": "click"}),
        ]
        log.write_text("\n".join(map(json.dumps, events)))
        self.call("replay", report["id"])
        job = self.invoke.call_args.args[0]
        self.assertEqual(job["review"]["seed"], 401)
        self.assertEqual([a["kind"] for a in job["replay"]], ["observe", "followup", "click"])

    def test_dry_run_shows_access_and_enforced_limits_without_starting(self):
        review = json.loads(self.call("review", "spring"))
        self.assertEqual(self.invoke.call_count, 1)
        self.assertIn("terminal", review["access"])
        self.invoke.return_value = []
        self.call("run", "spring")
        job = self.invoke.call_args.args[0]
        for key in ("timeout", "calls"):
            self.assertGreater(review["limits"][key], 0)
            self.assertEqual(review["limits"][key], job[key])

    def test_lost_device_cannot_be_scored_as_a_product_defect(self):
        source = json.loads(self.overlay.read_text())
        source["check"] = ["false"]
        self.overlay.write_text(json.dumps(source))
        self.call("prepare", "spring")
        self.invoke.return_value = [dict(id="broken", interrupted=True)]
        with self.assertRaises(SystemExit):
            self.call("run", "spring")
        report = json.loads(next(Path(".truman/runs").glob("*/report.json")).read_text())
        self.assertEqual(report["status"], "unproven")

    def test_select_ignores_scenarios_without_path_patterns(self):
        from truman.cli import select

        Path(".qa/scoped.json").write_text(json.dumps({"paths": ["src/billing/*"]}))
        self.assertEqual(select(["src/billing/export.py"]), ["scoped"])
        self.assertEqual(select(["README.md"]), [])

    def test_unknown_cost_is_none_and_usage_separates_roles(self):
        from truman.cli import _summarize_usage

        summary = _summarize_usage(
            [
                {"role": "review", "served": "m1", "usage": {"total_tokens": 100}, "cost": None},
                {"role": "participant", "served": "m1", "usage": {"total_tokens": 250}, "cost": None},
            ]
        )
        self.assertIsNone(summary["known_cost"])
        self.assertEqual(summary["unknown_cost_requests"], 2)
        self.assertEqual(summary["by_role"]["review"]["known_tokens"], 100)
        self.assertEqual(summary["by_role"]["participant"]["known_tokens"], 250)

    def test_restart_deducts_root_budget_and_enforces_attempt_ceiling(self):
        self.invoke.return_value = [dict(id="p1", snapshots=[], answers=["ok"], interview="")]
        first = json.loads(self.call("run", "spring", "--max-cost", "1.0"))
        first_report = Path(".truman/runs") / first["id"] / "report.json"
        data = json.loads(first_report.read_text())
        data["resources"] = {"op": "resources", "calls": 20, "peak_bytes": 1}
        data["inference"] = {"known_cost": 0.4}
        data["elapsed_s"] = 100.0
        first_report.write_text(json.dumps(data))

        second = json.loads(self.call("restart", first["id"]))
        job2 = self.invoke.call_args.args[0]
        self.assertEqual(job2["calls"], 44)
        self.assertAlmostEqual(job2["timeout"], 320.0, places=1)
        self.assertAlmostEqual(job2["max_cost"], 0.6, places=4)
        self.assertEqual(second["attempt"], 2)

        third = json.loads(self.call("restart", second["id"]))
        self.assertEqual(third["attempt"], 3)
        with self.assertRaises(SystemExit):
            self.call("restart", third["id"])

    def test_dry_run_separates_private_fields_and_shows_participants(self):
        review = json.loads(self.call("review", "spring", "--participants", "3", "--slots", "2"))
        self.assertEqual(review["participants"], 3)
        self.assertEqual(review["slots"], 2)
        self.assertNotIn("question", review)
        self.assertEqual(review["private"]["question"], "Find the export?")

    def test_zero_overlay_non_interactive_prepare_and_report_digest(self):
        self.invoke.side_effect = [
            {"model_profile": "Mobile terminal user."},
            {"brief": "Try the app.", "rewrites": []},
            [
                dict(
                    id="ses_1",
                    stop_reason="voluntary",
                    interrupted=False,
                    answers=["Found it"],
                    snapshots=[{"out.txt": "ok"}],
                    downloads={},
                    interview="Clear",
                )
            ],
        ]
        self.call(
            "prepare",
            "fresh",
            "--surface",
            "browser",
            "--url",
            "http://127.0.0.1:3000/",
            "--touch",
            "--accessibility",
            "--question",
            "Can a new user navigate tabs?",
            "--situation",
            "Try the app.",
            "--audience",
            "Mobile terminal user.",
        )
        rev = json.loads(self.call("review", "fresh"))
        self.assertEqual(rev["surface"], "browser")
        self.assertIn("accessibility tree enabled", rev["access"])
        ran = json.loads(self.call("run", "fresh"))
        run_dir = Path(".truman/runs") / ran["id"]
        (run_dir / "ses_1").mkdir()
        (run_dir / "ses_1/screen-1.png").write_bytes(b"\x89PNG")
        (run_dir / "events.jsonl").write_text(
            "\n".join(
                map(
                    json.dumps,
                    [
                        dict(op="before", session="ses_1", step=1, action={"kind": "tap"}, intent="Open menu"),
                        dict(op="after", session="ses_1", step=1, text="Browser", image="ses_1/screen-1.png"),
                    ],
                )
            )
        )
        digest = json.loads(self.call("report"))
        self.assertEqual(digest["id"], ran["id"])
        self.assertEqual(digest["sessions"][0]["action_count"], 1)
        self.assertTrue(digest["sessions"][0]["screenshots"][0].endswith("ses_1/screen-1.png"))
        self.assertEqual(digest["sessions"][0]["artifacts"], ["out.txt"])

    def test_non_tty_prepare_fails_loud_when_required_flags_missing(self):
        with self.assertRaises(SystemExit):
            self.call("prepare", "missing_flags")

    def test_timeout_and_calls_flags_override_limits_and_reject_non_positive(self):
        rev = json.loads(self.call("review", "spring", "--timeout", "90", "--calls", "12"))
        self.assertEqual(rev["limits"]["timeout"], 90)
        self.assertEqual(rev["limits"]["calls"], 12)
        self.invoke.return_value = [dict(id="p1", snapshots=[], answers=["ok"], interview="")]
        self.call("run", "spring", "--timeout", "95", "--calls", "15")
        job = self.invoke.call_args.args[0]
        self.assertEqual(job["timeout"], 95)
        self.assertEqual(job["calls"], 15)
        self.assertEqual(job["root_limits"]["timeout"], 95)
        with self.assertRaises(SystemExit):
            self.call("run", "spring", "--timeout", "0")

    def test_report_provenance_tracks_overrides_and_filters_outside_screenshots(self):
        self.invoke.return_value = [
            dict(id="s1", stop_reason="voluntary", interrupted=False, snapshots=[], answers=["ok"], interview="")
        ]
        ran = json.loads(self.call("run", "spring"))
        run_dir = Path(".truman/runs") / ran["id"]
        (run_dir / "s1").mkdir()
        (run_dir / "s1/screen-1.png").write_bytes(b"\x89PNG")
        (run_dir / "events.jsonl").write_text(
            "\n".join(
                map(
                    json.dumps,
                    [
                        dict(op="before", session="s1", step=1, action={"kind": "tap"}, intent="Tap"),
                        dict(op="after", session="s1", step=1, text="ok", image="s1/screen-1.png"),
                        dict(op="after", session="s1", step=2, text="ok", image="../outside.png"),
                    ],
                )
            )
        )
        clean = json.loads(self.call("report", ran["id"]))
        self.assertTrue(clean["provenance"]["allows_unaided_discovery"])
        self.assertFalse(clean["provenance"]["host_override"])
        self.assertEqual(clean["provenance"]["events_recorded"], 3)
        self.assertEqual(len(clean["sessions"][0]["screenshots"]), 1)
        self.assertIn(ran["id"], clean["provenance"]["citation"])

        self.call("override", "spring", "--brief", "Tap Quote.", "--reason", "Test assisted usability")
        assisted = json.loads(self.call("run", "spring"))
        digest = json.loads(self.call("report", assisted["id"]))
        self.assertTrue(digest["provenance"]["host_override"])
        self.assertFalse(digest["provenance"]["allows_unaided_discovery"])

    def test_sigterm_interrupts_run_cleanly_and_records_status(self):
        import signal

        def send_term(_job, _out):
            os.kill(os.getpid(), signal.SIGTERM)

        self.invoke.side_effect = send_term
        with self.assertRaises(SystemExit) as exited:
            self.call("run", "spring")
        self.assertEqual(exited.exception.code, 130)
        (attempt,) = Path(".truman/runs").iterdir()
        saved = json.loads((attempt / "report.json").read_text())
        self.assertEqual(saved["status"], "interrupted")

    def test_prepare_does_not_require_docker_image_check(self):
        with patch("truman.cli.image_checksum", side_effect=AssertionError("should not check docker")):
            self.call("prepare", "spring")

    def test_report_rejects_zero_action_unaided_discovery_and_missing_screenshots(self):
        self.invoke.return_value = [
            dict(id="s0", stop_reason="voluntary", interrupted=False, snapshots=[], answers=["done"], interview="")
        ]
        ran = json.loads(self.call("run", "spring"))
        run_dir = Path(".truman/runs") / ran["id"]
        # Zero actions and a non-existent screenshot path in events.jsonl
        (run_dir / "events.jsonl").write_text(
            json.dumps(dict(op="after", session="s0", step=1, text="ok", image="s0/missing.png")) + "\n"
        )
        digest = json.loads(self.call("report", ran["id"]))
        self.assertFalse(digest["provenance"]["allows_unaided_discovery"])
        self.assertIn("NO_ACTIONS", digest["provenance"]["citation"])
        self.assertEqual(digest["sessions"][0]["screenshots"], [])

    def test_report_orphan_before_without_after_cannot_satisfy_unaided_discovery(self):
        self.invoke.return_value = [
            dict(id="s_orphan", stop_reason="voluntary", interrupted=False, snapshots=[], answers=["done"], interview="")
        ]
        ran = json.loads(self.call("run", "spring"))
        run_dir = Path(".truman/runs") / ran["id"]
        (run_dir / "events.jsonl").write_text(
            json.dumps(dict(op="before", session="s_orphan", step=1, action={"kind": "tap"}, intent="Tap")) + "\n"
        )
        digest = json.loads(self.call("report", ran["id"]))
        self.assertFalse(digest["provenance"]["allows_unaided_discovery"])
        self.assertIn("NO_ACTIONS", digest["provenance"]["citation"])



