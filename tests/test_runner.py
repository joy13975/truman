import asyncio
import unittest

from truman.runner import Slots, check_action


class Capacity(unittest.IsolatedAsyncioTestCase):
    async def test_children_have_reserved_capacity_even_when_all_parents_arrive_together(self):
        slots = Slots(4)
        live = set()

        async def family():
            async with slots.reserve(2) as pair:
                for seat in pair:
                    self.assertNotIn(seat, live)
                    live.add(seat)
                await asyncio.sleep(0.01)
                live.difference_update(pair)

        await asyncio.wait_for(asyncio.gather(*(family() for _ in range(8))), 1)

    async def test_cancelled_parent_releases_child(self):
        slots = Slots(2)
        ready = asyncio.Event()

        async def parent():
            async with slots.reserve(2):
                ready.set()
                await asyncio.Future()

        task = asyncio.create_task(parent())
        await ready.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        async with asyncio.timeout(1), slots.reserve(2) as seats:
            self.assertEqual(len(set(seats)), 2)

    def test_human_actions_require_prior_state_and_intent(self):
        with self.assertRaises(ValueError):
            check_action({"kind": "tap", "x": 10, "y": 20}, {}, "Submit", True)
        check_action({"kind": "type", "text": "ls\n"}, {}, "Inspect files", False)

    def test_application_cannot_redirect_capture(self):
        import tempfile
        from pathlib import Path

        from truman.runner import snapshot

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "output").symlink_to("/etc/passwd")
            self.assertEqual(snapshot(root, "abc", 0), {})

    def test_no_launch_from_child_or_reentry(self):
        from truman.runner import authorize

        for depth, cmd in [(1, "run"), (0, "self-qa"), (0, "restart"), (1, "challenge")]:
            with self.assertRaises(PermissionError):
                authorize(depth, {"command": cmd, "scenario": "expenses"})
        authorize(0, {"command": "challenge", "scenario": "expenses"})
        authorize(0, {"command": "restart", "run_id": "ses_123"})

    async def test_disconnect_cancels_only_affected_family_not_sibling(self):
        from contextlib import AsyncExitStack
        from pathlib import Path
        import os
        import tempfile
        from truman.runner import Family

        started = asyncio.Event()
        sibling_done = asyncio.Event()

        async def blocked_child(args):
            started.set()
            await asyncio.Future()

        async def family_a(root):
            async with AsyncExitStack() as stack:
                f = Family(None, None, 1, None, owner=asyncio.current_task())
                f.parent = "parent-a"
                f.command = blocked_child
                await f.listen(stack, root, os.getuid())
                await asyncio.Future()

        async def family_b():
            await asyncio.sleep(0.15)
            sibling_done.set()

        with tempfile.TemporaryDirectory() as d:
            task_a = asyncio.create_task(family_a(Path(d)))
            task_b = asyncio.create_task(family_b())
            sock_path = Path(d) / ".truman.sock"
            while not sock_path.exists():
                await asyncio.sleep(0.01)
            _, writer = await asyncio.open_unix_connection(sock_path)
            writer.write(b'{"command":"run","scenario":"expenses"}\n')
            await asyncio.wait_for(started.wait(), 2)
            writer.close()
            with self.assertRaises(asyncio.CancelledError):
                await asyncio.wait_for(task_a, 2)
            await asyncio.wait_for(task_b, 2)
            self.assertTrue(sibling_done.is_set())

    async def test_family_prepare_requires_caller_authored_inputs(self):
        from truman.runner import Family

        captured = {}

        class FakeRuntime:
            async def ask(self, prompt):
                captured["calls"] = captured.get("calls", 0) + 1
                if captured["calls"] == 1:
                    return {"model_profile": "Careful spreadsheet user."}
                captured["censor"] = prompt
                return {"brief": "AUTHORED_S", "rewrites": []}

        case = {
            "variant": "correct",
            "surface": "terminal",
            "participant": "human",
            "files": {"expenses.csv": "row,team,amount\nA,Design,10\n"},
            "question": "PREBAKED_QUESTION",
            "situation": "PREBAKED_SITUATION",
            "audience": "PREBAKED_AUDIENCE",
        }
        fam = Family(FakeRuntime(), None, 1, case)
        fam.parent = "outer-1"
        with self.assertRaises(ValueError):
            await fam.command({"command": "prepare", "scenario": "expenses"})
        await fam.command(
            {
                "command": "prepare",
                "scenario": "expenses",
                "question": "AUTHORED_Q",
                "situation": "AUTHORED_S",
                "audience": "AUTHORED_A",
            }
        )
        self.assertIn("AUTHORED_Q", captured["censor"])
        self.assertIn("AUTHORED_S", captured["censor"])
        self.assertNotIn("PREBAKED_SITUATION", captured["censor"])
        self.assertNotIn("PREBAKED_QUESTION", captured["censor"])

    async def test_session_records_state_deltas_and_disconnects_on_cut(self):
        from truman.runner import Session

        disconnected = []

        class FakeDevice:
            root = None
            last_event = {}

            async def act(self, action):
                return "ok", None

            async def disconnect(self):
                disconnected.append(True)

        session = Session("s1", FakeDevice(), {"participant": "human", "variant": "interrupted"}, None)
        s0 = {"noticed": "prompt", "belief": "ready", "mood": "calm", "goal": "check"}
        await session.use({"kind": "observe"}, s0, "Look at screen")
        self.assertEqual(len(session.state_history), 1)
        self.assertFalse(session.interrupted)
        await session.use({"kind": "type", "text": "go\n"}, {**s0, "mood": "focused"}, "Run command")
        self.assertTrue(disconnected)
        self.assertTrue(session.interrupted)
        self.assertEqual(session.stop_reason, "external_interruption")
        self.assertEqual(session.state_history[-1]["changed"], {"mood": "focused"})

    async def test_sibling_failure_preserves_healthy_participant_result(self):
        from truman.runner import execute

        class FakeRuntime:
            def __init__(self):
                self.slots = 2
                self.devices = {}
                self.calls = 0
                self.failures = {}
                self._n = 0

            async def new(self, agent, role="participant"):
                self._n += 1
                return f"s{self._n}"

            async def prompt(self, sid, text):
                if sid == "s1":
                    raise RuntimeError("inference budget exhausted")
                return "Completed normally"

        job = {
            "op": "run",
            "participants": 2,
            "review": {
                "surface": "terminal",
                "participant": "agent",
                "brief": "Check terminal.",
                "files": {},
            },
        }
        from contextlib import AsyncExitStack

        async with AsyncExitStack() as stack:
            results = await execute(job, FakeRuntime(), stack, timeout=10)
        by_id = {r["id"]: r for r in results}
        self.assertTrue(by_id["s1"]["interrupted"])
        self.assertEqual(by_id["s1"]["stop_reason"], "budget_exhausted")
        self.assertFalse(by_id["s2"]["interrupted"])
        self.assertEqual(by_id["s2"]["stop_reason"], "voluntary")
        self.assertEqual(by_id["s2"]["answers"], ["Completed normally"])

    async def test_parent_cancel_does_not_wait_for_client_to_close_socket(self):
        from contextlib import AsyncExitStack
        from pathlib import Path
        import os
        import tempfile
        from truman.runner import Family

        listening, started, stopped = (asyncio.Event() for _ in range(3))

        async def child(args):
            started.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        async def parent(root):
            async with AsyncExitStack() as stack:
                family = Family(None, None, 1, None)
                family.command = child
                await family.listen(stack, root, os.getuid())
                listening.set()
                await asyncio.Future()

        with tempfile.TemporaryDirectory() as d:
            task = asyncio.create_task(parent(Path(d)))
            await listening.wait()
            _, client = await asyncio.open_unix_connection(Path(d) / ".truman.sock")
            try:
                client.write(b'{"command":"run","scenario":"expenses"}\n')
                await asyncio.wait_for(started.wait(), 3)
                task.cancel()
                self.assertIn(task, (await asyncio.wait([task], timeout=1))[0])
                self.assertTrue(stopped.is_set())
            finally:
                client.close()
                await asyncio.gather(task, return_exceptions=True)

    def test_hydrate_audio_outputs_inlines_wav_compacts_old_and_blocks_traversal(self):
        import base64
        import tempfile
        from pathlib import Path

        from truman.runtime import _hydrate_audio_outputs

        with tempfile.TemporaryDirectory() as d:
            out_dir = Path(d) / "tool-output"
            out_dir.mkdir()
            secret = Path(d) / "secret.wav"
            secret.write_bytes(b"SECRET")
            wavs = []
            for i in range(3):
                p = out_dir / f"a{i}.wav"
                raw = f"RIFF-audio-{i}".encode()
                p.write_bytes(raw)
                wavs.append((p, raw))

            body = {
                "input": [
                    {
                        "type": "function_call_output",
                        "call_id": "c0",
                        "output": f"[Binary resource content (audio/wav, {len(wavs[0][1])} bytes) saved to {wavs[0][0]}]",
                    },
                    {
                        "type": "function_call_output",
                        "call_id": "c1",
                        "output": [
                            {
                                "type": "input_text",
                                "text": f"[Binary resource content (audio/wav, {len(wavs[1][1])} bytes) saved to {wavs[1][0]}]",
                            },
                            {"type": "input_text", "text": "keep me"},
                        ],
                    },
                    {
                        "type": "function_call_output",
                        "call_id": "c2",
                        "output": [
                            {
                                "type": "input_text",
                                "text": f"[Binary resource content (audio/wav, {len(wavs[2][1])} bytes) saved to {wavs[2][0]}]",
                            },
                            {
                                "type": "input_text",
                                "text": f"[Binary resource content (audio/wav, 6 bytes) saved to {secret}]",
                            },
                        ],
                    },
                ]
            }
            _hydrate_audio_outputs(body, out_dir, audio_window=2)
            self.assertNotIn(str(wavs[0][0]), str(body["input"][0]["output"]))
            p1 = body["input"][1]["output"]
            self.assertEqual(p1[0]["type"], "input_audio")
            self.assertEqual(
                base64.b64decode(p1[0]["audio_url"].split(",", 1)[1]),
                wavs[1][1],
            )
            self.assertEqual(p1[1]["text"], "keep me")
            p2 = body["input"][2]["output"]
            self.assertEqual(p2[0]["type"], "input_audio")
            self.assertEqual(
                base64.b64decode(p2[0]["audio_url"].split(",", 1)[1]),
                wavs[2][1],
            )
            self.assertEqual(p2[1]["type"], "input_text")

    def test_recorded_audio_that_cannot_be_delivered_stops_the_run(self):
        import tempfile
        from pathlib import Path

        from truman.runtime import _hydrate_audio_outputs

        with tempfile.TemporaryDirectory() as d:
            lost = f"[Binary resource content (audio/wav, 6 bytes) saved to {Path(d) / 'lost.wav'}]"
            body = {"input": [{"type": "function_call_output", "call_id": "c", "output": lost}]}
            with self.assertRaises(RuntimeError):
                _hydrate_audio_outputs(body, Path(d))

    async def test_lost_recording_ends_the_session_as_a_device_fault(self):
        import io
        import json
        import shutil
        from contextlib import AsyncExitStack, redirect_stdout

        if not shutil.which("opencode"):
            self.skipTest("opencode binary not installed on host")

        from truman.media import MediaError
        from truman.runner import Session
        from truman.runtime import Runtime

        class Silent:
            async def act(self, action):
                raise MediaError("Recorded 0 of 500 ms of sound")

        class Link:
            calls = 0

            async def call(self, op, **data):
                self.calls += 1
                args = json.dumps({"action": {"kind": "watch"}, "intent": "Listen"})
                item = dict(
                    id="fc_1", type="function_call", status="completed", call_id="call_1", name="seat0_use", arguments=args
                )
                done = {"id": "r1", "status": "completed", "model": "m", "usage": {"total_tokens": 5}, "output": [item]}
                events = [
                    {"type": "response.created", "response": {**done, "status": "in_progress", "output": []}},
                    {"type": "response.output_item.added", "output_index": 0, "item": {**item, "arguments": ""}},
                    {"type": "response.function_call_arguments.done", "item_id": "fc_1", "output_index": 0, "arguments": args},
                    {"type": "response.output_item.done", "output_index": 0, "item": item},
                    {"type": "response.completed", "response": done},
                ]
                return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)

        link = Link()
        with redirect_stdout(io.StringIO()):
            async with AsyncExitStack() as stack:
                rt = Runtime(link, slots=1, limit=6)
                await rt.start(stack)
                sid = await rt.new("seat0")
                session = rt.devices[0] = Session(sid, Silent(), {"participant": "agent"}, None)
                with self.assertRaisesRegex(RuntimeError, "0 of 500 ms"):
                    await rt.prompt(sid, "Use seat0_use.")
        self.assertEqual((session.interrupted, session.stop_reason, link.calls), (True, "device_fault", 1))

    async def test_opencode_mcp_audio_reaches_inference_as_input_audio(self):
        import base64
        import json
        import shutil
        from contextlib import AsyncExitStack

        if not shutil.which("opencode"):
            self.skipTest("opencode binary not installed on host")

        from mcp.types import AudioContent, TextContent
        from truman.runtime import Runtime

        wav_bytes = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\x3e\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
        wav_b64 = base64.b64encode(wav_bytes).decode()

        class FakeLink:
            def __init__(self):
                self.bodies = []

            async def call(self, op, **data):
                self.bodies.append(data["body"])
                if len(self.bodies) == 1:
                    args = json.dumps({"action": {"kind": "watch"}, "intent": "Listen"})
                    item = {
                        "id": "fc_1",
                        "type": "function_call",
                        "status": "completed",
                        "call_id": "call_1",
                        "name": "seat0_use",
                        "arguments": args,
                    }
                    events = [
                        {"type": "response.created", "response": {"id": "r1", "status": "in_progress", "model": "m", "output": []}},
                        {"type": "response.output_item.added", "output_index": 0, "item": {**item, "status": "in_progress", "arguments": ""}},
                        {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": 0, "delta": args},
                        {"type": "response.function_call_arguments.done", "item_id": "fc_1", "output_index": 0, "arguments": args},
                        {"type": "response.output_item.done", "output_index": 0, "item": item},
                        {"type": "response.completed", "response": {"id": "r1", "status": "completed", "model": "m", "usage": {"total_tokens": 5}, "output": [item]}},
                    ]
                else:
                    msg = {
                        "id": "m2",
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": "Heard it"}],
                    }
                    events = [
                        {"type": "response.created", "response": {"id": "r2", "status": "in_progress", "model": "m", "output": []}},
                        {"type": "response.output_item.added", "output_index": 0, "item": {**msg, "status": "in_progress", "content": []}},
                        {"type": "response.content_part.added", "item_id": "m2", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": ""}},
                        {"type": "response.output_text.delta", "item_id": "m2", "output_index": 0, "content_index": 0, "delta": "Heard it"},
                        {"type": "response.output_text.done", "item_id": "m2", "output_index": 0, "content_index": 0, "text": "Heard it"},
                        {"type": "response.content_part.done", "item_id": "m2", "output_index": 0, "content_index": 0, "part": {"type": "output_text", "text": "Heard it"}},
                        {"type": "response.output_item.done", "output_index": 0, "item": msg},
                        {"type": "response.completed", "response": {"id": "r2", "status": "completed", "model": "m", "usage": {"total_tokens": 5}, "output": [msg]}},
                    ]
                text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
                return {"text": text, "inference_ms": 1}

        class FakeSeat:
            def __init__(self, sid):
                self.sid = sid

            async def use(self, action, state, intent):
                return [
                    AudioContent(type="audio", data=wav_b64, mimeType="audio/wav"),
                    TextContent(type="text", text="clip ready"),
                ]

        link = FakeLink()
        rt = Runtime(link, slots=1, limit=4)
        async with AsyncExitStack() as stack:
            await rt.start(stack)
            sid = await rt.new("seat0")
            rt.devices[0] = FakeSeat(sid)
            reply = await rt.prompt(sid, "Use seat0_use.")
        self.assertEqual(reply, "Heard it")
        fco = [m for m in link.bodies[1]["input"] if m.get("type") == "function_call_output"]
        audio_parts = [p for p in fco[0]["output"] if isinstance(p, dict) and p.get("type") == "input_audio"]
        self.assertEqual(len(audio_parts), 1)
        self.assertEqual(base64.b64decode(audio_parts[0]["audio_url"].split(",", 1)[1]), wav_bytes)

