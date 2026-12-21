import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from truman.terminal import Terminal


class TerminalTest(unittest.IsolatedAsyncioTestCase):
    def workspace(self, slot):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        os.chown(base.name, 20000 + slot, 20000 + slot)
        return Path(base.name)

    async def wait_visible(self, term, expected):
        async with asyncio.timeout(4):
            while True:
                screen, _ = await term.act({"kind": "wait", "ms": 50})
                if expected in screen:
                    return screen

    async def test_interactive_user(self):
        root = self.workspace(1)
        async with Terminal(1, root, {}) as term:
            await term.act({"kind": "resize", "rows": 16, "cols": 72})
            await term.act(
                {
                    "kind": "type",
                    "text": "stty size; read -p 'amount? ' value; echo $value | tr 0 7 > result\n",
                }
            )
            await self.wait_visible(term, "16 72")
            await term.act({"kind": "type", "text": "10\nsleep 200\n"})
            await term.act({"kind": "interrupt"})
            await term.act({"kind": "type", "text": "cat result\n"})
            await self.wait_visible(term, "17")
            self.assertEqual((root / "result").read_text(), "17\n")
            await term.act({"kind": "type", "text": "seq 1 40\n"})
            await self.wait_visible(term, "\n40")
            history, _ = await term.act({"kind": "scroll", "lines": 30})
            self.assertIn("\n2\n3\n", history)

    async def test_shell_isolation_and_cleanup(self):
        root = self.workspace(2)
        sibling = self.workspace(3)
        (sibling / "key").write_text("secret")
        async with Terminal(2, root, {}) as term, asyncio.timeout(5):
            command = f"""python - <<'EOF'
import pathlib, socket
for path in ["{sibling}/key", "/proc/1/cmdline"]:
    try: pathlib.Path(path).read_bytes()
    except PermissionError: continue
    raise RuntimeError(path)
try: socket.socket(socket.AF_INET)
except PermissionError: pathlib.Path("result").write_text("blocked")
EOF
setsid bash -c 'echo $$ > child; exec sleep 600' </dev/null >/dev/null 2>&1 &
"""
            await term.act({"kind": "type", "text": command})
            while not (root / "child").exists():
                await asyncio.sleep(0.05)
            self.assertEqual((root / "result").read_text(), "blocked")
            pid = int((root / "child").read_text())
            os.kill(pid, 0)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_human_cli_and_diagnostics_cannot_read_implementation_or_launch_shell(self):
        root = self.workspace(4)
        (root / "bin").mkdir()
        tool = root / "bin" / "report"
        tool.write_text('#!/bin/bash\n# PRIVATE\nread -p "Team? " team\necho "$team" > result\n')
        tool.chmod(0o755)
        async with Terminal(4, root, {"participant": "human"}) as term:
            initial = await self.wait_visible(term, "$")
            self.assertIn("report", initial)
            await term.act({"kind": "type", "text": "cat bin/report\nbash -c 'touch bypass'\n"})
            await term.act({"kind": "type", "text": "report\n"})
            screen = await self.wait_visible(term, "Team?")
            self.assertNotIn("PRIVATE", screen)
            self.assertFalse((root / "bypass").exists())
            await term.act({"kind": "type", "text": "Design\ncat result\n"})
            await self.wait_visible(term, "\nDesign\n")

    async def test_disconnect_kills_shell_and_timing_tracks_buckets(self):
        root = self.workspace(5)
        async with Terminal(5, root, {}) as term:
            await term.act({"kind": "wait", "ms": 60, "think_ms": 250})
            self.assertEqual(term.last_event["modeled_user_ms"], 250)
            self.assertEqual(term.last_event["intentional_wait_ms"], 60)
            self.assertTrue(term.last_event["clock_distortion"])
            await term.disconnect()
            self.assertIsNotNone(term.proc.returncode)
