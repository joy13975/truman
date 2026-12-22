import asyncio
import base64
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from truman import (
    Device,
    DeviceObservation,
    DeviceSession,
    Executor,
    FrameSample,
    IOSDeviceAdapter,
    IsolationAttestation,
    IsolationError,
    MediaClip,
    MediaError,
    ModalityError,
    ResponsesExecutor,
    build_report_digest,
    make_responses_ask,
    replay_study,
    run_study,
    serve_device_mcp,
)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _solid(color):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (160, 90), color).save(out, format="PNG")
    return out.getvalue()


def _center(png):
    from PIL import Image

    with Image.open(io.BytesIO(png)) as img:
        return img.convert("RGB").getpixel((img.width // 2, img.height // 2))


class _Returns(Device):
    brokered_scope = True

    def __init__(self, **observation):
        self.observation = observation
        self.commands = []

    async def act(self, command):
        self.commands.append(command)
        return DeviceObservation(**self.observation)


class _RecordingDevice(Device):
    instructions = "Mock screen 400x800. Use tap x y, drag x y to_x to_y ms, wait ms."
    viewport = (400, 800)

    def __init__(self, *, brokered_scope=True):
        self.brokered_scope = brokered_scope
        self.opened = False
        self.closed = False
        self.commands = []
        self.updates = []
        self.stage_files = {"report.csv": "team,total\nDesign,100\n"}

    async def open(self):
        self.opened = True

    async def act(self, command):
        self.commands.append(command)
        downloads = {"export.csv": b"team,total\nDesign,100\n"} if command["kind"] == "tap" else {}
        return DeviceObservation(
            text=f"ok:{command['kind']}",
            image=PNG,
            downloads=downloads,
            clock_distortion="live wall clock",
        )

    async def on_followup(self, updates):
        self.updates.append(dict(updates))
        self.stage_files["corrected.csv"] = "team,total\nDesign,175\n"

    async def capture(self, stage):
        return dict(self.stage_files)

    async def close(self):
        self.closed = True


class _ScriptedExecutor(Executor):
    def __init__(self, isolation: IsolationAttestation):
        self.isolation = isolation
        self.prompts = []
        self.device_on_turn = []

    async def run_turn(self, *, session_id, system, prompt, device, history, budget):
        self.prompts.append(prompt)
        self.device_on_turn.append(device is not None)
        if device is None:
            return "Retrospective answer"
        if len(self.prompts) == 1:
            await device.use(
                {"kind": "tap", "x": 150, "y": 300, "think_ms": 200},
                "Tap export button",
                {"noticed": "export button", "belief": "ready", "mood": "calm", "goal": "export"},
            )
            await device.use(
                {"kind": "drag", "x": 80, "y": 500, "to_x": 320, "to_y": 250, "ms": 400},
                "Drag panel",
                {"noticed": "panel", "belief": "draggable", "mood": "curious", "goal": "inspect"},
            )
            return "Exported initial report"
        await device.use(
            {"kind": "wait", "ms": 100},
            "Wait for update",
            {"noticed": "updated input", "belief": "recalculated", "mood": "focused", "goal": "verify"},
        )
        return "Verified corrected report"


class SDKTest(unittest.IsolatedAsyncioTestCase):
    def test_pure_python_import_needs_no_container_deps(self):
        code = (
            "import sys\n"
            "for mod in ('mcp', 'uvicorn', 'playwright', 'pyte'):\n"
            "    sys.modules[mod] = None\n"
            "import truman\n"
            "assert hasattr(truman, 'run_study') and hasattr(truman, 'Device') and hasattr(truman, 'Executor')\n"
        )
        res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)

    async def test_isolation_attestation_fails_loud_and_discloses_when_opted_in(self):
        review = {
            "surface": "custom",
            "participant": "human",
            "model_profile": "Careful user.",
            "brief": "Export the report.",
            "question": "PRIVATE_Q",
        }
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            opened = False

            def factory(_slot, _seed):
                dev = _RecordingDevice(brokered_scope=False)
                orig = dev.open

                async def mark():
                    nonlocal opened
                    opened = True
                    await orig()

                dev.open = mark
                return dev

            unattested = _ScriptedExecutor(IsolationAttestation(fresh_session=True, scoped_tools=False))
            with self.assertRaises(IsolationError):
                await run_study(review, executor=unattested, device_factory=factory, out_dir=runs / "r1")
            self.assertFalse(opened)

            disclosed = await run_study(
                review,
                executor=unattested,
                device_factory=factory,
                out_dir=runs / "r2",
                allow_unisolated=True,
                seeds=[7],
            )
            self.assertTrue(disclosed["isolation_disclosures"])
            self.assertEqual(
                disclosed["isolation_disclosures"][0]["missing"],
                ["scoped_tools", "brokered_scope"],
            )
            digest = build_report_digest(runs, "r2")
            self.assertEqual(digest["isolation_disclosures"], disclosed["isolation_disclosures"])

            attested_exec = _ScriptedExecutor(IsolationAttestation(fresh_session=True, scoped_tools=True))
            clean = await run_study(
                review,
                executor=attested_exec,
                device_factory=lambda _s, _seed: _RecordingDevice(brokered_scope=True),
                out_dir=runs / "r3",
                seeds=[7],
            )
            self.assertNotIn("isolation_disclosures", clean)

    async def test_study_lifecycle_boundaries_motor_perturbation_and_replay(self):
        review = {
            "surface": "custom",
            "participant": "human",
            "model_profile": "Pragmatic analyst.",
            "brief": "Check the monthly totals.",
            "question": "SECRET_RESEARCH_QUESTION",
            "followup": "Row C moved to Design; save corrected.csv.",
            "updates": {"expenses.csv": "row,team,amount\nC,Design,75\n"},
            "questions": ["How clear was the export flow?"],
        }
        created = []

        def make_device(_slot, _seed):
            dev = _RecordingDevice(brokered_scope=True)
            created.append(dev)
            return dev

        executor = _ScriptedExecutor(IsolationAttestation(fresh_session=True, scoped_tools=True))

        def checker(participant):
            return {
                "stages": len(participant["snapshots"]),
                "has_download": "export.csv" in participant["downloads"],
                "has_corrected": "corrected.csv" in participant["snapshots"][-1],
            }

        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            report = await run_study(
                review,
                executor=executor,
                device_factory=make_device,
                out_dir=runs / "orig",
                checker=checker,
                seeds=[42],
            )
            self.assertEqual(report["status"], "completed")
            self.assertEqual(report["checks"], [{"stages": 2, "has_download": True, "has_corrected": True}])
            self.assertNotIn("SECRET_RESEARCH_QUESTION", executor.prompts[0])
            self.assertNotIn(review["followup"], executor.prompts[0])
            self.assertIn("Prior state:", executor.prompts[1])
            self.assertIn("inspect", executor.prompts[1])
            self.assertEqual(executor.device_on_turn, [True, True, False])
            self.assertEqual(report["results"][0]["interview"], "Retrospective answer")
            self.assertTrue(created[0].opened and created[0].closed)
            self.assertEqual(len(created[0].commands), 3)
            self.assertEqual(len(created[0].commands[1]["points"]), 13)
            self.assertEqual(created[0].updates, [review["updates"]])

            replayed_devices = []

            def replay_factory(_slot, _seed):
                dev = _RecordingDevice(brokered_scope=True)
                replayed_devices.append(dev)
                return dev

            replayed = await replay_study(
                runs / "orig",
                device_factory=replay_factory,
                out_dir=runs / "rep",
                checker=checker,
            )
            self.assertEqual(replayed["mode"], "replay")
            self.assertEqual(replayed["results"][0]["stop_reason"], "replay_complete")
            self.assertEqual(replayed_devices[0].commands, created[0].commands)
            self.assertEqual(replayed["checks"], report["checks"])

    async def test_responses_executor_runs_tool_loop_and_enforces_cost_budget(self):
        received = []
        turn = 0

        async def handle(reader, writer):
            nonlocal turn
            req = await reader.readuntil(b"\r\n\r\n")
            headers = dict(
                line.split(": ", 1) for line in req.decode().splitlines()[1:] if ": " in line
            )
            length = int(headers.get("content-length") or headers.get("Content-Length") or 0)
            body = json.loads((await reader.readexactly(length)).decode())
            received.append(body)
            turn += 1
            if turn == 1:
                payload = {
                    "type": "response.completed",
                    "response": {
                        "model": "fake-vlm",
                        "usage": {"total_tokens": 50, "cost": 0.4},
                        "output": [
                            {
                                "type": "function_call",
                                "call_id": "c1",
                                "name": "device_use",
                                "arguments": json.dumps(
                                    {
                                        "action": {"kind": "tap", "x": 100, "y": 200},
                                        "intent": "Tap button",
                                        "state": {
                                            "noticed": "screen",
                                            "belief": "button works",
                                            "mood": "calm",
                                            "goal": "tap",
                                        },
                                    }
                                ),
                            }
                        ],
                    },
                }
            else:
                payload = {
                    "type": "response.completed",
                    "response": {
                        "model": "fake-vlm",
                        "usage": {"total_tokens": 40, "cost": 0.4},
                        "output": [
                            {
                                "type": "message",
                                "role": "assistant",
                                "content": [{"type": "output_text", "text": "Finished tapping."}],
                            }
                        ],
                    },
                }
            sse = f"data: {json.dumps(payload)}\n\n".encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: "
                + str(len(sse)).encode()
                + b"\r\nConnection: close\r\n\r\n"
                + sse
            )
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            review = {
                "surface": "custom",
                "participant": "human",
                "model_profile": "Test user.",
                "brief": "Tap the button.",
            }
            with tempfile.TemporaryDirectory() as tmp:
                runs = Path(tmp)
                ex = ResponsesExecutor(
                    endpoint=f"http://127.0.0.1:{port}",
                    api_key="tok",
                    model="fake-vlm",
                    effort="medium",
                )
                rep = await run_study(
                    review,
                    executor=ex,
                    device_factory=lambda _s, _seed: _RecordingDevice(brokered_scope=True),
                    out_dir=runs / "ok",
                    max_cost=1.0,
                    seeds=[9],
                )
                self.assertEqual(rep["status"], "completed")
                self.assertEqual(rep["results"][0]["answers"], ["Finished tapping."])
                self.assertAlmostEqual(rep["inference"]["known_cost"], 0.8)
                tool_outputs = [
                    m for m in received[1]["input"] if m.get("type") == "function_call_output"
                ]
                self.assertEqual(tool_outputs[0]["output"][1]["type"], "input_image")

                turn = 0
                capped = await run_study(
                    review,
                    executor=ex,
                    device_factory=lambda _s, _seed: _RecordingDevice(brokered_scope=True),
                    out_dir=runs / "cap",
                    max_cost=0.3,
                    seeds=[9],
                )
                self.assertEqual(capped["status"], "unproven")
                self.assertEqual(capped["results"][0]["stop_reason"], "budget_exhausted")
        finally:
            server.close()
            await server.wait_closed()

    def test_make_responses_ask_parses_fenced_json_and_records_review_usage(self):
        import httpx
        from unittest.mock import patch

        sse = (
            b'data: {"type":"response.completed","response":{"model":"m1","usage":{"total_tokens":42},'
            b'"output":[{"type":"message","content":[{"type":"output_text","text":"```json\\n{\\"brief\\": \\"Go\\"}\\n```"}]}]}}\n\n'
        )
        usage_log = []

        def gateway(url, headers, **_kwargs):
            """Refuses a request that names no session, as an observed gateway does."""
            named = headers.get("x-opencode-session-id")
            return httpx.Response(200 if named else 503, content=sse, request=httpx.Request("POST", url))

        with patch("truman.sdk.httpx.post", side_effect=gateway):
            ask = make_responses_ask(
                endpoint="http://fake", api_key="k", model="m1", effort="medium", usage_log=usage_log
            )
            parsed = ask("Review this")
        self.assertEqual(parsed, {"brief": "Go"})
        self.assertEqual(usage_log[0]["role"], "review")
        self.assertEqual(usage_log[0]["usage"]["total_tokens"], 42)

    async def test_serve_device_mcp_exposes_tool_when_mcp_installed(self):
        try:
            import httpx
            import mcp  # noqa: F401
            import uvicorn  # noqa: F401
        except ImportError:
            self.skipTest("mcp/uvicorn only installed in runtime container")

        with tempfile.TemporaryDirectory() as tmp:
            events = []
            dev = _RecordingDevice(brokered_scope=True)
            await dev.open()
            session = DeviceSession(
                "ses_mcp",
                dev,
                seed=5,
                human=False,
                out_dir=Path(tmp),
                emit=events.append,
            )
            async with serve_device_mcp(session) as url:
                async with httpx.AsyncClient() as client:
                    res = await client.post(
                        url,
                        headers={"Accept": "application/json, text/event-stream"},
                        json={
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "tools/call",
                            "params": {
                                "name": "use",
                                "arguments": {"action": {"kind": "tap", "x": 50, "y": 50}, "intent": "Tap"},
                            },
                        },
                    )
                    self.assertEqual(res.status_code, 200)
                    body = res.json()
                    content = body["result"]["content"]
                    self.assertEqual([c["type"] for c in content], ["image", "text"])
                    self.assertTrue((Path(tmp) / "ses_mcp/screen-1.png").is_file())
            await dev.close()

    def session(self, device, *supported):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        events = []
        session = DeviceSession(
            "ses",
            device,
            seed=1,
            human=False,
            out_dir=Path(folder.name),
            emit=events.append,
            supported_modalities=frozenset({"text", *supported}),
        )
        return session, events, Path(folder.name)

    async def test_screen_returned_beside_motion_is_delivered_and_archived(self):
        red, blue = _solid((200, 0, 0)), _solid((0, 0, 200))
        burst = [FrameSample(timestamp_ms=i * 100, image=blue) for i in range(4)]
        extra = MediaClip(kind="image", mime="image/png", data=_solid((0, 200, 0)), label="map")
        session, events, out = self.session(_Returns(image=red, video_frames=burst, media=[extra]), "image")
        obs = await session.use({"kind": "tap"}, "Tap")
        self.assertEqual(obs.image, red)
        self.assertEqual((out / events[-1]["image"]).read_bytes(), red)
        for clip in (red, extra.data):
            self.assertIn(clip, [c.data for c in obs.media])
            self.assertIn(clip, [p.read_bytes() for p in out.rglob("*.png")])

    async def test_undeliverable_recording_stops_the_session_instead_of_blaming_the_action(self):
        unreadable = MediaClip(kind="video", mime="video/mp4", data=b"not a video")
        session, events, _ = self.session(_Returns(media=[unreadable]), "image")
        with self.assertRaises(MediaError):
            await session.use({"kind": "tap"}, "Tap")
        self.assertTrue(session.interrupted)
        self.assertEqual(events[-1]["op"], "interrupted")

    async def test_no_scrub_request_ends_a_session_whose_raw_video_is_readable(self):
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            make = "ffmpeg -v error -f lavfi -i testsrc=d=2:s=160x90:r=30000/1001 -f lavfi -i sine=d=2 -pix_fmt yuv420p"
            subprocess.run([*make.split(), mp4], check=True)
            clip = MediaClip(kind="video", mime="video/mp4", data=mp4.read_bytes())
        session, _, _ = self.session(_Returns(media=[clip]), "image", "audio", "video")
        await session.use({"kind": "watch"}, "Watch")
        ends = set()
        for times in (
            {"at_ms": 2000},
            {"at_ms": 10**20},
            {"start_ms": 1999, "end_ms": 4000},
            {"start_ms": 10**20, "end_ms": 10**21},
        ):
            obs = await session.use({"kind": "scrub", **times}, "Look at the end")
            ends.add(obs.media[-1].data)
            self.assertTrue(1900 < obs.media[-1].timestamps_ms[0] <= 2000, times)
        self.assertEqual(len(ends), 1)
        with self.assertRaises(ValueError):
            await session.use(
                {"kind": "scrub", "start_ms": 3000, "end_ms": 4000, "include_audio": True}, "Listen past the end"
            )
        self.assertFalse(session.interrupted)

    async def test_unusable_sampling_choice_is_refused_before_the_device_acts(self):
        burst = [FrameSample(timestamp_ms=i * 100, image=PNG) for i in range(4)]
        device = _Returns(video_frames=burst)
        session, events, _ = self.session(device, "image")
        with self.assertRaises(ValueError):
            await session.use({"kind": "tap", "strategy": "smart"}, "Tap")
        self.assertEqual((device.commands, events), ([], []))

    async def test_video_reaches_a_participant_over_mcp(self):
        try:
            import httpx
            import mcp  # noqa: F401
        except ImportError:
            self.skipTest("mcp only installed in runtime container")
        if not shutil.which("ffmpeg"):
            self.skipTest("ffmpeg not installed")
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=160x90:rate=10", mp4], check=True
            )
            clip = MediaClip(kind="video", mime="video/mp4", data=mp4.read_bytes())
        session, _, _ = self.session(_Returns(text="clip", media=[clip]), "image", "video")
        async with serve_device_mcp(session) as url, httpx.AsyncClient() as client:
            res = await client.post(
                url,
                headers={"Accept": "application/json, text/event-stream"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "use", "arguments": {"action": {"kind": "watch"}, "intent": "Watch"}},
                },
            )
        self.assertIn("image", [c["type"] for c in res.json()["result"]["content"]])

    async def test_modality_handshake_fails_loud_and_av_storyboard_scrub_and_window_work(self):
        import wave

        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(8000)
            wav.writeframes(b"\x00\x00" * 400)
        wav_bytes = buf.getvalue()

        opened = False

        class _AVDevice(Device):
            modalities = frozenset({"image", "audio", "video"})
            brokered_scope = True
            default_sampling_strategy = "change"

            async def open(self):
                nonlocal opened
                opened = True

            async def act(self, command):
                if command["kind"] == "watch":
                    from PIL import Image, ImageDraw

                    def mk(flash: bool) -> bytes:
                        im = Image.new("RGB", (160, 90), (235, 240, 245))
                        if flash:
                            ImageDraw.Draw(im).rectangle([20, 20, 140, 70], fill=(220, 38, 38))
                        out = io.BytesIO()
                        im.save(out, format="PNG")
                        return out.getvalue()

                    frames = [
                        FrameSample(timestamp_ms=i * 100, image=mk(i == 7))
                        for i in range(15)
                    ]
                    return DeviceObservation(
                        text="Watched player",
                        video_frames=frames,
                        media=[MediaClip(kind="audio", mime="audio/wav", data=wav_bytes, duration_ms=1400)],
                        sample_max_frames=4,
                    )
                return DeviceObservation(text="ok", image=PNG)

        review = {
            "surface": "custom",
            "participant": "human",
            "model_profile": "Listener.",
            "brief": "Watch and listen.",
        }
        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            image_only = _ScriptedExecutor(IsolationAttestation(fresh_session=True, scoped_tools=True))
            with self.assertRaises(ModalityError):
                await run_study(
                    review,
                    executor=image_only,
                    device_factory=lambda _s, _seed: _AVDevice(),
                    out_dir=runs / "blocked",
                    seeds=[1],
                )
            self.assertFalse(opened)

            received = []
            turn = 0

            async def handle(reader, writer):
                nonlocal turn
                header = b""
                while b"\r\n\r\n" not in header:
                    header += await reader.read(4096)
                head, rest = header.split(b"\r\n\r\n", 1)
                clen = 0
                for line in head.decode().splitlines():
                    if line.lower().startswith("content-length:"):
                        clen = int(line.split(":", 1)[1].strip())
                while len(rest) < clen:
                    rest += await reader.read(4096)
                received.append(json.loads(rest[:clen].decode()))
                turn += 1
                state = {"noticed": "clip", "belief": "ok", "mood": "calm", "goal": "check"}
                if turn == 1:
                    out = [
                        {
                            "type": "function_call",
                            "call_id": "c1",
                            "name": "device_use",
                            "arguments": json.dumps({"action": {"kind": "watch"}, "intent": "Watch", "state": state}),
                        }
                    ]
                elif turn == 2:
                    out = [
                        {
                            "type": "function_call",
                            "call_id": "c2",
                            "name": "device_use",
                            "arguments": json.dumps(
                                {
                                    "action": {"kind": "scrub", "clip_id": "clip-1", "at_ms": 700},
                                    "intent": "Scrub flash",
                                    "state": state,
                                }
                            ),
                        }
                    ]
                elif turn == 3:
                    out = [
                        {
                            "type": "function_call",
                            "call_id": "c3",
                            "name": "device_use",
                            "arguments": json.dumps({"action": {"kind": "observe"}, "intent": "Observe", "state": state}),
                        }
                    ]
                else:
                    out = [{"type": "message", "content": [{"type": "output_text", "text": "Saw flash and heard audio."}]}]
                sse = f'data: {json.dumps({"type": "response.completed", "response": {"model": "av", "usage": {"total_tokens": 50}, "output": out}})}\n\n'.encode()
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                    + f"Content-Length: {len(sse)}\r\nConnection: close\r\n\r\n".encode()
                    + sse
                )
                await writer.drain()
                writer.close()
                await writer.wait_closed()

            server = await asyncio.start_server(handle, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            try:
                ex = ResponsesExecutor(
                    endpoint=f"http://127.0.0.1:{port}",
                    api_key="tok",
                    model="av-model",
                    supported_modalities=frozenset({"text", "image", "audio"}),
                    media_window=1,
                )
                rep = await run_study(
                    review,
                    executor=ex,
                    device_factory=lambda _s, _seed: _AVDevice(),
                    out_dir=runs / "av_ok",
                    seeds=[2],
                )
                self.assertEqual(rep["status"], "completed")
                t2_outputs = [m for m in received[1]["input"] if m.get("type") == "function_call_output"]
                t2_types = [p["type"] for p in t2_outputs[0]["output"]]
                self.assertIn("input_audio", t2_types)
                self.assertEqual(t2_types.count("input_image"), 2)
                audio_part = next(p for p in t2_outputs[0]["output"] if p["type"] == "input_audio")
                self.assertTrue(audio_part["audio_url"].startswith("data:audio/wav;base64,"))
                scrubbed = next(m for m in received[2]["input"] if m.get("call_id") == "c2" and "output" in m)
                (frame,) = [p["image_url"] for p in scrubbed["output"] if p["type"] == "input_image"]
                self.assertEqual(_center(base64.b64decode(frame.split(",", 1)[1])), (220, 38, 38))
                t4_outputs = [m for m in received[3]["input"] if m.get("type") == "function_call_output"]
                self.assertFalse(any(p["type"] in ("input_image", "input_audio") for p in t4_outputs[0]["output"]))
                self.assertTrue(any(p["type"] == "input_image" for p in t4_outputs[2]["output"]))
                digest = build_report_digest(runs, "av_ok")
                media_kinds = [m["kind"] for m in digest["sessions"][0]["media"]]
                self.assertIn("audio", media_kinds)
                self.assertIn("image", media_kinds)
                sound = next(m for m in digest["sessions"][0]["media"] if m["kind"] == "audio")
                self.assertEqual(sound["duration_ms"], 50)

                events = []
                dev2 = _AVDevice()
                await dev2.open()
                sess = DeviceSession(
                    "ses_av_mcp",
                    dev2,
                    seed=3,
                    human=False,
                    out_dir=runs / "mcp",
                    emit=events.append,
                    supported_modalities=frozenset({"text", "image", "audio"}),
                )
                async with serve_device_mcp(sess) as url:
                    import httpx

                    async with httpx.AsyncClient() as client:
                        res = await client.post(
                            url,
                            headers={"Accept": "application/json, text/event-stream"},
                            json={
                                "jsonrpc": "2.0",
                                "id": 1,
                                "method": "tools/call",
                                "params": {"name": "use", "arguments": {"action": {"kind": "watch"}, "intent": "Watch"}},
                            },
                        )
                        self.assertEqual(res.status_code, 200)
                        types = [c["type"] for c in res.json()["result"]["content"]]
                        self.assertIn("audio", types)
                        self.assertEqual(types.count("image"), 2)
                await dev2.close()
            finally:
                server.close()
                await server.wait_closed()

    async def test_ios_device_adapter_perturbs_path_and_closes_broker_in_run_study(self):
        from unittest.mock import patch

        broker_events = []
        closed = []

        class FakeBroker:
            def __init__(self, review, out):
                self.review = review
                self.out = out

            def handle(self, event):
                broker_events.append(event)
                sub = event["sub"]
                if sub == "open":
                    return {"width": 402, "height": 874, "scale": 3, "target": "simulator", "udid": "U-SIM"}
                if sub == "act":
                    return {
                        "image": base64.b64encode(PNG).decode(),
                        "width": 402,
                        "height": 874,
                        "a11y": None,
                        "crashed": False,
                    }
                if sub == "snapshot":
                    return {"Documents__state.txt": "saved"}
                return {"closed": True}

            def close_all(self):
                closed.append(True)

        class PathExecutor(Executor):
            isolation = IsolationAttestation(fresh_session=True, scoped_tools=True)

            async def run_turn(self, *, session_id, system, prompt, device, history, budget):
                await device.use(
                    {"kind": "path", "points": [[200, 170], [200, 210], [200, 260]], "ms": 420},
                    "Pull down through handle",
                    {"noticed": "handle", "belief": "pullable", "mood": "calm", "goal": "quote"},
                )
                return "Done"

        review = {
            "surface": "ios",
            "participant": "human",
            "model_profile": "Phone user.",
            "brief": "Quote the selected text.",
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("truman.ios_broker._IOSBroker", FakeBroker),
        ):
            report = await run_study(
                review,
                executor=PathExecutor(),
                device_factory=lambda slot, _seed: IOSDeviceAdapter({"bundle_id": "com.example.app"}, slot=slot),
                out_dir=Path(tmp) / "ios-run",
                seeds=[99],
            )
            self.assertEqual(report["status"], "completed")
            self.assertTrue(closed)
            act_ev = next(e for e in broker_events if e["sub"] == "act")
            self.assertEqual(act_ev["command"]["op"], "draw")
            self.assertEqual(len(act_ev["command"]["points"]), 3)
            self.assertNotEqual(act_ev["command"]["points"], [[200, 170], [200, 210], [200, 260]])
            digest = build_report_digest(Path(tmp), "ios-run")
            self.assertEqual(digest["provenance"]["participants"], 1)
            self.assertEqual(digest["sessions"][0]["artifacts"], ["Documents__state.txt"])

    async def test_first_action_uses_opened_viewport_not_stale_placeholder(self):
        from unittest.mock import patch

        broker_events = []

        class LargeDisplayBroker:
            def __init__(self, review, out):
                pass

            def handle(self, event):
                broker_events.append(event)
                sub = event["sub"]
                if sub == "open":
                    return {"width": 1024, "height": 1366, "scale": 2, "target": "simulator", "udid": "U-IPAD"}
                if sub == "act":
                    return {
                        "image": base64.b64encode(PNG).decode(),
                        "width": 1024,
                        "height": 1366,
                        "a11y": None,
                        "crashed": False,
                    }
                if sub == "snapshot":
                    return {}
                return {"closed": True}

            def close_all(self):
                pass

        class TapFarCornerExecutor(Executor):
            isolation = IsolationAttestation(fresh_session=True, scoped_tools=True)

            async def run_turn(self, *, session_id, system, prompt, device, history, budget):
                await device.use(
                    {"kind": "tap", "x": 900, "y": 1200},
                    "Tap lower-right button on iPad",
                    {"noticed": "button", "belief": "tappable", "mood": "calm", "goal": "tap"},
                )
                return "Tapped"

        review = {
            "surface": "ios",
            "participant": "human",
            "model_profile": "iPad user.",
            "brief": "Tap the button.",
        }
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("truman.ios_broker._IOSBroker", LargeDisplayBroker),
        ):
            await run_study(
                review,
                executor=TapFarCornerExecutor(),
                device_factory=lambda slot, _seed: IOSDeviceAdapter({"bundle_id": "com.example.app"}, slot=slot),
                out_dir=Path(tmp) / "ipad-run",
                seeds=[42],
            )
            act_ev = next(e for e in broker_events if e["sub"] == "act")
            self.assertGreater(act_ev["command"]["x"], 800)
            self.assertGreater(act_ev["command"]["y"], 1100)

    def test_scroll_and_gesture_perturbation_identical_between_sdk_and_ios_device(self):
        from truman.ios_device import action_to_broker_command, build_ios_command
        from truman.motor import MotorModel

        seq = [
            {"kind": "scroll", "x": 200, "y": 400, "dy": 250},
            {"kind": "tap", "x": 150, "y": 300},
            {"kind": "gesture", "name": "pinch", "x": 200, "y": 400, "scale": 2.0, "duration": 0.6},
            {"kind": "drag", "x": 50, "y": 500, "to_x": 300, "to_y": 200, "ms": 400},
        ]

        cli_motor = MotorModel(42, 402, 874)
        cli_results = [build_ios_command(a, cli_motor, False) for a in seq]

        with tempfile.TemporaryDirectory() as tmp:
            dev = _RecordingDevice(brokered_scope=True)
            dev.viewport = (402, 874)
            session = DeviceSession("s1", dev, seed=42, human=False, out_dir=Path(tmp), emit=lambda _e: None)
            sdk_results = []
            for a in seq:
                perturbed, gesture_ms, wait_ms = session._perturb(a)
                broker_cmd, _, _ = action_to_broker_command(perturbed, accessibility=False, width=402, height=874)
                sdk_results.append((broker_cmd, gesture_ms, wait_ms))

        self.assertEqual(cli_results, sdk_results)

    async def test_rejected_malformed_actions_never_emit_before_or_satisfy_unaided_discovery(self):
        class MalformedOnlyExecutor(Executor):
            isolation = IsolationAttestation(fresh_session=True, scoped_tools=True)

            async def run_turn(self, *, session_id, system, prompt, device, history, budget):
                with self.assertRaises_cm(ValueError):
                    await device.use(
                        {"kind": "tap", "x": None, "y": 200},
                        "Tap invalid point",
                        {"noticed": "btn", "belief": "ready", "mood": "calm", "goal": "tap"},
                    )
                return "Done"

            def __init__(self, assert_raises_cm):
                self.assertRaises_cm = assert_raises_cm

        review = {
            "surface": "custom",
            "participant": "human",
            "model_profile": "Test user.",
            "brief": "Tap the button.",
        }
        created = []

        def factory(_slot, _seed):
            dev = _RecordingDevice(brokered_scope=True)
            created.append(dev)
            return dev

        with tempfile.TemporaryDirectory() as tmp:
            runs = Path(tmp)
            await run_study(
                review,
                executor=MalformedOnlyExecutor(self.assertRaises),
                device_factory=factory,
                out_dir=runs / "malformed",
                seeds=[11],
            )
            self.assertEqual(created[0].commands, [])
            events = [
                json.loads(line)
                for line in (runs / "malformed" / "events.jsonl").read_text().splitlines()
                if line.strip()
            ]
            self.assertEqual([e for e in events if e.get("op") == "before"], [])
            self.assertEqual([e for e in events if e.get("op") == "after"], [])
            digest = build_report_digest(runs, "malformed")
            self.assertEqual(digest["sessions"][0]["action_count"], 0)
            self.assertFalse(digest["provenance"]["allows_unaided_discovery"])
            self.assertIn("NO_ACTIONS", digest["provenance"]["citation"])
            self.assertIsNone(digest["sessions"][0]["final_state"])
