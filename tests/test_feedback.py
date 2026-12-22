import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from truman import DeviceObservation, analyze_feedback, build_participant_prompt, prepare_scenario, replay_study, run_study
from truman.cli import checksum, main
from truman.prepare import challenge, for_participant, save_profile
from truman.sdk import Device, Executor, IsolationAttestation

MODEL = "Trusts what can be checked twice."
QUESTION = "Would they enjoy an export button?"
INTENT = "Totals one month of expenses."
SHARE = {"need": "Settle shared costs with a flatmate", "alternative": "A paper list on the fridge"}
TAX = {"need": "Be ready for the tax return", "alternative": "A shoebox of receipts"}


def scripted(*replies):
    prompts, queue = [], list(replies)

    def ask(prompt):
        prompts.append(prompt)
        return queue.pop(0)

    return ask, prompts


def config(**extra):
    return dict(
        surface="terminal", question=QUESTION, situation="Look at the month.", mode="feedback", intent=INTENT, **extra
    )


def censored(*needs, **extra):
    return dict(brief="Look at the month.", rewrites=[], needs=list(needs), **extra)


class Preparation(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Path(folder.name)

    def test_qa_profile_switches_to_feedback_without_changing_the_saved_person(self):
        save_profile("clerk", MODEL, "A careful flatmate", self.store)
        before = (self.store / "clerk.json").read_bytes()
        ask, prompts = scripted(SHARE, TAX, censored(SHARE, TAX))
        review = prepare_scenario(config(profile="clerk", need_count=2), ask, profile_store=self.store)
        self.assertEqual(review["needs"], [SHARE, TAX])
        self.assertEqual((self.store / "clerk.json").read_bytes(), before)
        for author in prompts[:2]:
            self.assertIn("A careful flatmate", author)
            self.assertNotIn(QUESTION, author)
            self.assertNotIn(INTENT, author)
        self.assertIn(SHARE["need"], prompts[1])

    def test_qa_refuses_a_feedback_profile_before_spending_inference(self):
        save_profile("sharer", MODEL, "A careful flatmate", self.store, need=SHARE)
        ask, prompts = scripted()
        with self.assertRaisesRegex(ValueError, "sharer"):
            prepare_scenario(dict(config(profile="sharer"), mode="qa"), ask, profile_store=self.store)
        self.assertEqual(prompts, [])

    def test_one_name_cannot_hold_both_kinds_of_profile(self):
        save_profile("clerk", MODEL, "A careful flatmate", self.store)
        with self.assertRaises(ValueError):
            save_profile("clerk", MODEL, "A careful flatmate", self.store, need=SHARE)

    def test_censor_must_explain_a_need_it_rewrote_and_return_every_need(self):
        planted = {**SHARE, "need": "Wants an export button"}
        edit = dict(original="a", replacement="b", principle="solution", reason="c", effect="d")
        for reply in (censored(SHARE), {**censored(), "rewrites": [edit]}):
            with self.assertRaises(ValueError):
                prepare_scenario(config(profile=MODEL, **planted), scripted(reply)[0])

    def test_only_the_reviewed_need_can_reach_a_participant_prompt(self):
        planted = {**SHARE, "need": "Wants an export button"}
        edit = dict(original="a", replacement="b", principle="solution", reason="c", effect="d")
        review = prepare_scenario(
            config(profile=MODEL, **planted), scripted({**censored(SHARE), "rewrites": [edit]})[0]
        )
        with self.assertRaises(ValueError):
            build_participant_prompt(review, "Use the shell.")
        prompt = build_participant_prompt(for_participant(review, 0), "Use the shell.")
        self.assertIn(SHARE["need"], prompt)
        self.assertNotIn(planted["need"], prompt)

    def test_unusable_feedback_fields_are_refused_before_spending_inference(self):
        for broken in ({"non_goals": ["payments", "social"]}, {"intent": " "}, {"need_count": -1}):
            ask, prompts = scripted()
            with self.subTest(broken), self.assertRaises(ValueError):
                prepare_scenario({**config(), **broken}, ask)
            self.assertEqual(prompts, [])

    def test_challenge_keeps_the_need_and_does_not_repeat_the_standard_questions(self):
        first = prepare_scenario(config(profile=MODEL, **SHARE), scripted(censored(SHARE, questions=["Anything else?"]))[0])
        edit = dict(original="a", replacement="b", principle="goal", reason="c", effect="d")
        ask, prompts = scripted({**censored(SHARE, questions=["Anything else?"]), "rewrites": [edit]})
        second = challenge(first, "They keep receipts.", ask)
        self.assertEqual(second["needs"], [SHARE])
        self.assertEqual(second["questions"], first["questions"])
        self.assertNotIn(first["questions"][0], prompts[0])


class _Shelf(Device):
    brokered_scope = True

    async def act(self, command):
        return DeviceObservation(text="March total 275")


class _Person(Executor):
    isolation = IsolationAttestation(fresh_session=True, scoped_tools=True)

    def __init__(self):
        self.prompts = {}

    async def run_turn(self, *, session_id, system, prompt, device, history, budget):
        self.prompts.setdefault(session_id, []).append(prompt)
        if device is None:
            return "I went back to the fridge list."
        state = dict(noticed="One total", belief="Not split", mood="flat", goal="Split it")
        await device.use({"kind": "observe"}, "See who owes what", state)
        return "It shows one total."


class Study(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = Path(folder.name) / "run"
        self.person = _Person()
        self.review = prepare_scenario(
            config(profile=MODEL, audience="A flatmate", need_count=2), scripted(SHARE, TAX, censored(SHARE, TAX))[0]
        )
        self.report = await run_study(
            self.review,
            executor=self.person,
            device_factory=lambda *_: _Shelf(),
            participants=2,
            out_dir=self.out,
            scenario="month",
        )
        self.sids = [r["id"] for r in self.report["results"]]

    def finding(self, kind="beyond", evidence=None, **extra):
        return {
            "kind": kind,
            "observation": "They saw one total and could not tell who owed what.",
            "unmet_need": "Knowing each share",
            "direction": "Try a split view",
            "disproof": "Flatmates never split a month",
            "evidence": evidence
            or [
                {"session": self.sids[0], "step": 1},
                {"session": self.sids[0], "quote": "went back to the  fridge list"},
            ],
            **extra,
        }

    def reply(self, *findings):
        return {"people": [{"session": s, "still_without": f"gap {s}"} for s in self.sids], "findings": list(findings)}

    async def test_analysis_that_skips_a_person_is_refused(self):
        partial = self.reply(self.finding())
        partial["people"].pop()
        with self.assertRaisesRegex(ValueError, self.sids[1]):
            analyze_feedback([self.out], scripted(partial)[0])

    async def test_each_person_pursues_their_own_need_returns_later_and_never_hears_the_study(self):
        for sid, mine, other in zip(self.sids, (SHARE, TAX), (TAX, SHARE), strict=True):
            first, later, interview = self.person.prompts[sid]
            self.assertIn(mine["need"], first)
            self.assertIn(mine["alternative"], first)
            self.assertNotIn(other["need"], first)
            for private in (QUESTION, INTENT, "feedback"):
                self.assertNotIn(private, first + later)
            self.assertNotEqual(first, later)
            self.assertNotEqual(later, interview)

    async def test_every_finding_carries_the_person_and_scenario_it_came_from(self):
        ask, prompts = scripted(self.reply(self.finding("broken"), self.finding()))
        result = analyze_feedback([self.out], ask)
        self.assertIn(INTENT, prompts[0])
        self.assertEqual([f["kind"] for f in result["findings"]], ["beyond", "broken"])
        for finding in result["findings"]:
            for qualifier in ("month", SHARE["need"], self.finding()["observation"]):
                self.assertIn(qualifier, finding["statement"])
            self.assertNotIn(TAX["need"], finding["statement"])
            self.assertTrue(finding["seen_in"].startswith("1 of 2"))
        self.assertEqual(
            [(u["session"], u["need"], u["still_without"]) for u in result["qualification"]["simulated_users"]],
            [(sid, n["need"], f"gap {sid}") for sid, n in zip(self.sids, (SHARE, TAX), strict=True)],
        )

    async def test_a_cut_off_session_never_reads_as_a_choice(self):
        results = json.loads((self.out / "report.json").read_text())
        results["results"][0].update(interrupted=True, stop_reason="timeout")
        (self.out / "report.json").write_text(json.dumps(results))
        mine, other = ([{"session": sid, "step": 1}] for sid in self.sids)
        result = analyze_feedback(
            [self.out], scripted(self.reply(self.finding(evidence=mine), self.finding(evidence=other)))[0]
        )
        cut, chosen = (f["statement"] for f in result["findings"])
        self.assertIn("timeout", cut)
        self.assertNotIn("timeout", chosen)

    async def test_nobody_is_named_in_a_finding_they_do_not_support(self):
        first, second = self.sids
        for padding in (
            {"session": second, "quote": " "},
            {"session": second, "step": 1, "quote": "I"},
            {"session": second, "step": 1, "quote": "ridge lis"},
            {"session": second, "quote": "went back to the fridge list"},
        ):
            with self.subTest(padding):
                padded = self.finding(evidence=[{"session": first, "step": 1}, padding])
                result = analyze_feedback([self.out], scripted(self.reply(padded))[0])
                self.assertEqual((result["findings"], len(result["rejected"])), ([], 1))

    async def test_malformed_findings_do_not_cost_the_valid_ones(self):
        sid = self.sids[0]
        malformed = [
            "text",
            self.finding(evidence=[sid]),
            self.finding(kind=["beyond"]),
            self.finding(disproof=[" "]),
            self.finding(kind="beyond ", direction=" "),
        ]
        both = self.finding(kind="beyond ", evidence=[{"session": sid, "step": 1, "quote": "It shows one total."}])
        result = analyze_feedback([self.out], scripted(self.reply(*malformed, both))[0])
        self.assertEqual([r["claim"] for r in result["rejected"]], malformed)
        ((cited,),) = [f["evidence"] for f in result["findings"]]
        self.assertEqual((cited["step"], cited["quote"]), (1, "It shows one total."))

    async def test_a_study_that_could_not_be_reported_never_starts(self):
        for missing in ("need_source", "intent", "needs"):
            person = _Person()
            with self.subTest(missing), self.assertRaises(ValueError):
                await run_study(
                    {k: v for k, v in self.review.items() if k != missing},
                    executor=person,
                    device_factory=lambda *_: _Shelf(),
                    out_dir=self.out.with_name("unused"),
                )
            self.assertEqual(person.prompts, {})

    async def test_replay_records_the_need_of_the_person_it_replays(self):
        await replay_study(
            self.out, device_factory=lambda *_: _Shelf(), session_id=self.sids[1], out_dir=self.out.with_name("again")
        )
        start = json.loads((self.out.with_name("again") / "events.jsonl").read_text().splitlines()[0])
        self.assertIn(TAX["need"], start["prompt"])
        self.assertNotIn(SHARE["need"], start["prompt"])

    async def test_unsupported_claims_are_rejected_in_the_open_and_beyond_is_capped(self):
        sid = self.sids[0]
        unsupported = [
            [{"session": sid, "quote": "went back to the fridge list"}],
            [{"session": sid, "step": 1}, {"session": sid, "quote": "I would pay for this"}],
            [{"session": sid, "step": 99}],
            [{"session": "ses_other", "step": 1}],
        ]
        ask, _ = scripted(self.reply(*(self.finding(evidence=e) for e in unsupported), *[self.finding()] * 7))
        result = analyze_feedback([self.out], ask)
        self.assertEqual([r["claim"]["evidence"] for r in result["rejected"]], unsupported)
        self.assertEqual((len(result["findings"]), result["beyond_omitted"]), (5, 2))


class Host(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temp.name)
        for target in (patch("truman.cli.image_checksum", return_value=checksum()), patch("truman.broker.invoke")):
            self.invoke = target.start()
            self.addCleanup(target.stop)
        save_profile("clerk", MODEL, "A careful flatmate", Path(".truman/profiles"))
        self.invoke.side_effect = [SHARE, censored(SHARE)]
        self.call(
            "prepare", "month", "--mode", "feedback", "--profile", "clerk", "--surface", "terminal",
            "--question", QUESTION, "--situation", "Look at the month.", "--intent", INTENT,
        )

    def call(self, *args):
        with redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()):
            main(list(args))
        return json.loads(out.getvalue())

    def test_review_shows_the_drafted_need_before_anything_runs(self):
        review = self.call("review", "month")
        self.assertEqual((review["mode"], review["needs"]), ("feedback", [SHARE]))
        self.assertEqual(review["private"]["intent"], INTENT)

    def test_report_leads_with_who_and_where_even_when_the_run_is_cut_short(self):
        self.invoke.side_effect = KeyboardInterrupt()
        with self.assertRaises(SystemExit):
            self.call("run", "month")
        digest = self.call("report")
        self.assertEqual(next(iter(digest)), "qualification")
        (user,) = digest["qualification"]["simulated_users"]
        self.assertEqual((user["scenario"], user["profile"], user["need"]), ("month", "clerk v1", SHARE["need"]))

    def test_override_notice_stays_above_the_qualification(self):
        self.call("override", "month", "--brief", "Press export.", "--reason", "Assisted check")
        self.invoke.side_effect = None
        self.invoke.return_value = [dict(id="a", snapshots=[], answers=["ok"], interview="")]
        report = self.call("run", "month")
        keys = list(report)
        self.assertLess(keys.index("disclosure"), keys.index("qualification"))

    def test_qa_runs_and_unknown_profiles_are_refused(self):
        self.invoke.side_effect = [dict(brief="Look at the month.", rewrites=[])]
        self.call(
            "prepare", "check", "--profile", "clerk", "--surface", "terminal",
            "--question", QUESTION, "--situation", "Look at the month.",
        )
        self.invoke.side_effect = None
        self.invoke.return_value = [dict(id="a", snapshots=[], answers=["ok"], interview="")]
        run = self.call("run", "check")
        self.assertNotIn("qualification", run)
        self.invoke.reset_mock()
        complete = ("--question", QUESTION, "--situation", "Look at the month.")
        for args in (
            ("feedback", run["id"]),
            ("prepare", "check", "--profile", "clark", "--surface", "terminal", *complete),
            ("prepare", "check", "--profile", "clerk", "--surface", "desktop", "--audio", *complete),
        ):
            with self.assertRaises(SystemExit):
                self.call(*args)
        self.invoke.assert_not_called()
