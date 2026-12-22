import unittest
from truman.broker import receipt


class Inference(unittest.TestCase):
    def test_cost_unknown_is_not_free_and_served_model_is_recorded(self):
        delivered = receipt(
            b'data: {"type":"response.completed","response":{"model":"observed","usage":{"total_tokens":812}}}\n'
        )
        self.assertEqual(delivered["served"], "observed")
        self.assertIsNone(delivered["cost"])
        self.assertEqual(delivered["usage"]["total_tokens"], 812)

    def test_only_retry_a_confirmed_failure_before_delivery(self):
        from truman.broker import pre_delivery_error

        self.assertTrue(
            pre_delivery_error(
                "dial upstream: dial tcp 198.51.100.10:443: connect: operation timed out"
            )
        )
        self.assertFalse(pre_delivery_error("stream failed: operation timed out"))

    def test_late_response_does_not_hide_runner_failure(self):
        import tempfile
        import sys
        import subprocess
        from pathlib import Path
        from unittest.mock import patch
        from truman.broker import invoke

        popen = subprocess.Popen

        def process(cmd, **kw):
            return popen(
                [
                    sys.executable,
                    "-c",
                    """import os,sys
input()
os.close(0)
print('{"op":"fetch","id":"request","url":"https://denied.invalid"}')
sys.exit("root failure")""",
                ],
                **kw,
            )

        with (
            tempfile.TemporaryDirectory() as folder,
            patch("truman.broker.provider", return_value=("", "token", "model", "medium")),
            patch("truman.broker.subprocess.Popen", process),
        ):
            with self.assertRaisesRegex(RuntimeError, "root failure"):
                invoke(dict(op="run"), Path(folder))

    def test_aa_cost_frontier_filters_effort_score_modalities_and_versions(self):
        from truman.broker import select_candidates

        models = [
            {
                "slug": "cheap-weak",
                "input_modalities": ["text", "image"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
            {
                "slug": "frontier-low",
                "input_modalities": ["text", "image"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
            {
                "slug": "dominated",
                "input_modalities": ["text", "image"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
            {
                "slug": "frontier-high",
                "input_modalities": ["text", "image"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
            {
                "slug": "text-only",
                "input_modalities": ["text"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
            {
                "slug": "max-only",
                "input_modalities": ["text", "image"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "max"}],
            },
        ]
        benchmarks = [
            {"slug": "cheap-weak", "score": 30, "cost": 0.5, "effort": "medium", "aa_version": "v4"},
            {"slug": "frontier-low", "score": 35, "cost": 1.0, "effort": "medium", "aa_version": "v4"},
            {"slug": "dominated", "score": 34, "cost": 2.0, "effort": "medium", "aa_version": "v4"},
            {"slug": "frontier-high", "score": 48, "cost": 3.0, "effort": "medium", "aa_version": "v4"},
            {"slug": "text-only", "score": 40, "cost": 0.8, "effort": "medium", "aa_version": "v4"},
            {"slug": "max-only", "score": 55, "cost": 0.9, "effort": "max", "aa_version": "v4"},
        ]
        picked = select_candidates(models, benchmarks, modalities={"image"})
        self.assertEqual([m["slug"] for m in picked["frontier"]], ["frontier-low", "frontier-high"])
        mixed = [*benchmarks, {"slug": "frontier-low", "score": 36, "cost": 1.0, "effort": "medium", "aa_version": "v5"}]
        with self.assertRaises(ValueError):
            select_candidates(models, mixed, modalities={"image"})

    def test_custom_endpoint_validates_live_capabilities_when_models_route_exists(self):
        import os
        from unittest.mock import patch
        from truman.broker import provider

        models = [
            {
                "id": "custom-text",
                "input_modalities": ["text"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
            {
                "id": "custom-av",
                "input_modalities": ["text", "image", "audio"],
                "supports_tools": True,
                "supported_reasoning_levels": [{"effort": "medium"}],
            },
        ]
        env = {"TRUMAN_ENDPOINT": "https://api.example/v1", "TRUMAN_KEY": "k", "TRUMAN_MODEL": "custom-text"}
        with patch.dict(os.environ, env, clear=False), patch("truman.broker.fetch_models", return_value=models):
            self.assertEqual(provider()[2], "custom-text")
            with self.assertRaises(ValueError):
                provider(modalities={"image"})
            with self.assertRaises(ValueError):
                provider(modalities=("image", "audio"))
            self.assertEqual(
                provider(modalities=("image", "audio"), model_override="custom-av")[2],
                "custom-av",
            )

    def test_provider_reads_config_file_and_fails_loud_when_unconfigured(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from truman.broker import provider

        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder) / "config.json"
            with patch.dict(os.environ, {"TRUMAN_CONFIG": str(cfg)}, clear=True):
                with self.assertRaises(ValueError):
                    provider()
            cfg.write_text(
                json.dumps(
                    {
                        "endpoint": "https://api.example/v1",
                        "api_key": "k-file",
                        "model": "cfg-model",
                        "effort": "high",
                    }
                )
            )
            models = [{"id": "cfg-model", "supported_reasoning_levels": [{"effort": "high"}]}]
            with (
                patch.dict(os.environ, {"TRUMAN_CONFIG": str(cfg)}, clear=True),
                patch("truman.broker.fetch_models", return_value=models),
            ):
                self.assertEqual(provider(), ("https://api.example/v1", "k-file", "cfg-model", "high"))

    def test_max_cost_stops_later_inference_and_the_report_survives_the_refusal(self):
        import subprocess
        from contextlib import redirect_stdout
        from io import StringIO
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import httpx
        from truman.cli import execute

        popen = subprocess.Popen
        calls = 0

        def fake_post(url, **kw):
            nonlocal calls
            calls += 1
            body = (
                b'data: {"type":"response.completed","response":{"model":"m","usage":{"total_tokens":10,"cost":0.6}}}\n'
            )
            return httpx.Response(200, content=body, request=httpx.Request("POST", url))

        def process(cmd, **kw):
            return popen(
                [
                    sys.executable,
                    "-c",
                    """import json, sys
input()
print(json.dumps({"op": "inference", "id": "r1", "session": "s1", "body": {}}), flush=True)
r1 = json.loads(input())
print(json.dumps({"op": "inference", "id": "r2", "session": "s1", "body": {}}), flush=True)
r2 = json.loads(input())
print(json.dumps({"op": "result", "value": [r1, r2]}), flush=True)
""",
                ],
                **kw,
            )

        with (
            tempfile.TemporaryDirectory() as folder,
            patch("truman.broker.provider", return_value=("http://fake", "tok", "m", "medium")),
            patch("truman.broker.subprocess.Popen", process),
            patch("truman.broker.httpx.post", fake_post),
        ):
            report = {}
            with redirect_stdout(StringIO()):
                execute(dict(op="run", max_cost=0.5), Path(folder), report, None)
            r1, r2 = report["results"]
        self.assertEqual(calls, 1)
        self.assertIn("value", r1)
        self.assertIn("cost budget exhausted", r2["error"])

    def test_ask_runs_on_host_without_docker_and_records_usage(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import httpx
        from truman.broker import invoke

        sse = (
            b'data: {"type":"response.completed","response":{"model":"m1","usage":{"total_tokens":55},'
            b'"output":[{"type":"message","content":[{"type":"output_text","text":"{\\"brief\\":\\"Ready\\"}"}]}]}}\n\n'
        )
        with (
            tempfile.TemporaryDirectory() as folder,
            patch("truman.broker.provider", return_value=("http://fake", "tok", "m1", "medium")),
            patch("truman.broker.subprocess.Popen", side_effect=AssertionError("docker should not launch")),
            patch(
                "truman.sdk.httpx.post",
                return_value=httpx.Response(200, content=sse, request=httpx.Request("POST", "http://fake/responses")),
            ),
        ):
            res = invoke({"op": "ask", "prompt": "Review this"}, Path(folder))
            events = [json.loads(line) for line in (Path(folder) / "events.jsonl").read_text().splitlines()]
        self.assertEqual(res, {"brief": "Ready"})
        self.assertEqual(events[0]["role"], "review")
        self.assertEqual(events[0]["usage"]["total_tokens"], 55)

    def test_ios_broker_subprocess_error_returns_error_reply_instead_of_hanging(self):
        import subprocess
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from truman.broker import invoke

        popen = subprocess.Popen

        class FailingIOSBroker:
            def __init__(self, review, out):
                pass

            def handle(self, event):
                raise subprocess.CalledProcessError(1, ["xcrun", "simctl", "install"], stderr="install failed")

            def begin_close(self):
                pass

            def close_all(self):
                pass

        def process(cmd, **kw):
            return popen(
                [
                    sys.executable,
                    "-c",
                    """import json, sys
input()
print(json.dumps({"op": "ios", "sub": "open", "slot": 0, "id": "ios1"}), flush=True)
reply = json.loads(input())
print(json.dumps({"op": "result", "value": reply}), flush=True)
""",
                ],
                **kw,
            )

        with (
            tempfile.TemporaryDirectory() as folder,
            patch("truman.broker.provider", return_value=("http://fake", "tok", "m", "medium")),
            patch("truman.ios_broker._IOSBroker", FailingIOSBroker),
            patch("truman.broker.subprocess.Popen", process),
        ):
            reply = invoke(dict(op="run", review={"surface": "ios", "ios": {"bundle_id": "com.example"}}), Path(folder))
        self.assertIn("error", reply)
        self.assertIn("CalledProcessError", reply["error"])


