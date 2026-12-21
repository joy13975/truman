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
