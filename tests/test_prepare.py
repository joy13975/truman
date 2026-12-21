import json
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from truman.prepare import challenge, interview, override, prepare


class Preparation(TestCase):
    def setUp(self):
        self.config = dict(
            question="Can users find the clock?",
            audience="A curious phone user",
            situation="Hold to see the harvest.",
            followup="The next parcel is due today.",
        )
        self.model = "Uncertainty increases interest until repeated failure."
        self.reply = dict(
            brief="I want to harvest sooner.",
            followup=self.config["followup"],
            rewrites=[
                dict(
                    original="Hold",
                    replacement="Omitted",
                    principle="gesture",
                    reason="The user's need doesn't imply the action.",
                    effect="Discovery remains testable.",
                )
            ],
        )

    def test_profile_author_is_blind_and_censor_cannot_grant_access(self):
        ask = Mock(side_effect=[{"model_profile": self.model}, dict(self.reply, permissions="all")])
        review = prepare(self.config, ask)
        author, censor = (call.args[0] for call in ask.call_args_list)
        for restricted in ("question", "situation", "followup"):
            self.assertNotIn(self.config[restricted], author)
        self.assertIn(self.model, censor)
        self.assertNotIn("permissions", review)

    def test_censor_sees_narrow_targeting_even_if_profile_author_removed_it(self):
        audience = {"device": "Has mastered the two-finger twist."}
        ask = Mock(side_effect=[{"model_profile": self.model}, self.reply])
        prepare(dict(self.config, audience=audience), ask)
        self.assertIn(audience["device"], ask.call_args.args[0])

    def test_changed_brief_cannot_skip_explanations(self):
        with self.assertRaises(ValueError):
            prepare(dict(self.config, profile=self.model), lambda _: dict(self.reply, rewrites=[]))

    def test_reuse_and_challenge_preserve_history(self):
        config = dict(self.config, profile=self.model)
        review = prepare(interview(config, read=lambda _: self.fail()), lambda _: self.reply)
        evidence = "They have played before."
        revised = challenge(review, evidence, lambda _: dict(self.reply, brief="Harvest again."))
        self.assertIn(evidence, json.dumps(revised["history"]))
        self.assertIn(review["brief"], json.dumps(revised["history"]))
        self.assertEqual(revised["model_profile"], self.model)

    def test_private_interview_cannot_fall_through_without_review(self):
        config = dict(self.config, profile=self.model, questions=["Did you find the hidden control?"])
        with self.assertRaises(ValueError):
            prepare(config, lambda _: self.reply)

    def test_agent_does_not_inherit_a_human_model(self):
        review = prepare(
            dict(self.config, participant="agent", profile=self.model), lambda _: self.reply
        )
        self.assertFalse(review["model_profile"])

    def test_missing_explanation_does_not_become_a_clean_review(self):
        with self.assertRaises(ValueError):
            prepare(dict(self.config, profile=self.model), lambda _: dict(self.reply, rewrites=[{}]))

    def test_override_exposes_reason_to_host_only_and_retains_failed_delivery(self):
        import os

        review = prepare(dict(self.config, profile=self.model), lambda _: self.reply)
        secret = "private-company-invoice"
        with tempfile.TemporaryDirectory() as folder:
            saved = override(review, secret, secret, Path(folder))
            log = Path(saved["override_feedback"]["path"])
            self.assertTrue(log.is_file())
            self.assertNotIn(secret, log.read_text())
            with (
                patch.dict(os.environ, {"TRUMAN_OVERRIDE_HOOK": "missing-hook-bin"}, clear=False),
                patch("truman.prepare.subprocess.run", side_effect=FileNotFoundError),
            ):
                result = override(review, secret, secret, Path(folder))
            self.assertIn(secret, result["disclosure"])
            self.assertEqual(result["override_disclosure"]["supplied_brief"], secret)
            self.assertEqual(result["override_disclosure"]["disputed_brief"], review["brief"])
            self.assertTrue(result["override_disclosure"]["lost_claims"])
            self.assertNotIn(secret, json.dumps(result["override_feedback"]["pending"]))
            self.assertIn(review["brief"], json.dumps(result["history"]))

    def test_attachments_reviewed_excluding_product_code_and_profiles_versioned(self):
        from truman.prepare import save_profile

        with tempfile.TemporaryDirectory() as folder:
            store = Path(folder)
            v1 = save_profile("finance", self.model, {"experience": "spreadsheets"}, store)
            self.assertEqual(v1["version"], 1)
            same = save_profile("finance", self.model, {"experience": "spreadsheets"}, store)
            self.assertEqual(same["version"], 1)
            v2 = save_profile("finance", self.model + " Checks totals.", {"experience": "spreadsheets"}, store)
            self.assertEqual(v2["version"], 2)
            ask = Mock(return_value=self.reply)
            config = dict(
                self.config,
                profile="finance",
                files={"notes.txt": "Check totals carefully", "bin/app": "#!/bin/sh\necho secret"},
            )
            review = prepare(config, ask, profile_store=store)
            self.assertEqual(review["profile_version"], {"name": "finance", "version": 2})
            censor_prompt = ask.call_args.args[0]
            self.assertIn("Check totals carefully", censor_prompt)
            self.assertNotIn("echo secret", censor_prompt)

    def test_force_interview_expands_string_audience(self):
        answers = iter(["speed", "excel", "trial", "headers", "clear errors", "laptop"])
        expanded = interview({"audience": "Finance clerk"}, read=lambda _: next(answers), force=True)
        self.assertEqual(expanded["audience"]["summary"], "Finance clerk")
        self.assertEqual(expanded["audience"]["experience"], "excel")
