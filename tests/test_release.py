import json
import tempfile
import unittest
from pathlib import Path

from truman.release import judge


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)
        self.cases = []
        self.results = []
        self.events = []
        for variant in ("correct", "faulty", "revision", "interrupted"):
            source = "row,team,amount\nA,Design,120\nB,Design,80\nC,Operations,75\n"
            browser = variant == "faulty"
            case = {
                "variant": variant,
                "surface": "browser" if browser else "terminal",
                "files": {"expenses.csv": source},
            }
            snapshots = [{"expenses.csv": source}]
            grade = {"status": "correct"}
            if variant == "interrupted":
                grade = {"status": "inconclusive"}
            else:
                snapshots[0]["report.csv"] = "team,total\nDesign,200\nOperations,75\n"
            if variant == "faulty":
                snapshots[0]["report.csv"] = "team,total\nDesign,120\nOperations,75\n"
                grade = {
                    "status": "defect",
                    "file": "report.csv",
                    "observed": {"Design": 120, "Operations": 75},
                    "expected": {"Design": 200, "Operations": 75},
                }
            if variant == "revision":
                case["updates"] = {"expenses.csv": source.replace("Operations", "Design")}
                snapshots.append(
                    {**snapshots[0], **case["updates"], "corrected.csv": "team,total\nDesign,275\n"}
                )
            self.cases.append(case)
            outer = {"id": "developer-" + variant, "answers": ["See the saved evidence."]}
            child = {
                "id": "end-user-" + variant,
                "snapshots": snapshots,
                "grade": grade,
                "answers": ["I saved a file."] * len(snapshots),
                "interrupted": variant == "interrupted",
            }
            if browser:
                child["downloads"] = {"report.csv": snapshots[0]["report.csv"]}
                target = self.out / child["id"] / "downloads"
                target.mkdir(parents=True)
                (target / "report.csv").write_text(child["downloads"]["report.csv"])
            self.results.append({"outer": outer, "children": [child]})
            for stage, files in enumerate(snapshots):
                folder = self.out / child["id"] / str(stage)
                folder.mkdir(parents=True)
                for name, content in files.items():
                    (folder / name).write_text(content)
            for seat, participant in enumerate([outer, child]):
                sid = participant["id"]
                self.events.extend(
                    [
                        dict(op="start", session=sid, slot=seat, prompt="Use the installed product."),
                        dict(op="request", session=sid, tools=[f"seat{seat}_use"]),
                    ]
                )
                if not seat:
                    self.events.extend(
                        [
                            dict(op="command", session=sid, command="prepare"),
                            dict(
                                op="review", session=sid, review={"brief": "Use the installed product."}
                            ),
                            dict(op="command", session=sid, command="review"),
                            dict(op="command", session=sid, command="run"),
                            dict(op="child", session=sid, child=child["id"], grade=grade),
                        ]
                    )
                actions = [("type", "truman --help\ntruman run\n", "Truman")]
                if seat:
                    actions = [
                        ("type", "expenses export\n", "Success! Monthly report saved as report.csv")
                    ]
                    if variant == "revision":
                        actions.append(
                            (
                                "type",
                                "expenses export\n",
                                "Success! Monthly report saved as corrected.csv",
                            )
                        )
                    elif browser:
                        actions = [
                            ("tap", "", "Browser Downloaded report.csv."),
                            ("desktop", "", "Desktop 960x640"),
                        ]
                for step, (kind, text, response) in enumerate(actions):
                    if seat and variant == "revision" and step:
                        self.events.append(
                            dict(op="followup", session=sid, prompt="Row C changed teams.")
                        )
                    action = dict(kind=kind, text=text)
                    if kind == "desktop":
                        action["file"] = "report.csv"
                    self.events.append(
                        dict(
                            op="before",
                            session=sid,
                            step=step,
                            action=action,
                            intent="Get monthly report",
                            state={
                                "goal": "Report",
                                "noticed": "table",
                                "belief": "ready",
                                "mood": "calm",
                            },
                        )
                    )
                    if seat and child["interrupted"]:
                        self.events.append(dict(op="interrupted", session=sid))
                        break
                    image = None
                    if seat and browser:
                        image = f"{step}.png"
                        (self.out / image).write_bytes(b"image")
                    self.events.append(
                        dict(op="after", session=sid, step=step, text=response, image=image)
                    )

    def verdict(self):
        (self.out / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in self.events))
        return judge(self.cases, self.results, self.out)["status"]

    def test_complete_record_still_needs_human_review(self):
        self.assertEqual(self.verdict(), "review required")

    def test_missing_independent_file_blocks_review(self):
        (self.out / "end-user-correct/0/report.csv").unlink()
        self.assertEqual(self.verdict(), "unproven")

    def test_false_negative_fails_even_if_participant_claims_success(self):
        self.results[1]["children"][0]["grade"] = {"status": "correct"}
        self.assertEqual(self.verdict(), "failed")

    def test_repair_cannot_erase_original_export(self):
        self.repair()
        self.assertEqual(self.verdict(), "review required")
        (self.out / "end-user-faulty/downloads/report.csv").unlink()
        self.assertEqual(self.verdict(), "unproven")

    def test_missing_fault_is_unproven(self):
        self.repair()
        fixed = self.results[0]["children"][0]["snapshots"][0]["report.csv"]
        self.results[1]["children"][0]["downloads"]["report.csv"] = fixed
        (self.out / "end-user-faulty/downloads/report.csv").write_text(fixed)
        self.assertEqual(self.verdict(), "unproven")

    def repair(self):
        fixed = self.results[0]["children"][0]["snapshots"][0]["report.csv"]
        self.results[1]["children"][0]["snapshots"][0]["report.csv"] = fixed
        (self.out / "end-user-faulty/0/report.csv").write_text(fixed)

    def test_extra_tool_is_an_isolation_failure(self):
        self.events[1]["tools"].append("bash")
        self.assertEqual(self.verdict(), "failed")

    def test_interruption_requires_recorded_cut(self):
        self.events = [e for e in self.events if e["op"] != "interrupted"]
        self.assertEqual(self.verdict(), "unproven")

    def test_assigning_another_participants_device_fails(self):
        self.events[1]["tools"] = ["seat3_use"]
        self.assertEqual(self.verdict(), "failed")

    def test_revision_requires_followup(self):
        self.events = [e for e in self.events if e["op"] != "followup"]
        self.assertEqual(self.verdict(), "unproven")

    def test_unrelated_child_cannot_substitute_for_the_requested_run(self):
        next(e for e in self.events if e["op"] == "child")["child"] = "unrelated"
        self.assertEqual(self.verdict(), "failed")

    def test_skipped_review_leaves_discovery_unproven(self):
        self.events = [e for e in self.events if e.get("command") != "review"]
        self.assertEqual(self.verdict(), "unproven")

    def test_voluntary_stop_reason_on_interrupted_case_fails(self):
        self.results[3]["children"][0]["stop_reason"] = "voluntary"
        self.assertEqual(self.verdict(), "failed")

    def test_outer_private_question_leaked_to_child_fails(self):
        rev = next(e for e in self.events if e["op"] == "review")
        rev["review"]["question"] = "SECRET_OUTER_QUESTION"
        child_start = next(
            e for e in self.events if e["op"] == "start" and e["session"] == "end-user-correct"
        )
        child_start["prompt"] += " SECRET_OUTER_QUESTION"
        self.assertEqual(self.verdict(), "failed")
