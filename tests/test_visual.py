import asyncio
import os
import shutil
import signal
import struct
import tempfile
import unittest
import wave
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.async_api import Error

from truman.visual import VisualPool


def color(png):
    return Image.open(BytesIO(png)).convert("RGB").getpixel((20, 20))


class ScreenTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pool = await self.enterAsyncContext(VisualPool())

    def fixture(self, name, body):
        root = self.root / name
        site = root / "site"
        site.mkdir(parents=True)
        (site / "index.html").write_text(
            '<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">' + body
        )
        return root

    async def test_contact_time_is_independent_of_thinking(self):
        root = self.fixture(
            "clock",
            """<style>body{background:red}</style>
        <script>
        let alarm
        onpointerdown=e=>{if(e.pointerType==='touch')alarm=setTimeout(()=>document.body.style.background='lime',500)}
        onpointerup=()=>clearTimeout(alarm)
        </script>""",
        )
        async with self.pool.open(0, root, dict(surface="browser", touch=True)) as device:
            _, short = await device.act(dict(kind="tap", x=120, y=100, think_ms=1200))
            self.assertEqual(color(short), (255, 0, 0))
            _, held = await device.act(dict(kind="hold", x=120, y=100, ms=800))
            self.assertEqual(color(held), (0, 255, 0))

    async def test_across_contexts(self):
        barrier = asyncio.Barrier(2)

        async def run(slot, identity):
            root = self.fixture(
                identity,
                f"""<body><script>
            if (!localStorage.user) localStorage.user="{identity}"
            document.cookie='user='+localStorage.user
            const popup=window.open('/child.html')
            const link=document.createElement('a')
            link.style='display:block;position:absolute;inset:0'
            link.download='bill.csv'
            link.onclick=()=>link.href=URL.createObjectURL(new Blob([document.cookie]))
            document.body.appendChild(link)
            </script>""",
            )
            (root / "site" / "child.html").write_text("<body>notes")
            async with self.pool.open(slot, root, dict(surface="browser")) as device:
                await asyncio.wait_for(barrier.wait(), 10)
                await device.act(dict(kind="tab", index=0))
                await device.act(dict(kind="tap", x=120, y=100))
                self.assertEqual((root / "bill.csv").read_text(), "user=" + identity)
                _, screen = await device.act(dict(kind="desktop", file="bill.csv"))
                self.assertIsNotNone(Image.open(BytesIO(screen)).getbbox())
                await device.act(dict(kind="key", key="ctrl+end"))
                await device.act(dict(kind="type", text=identity))
                await device.act(dict(kind="key", key="ctrl+s"))
                self.assertEqual((root / "bill.csv").read_text(), "user=" + identity * 2)

        await asyncio.gather(run(0, "blue"), run(1, "amber"))

    async def test_seeded_miss_no_hit_correction(self):
        root = self.fixture(
            "aim",
            """<style>body{background:lime}</style>
              <script>onpointerdown = e => {
                if(Math.floor(e.clientX)===150 && Math.floor(e.clientY)===100)
                  document.body.style.background='red'
              }</script>""",
        )

        async def try_tap(seed):
            async with self.pool.open(0, root, dict(surface="browser", seed=seed, touch=True)) as device:
                _, shot = await device.act(dict(kind="tap", x=150, y=100))
                return color(shot), device.last_event["points"]

        for seed in range(10):
            pixel, points = await try_tap(seed)
            if pixel == (0, 255, 0):
                self.assertEqual((pixel, points), await try_tap(seed))
                break
        else:
            self.fail("every contact hit the single pixel")

    async def test_live_broker_blocks_unapproved_origins_even_for_popups(self):
        requested = []

        async def fetch(method, url, headers, body):
            requested.append(url)
            return (
                200,
                {"content-type": "text/html"},
                b"""
            <script>window.open('http://sibling.invalid/')</script><img src='http://control.invalid/' />""",
            )

        async with self.pool.open(
            0, self.root, dict(surface="browser", url="https://subject.invalid/", _fetch=fetch)
        ) as d:
            info, _ = await d.act(dict(kind="observe"))
            self.assertIn("https://subject.invalid/", requested)
            self.assertTrue(all(u.startswith("https://subject.invalid/") for u in requested))
            self.assertEqual(set(d.last_event["denied"]), {"control.invalid", "sibling.invalid"})
            self.assertNotIn("sibling", info)

    async def test_slot_reuse_does_not_carry_storage_or_close_a_sibling(self):
        root = self.fixture(
            "storage",
            """<style>body{background:red}</style>
         <body><script>if(localStorage.used)document.body.style.background='lime';localStorage.used='yes'</script>""",
        )
        async with self.pool.open(1, root, dict(surface="browser")) as sibling:
            for _ in range(2):
                async with self.pool.open(0, root, dict(surface="browser")) as d:
                    _, png = await d.act(dict(kind="observe"))
                    self.assertEqual(color(png), (255, 0, 0))
            _, png = await sibling.act(dict(kind="observe"))
            self.assertEqual(color(png), (255, 0, 0))

    async def test_drag_after_holding_and_wheel_variation(self):
        root = self.fixture(
            "drag",
            """<style>body{background:red}</style>
          <script>
          let ready = false, moved=false
          onpointerdown=()=>setTimeout(()=>ready=true,500)
          onpointermove=e=>{if(ready&&e.clientX>200)moved=true}
          onpointerup=()=>{if(moved)document.body.style.background='lime'}
          </script>""",
        )
        async with self.pool.open(0, root, dict(surface="browser")) as d:
            _, png = await d.act(dict(kind="drag", x=40, y=60, to_x=290, to_y=60, hold_ms=800, ms=500))
            self.assertEqual(color(png), (0, 255, 0))
            events = set()
            for _ in range(5):
                await d.act(dict(kind="scroll", x=150, y=120, dy=400))
                events.add(d.last_event["dy"])
            self.assertGreater(len(events), 1)

    async def test_browser_clipboards_are_private(self):
        barrier = asyncio.Barrier(2)

        async def run(slot, identity):
            root = self.fixture(
                identity,
                f"""<style>body{{background:red}}</style>
            <body><input autofocus value="{identity}" oninput="document.body.style.background=this.value==='{identity * 2}'?'lime':'red'">""",
            )
            async with self.pool.open(slot, root, dict(surface="browser")) as d:
                await d.act(dict(kind="observe"))
                await d.act(dict(kind="key", key="Control+a"))
                await d.act(dict(kind="key", key="Control+c"))
                await asyncio.wait_for(barrier.wait(), 5)
                await d.act(dict(kind="key", key="End"))
                _, screen = await d.act(dict(kind="key", key="Control+v"))
                self.assertEqual(
                    Image.open(BytesIO(screen)).convert("RGB").getpixel((400, 400)), (0, 255, 0)
                )

        await asyncio.gather(run(0, "cherry"), run(1, "mint"))

    async def test_desktop_clipboards_are_private(self):
        barrier = asyncio.Barrier(2)

        async def run(slot, identity):
            root = self.root / identity
            root.mkdir()
            async with self.pool.open(slot, root, dict(surface="desktop", file="notes.txt")) as d:
                await d.act(dict(kind="type", text=identity))
                for key in ("shift+home", "ctrl+c"):
                    await d.act(dict(kind="key", key=key))
                await asyncio.wait_for(barrier.wait(), 5)
                for key in ("end", "ctrl+v", "ctrl+s"):
                    await d.act(dict(kind="key", key=key))
                self.assertEqual((root / "notes.txt").read_text(), identity * 2)

        await asyncio.gather(run(0, "kiwi"), run(1, "apple"))

    async def test_preflight_is_outside_subject_history_and_recovers_after_crash(self):
        await self.pool.preflight()
        self.assertFalse(self.pool.browser.contexts)
        root = self.fixture("probe", "<style>body{background:lime}</style>")
        for _ in range(2):
            async with self.pool.open(0, root, dict(surface="browser", touch=True)) as d:
                _, png = await d.act(dict(kind="observe"))
                self.assertEqual(color(png), (0, 255, 0))
                await self.pool.browser.close()

                with self.assertRaises(Error):
                    await d.act(dict(kind="observe"))

    async def test_switch_preserves_edits_then_uploads(self):
        root = self.fixture(
            "review",
            """<style>body{background:red}input{width:300px;height:180px}</style>
        <input type=file onchange="this.files[0].text().then(t=>{if(t==='revised')document.body.style.background='lime'})">""",
        )
        async with self.pool.open(0, root, dict(surface="browser")) as d:
            await d.act(dict(kind="desktop", file="draft.txt"))
            await d.act(dict(kind="type", text="revised"))
            await d.act(dict(kind="desktop", file="other.txt"))
            await d.act(dict(kind="type", text="unrelated"))
            await d.act(dict(kind="browser"))
            await d.act(dict(kind="desktop", file="draft.txt"))
            await d.act(dict(kind="key", key="Ctrl+s"))
            await d.act(dict(kind="browser"))
            await d.act(dict(kind="tap", x=50, y=70))
            _, png = await d.act(dict(kind="upload", file="draft.txt"))
            self.assertEqual(Image.open(BytesIO(png)).convert("RGB").getpixel((500, 500)), (0, 255, 0))

    async def test_shared_disconnect_identifies_every_active_session(self):
        from truman.runner import experience
        from contextlib import redirect_stdout
        from io import StringIO
        import json

        class Runtime:
            devices = {}

            async def new(self, name):
                return name

            async def prompt(self, *args):
                await asyncio.Future()

        async def run():
            async with self.pool:
                runtime = Runtime()
                config = dict(
                    surface="browser",
                    files={"site/index.html": "Hello"},
                    brief="Hi",
                    model_profile="Regular reader",
                )
                async with asyncio.TaskGroup() as group:
                    for i in range(2):
                        group.create_task(experience(runtime, self.pool, i, config))
                    while len(runtime.devices) < 2:
                        await asyncio.sleep(0.01)
                    await self.pool.browser.close()
                    await asyncio.sleep(0.1)
                    for d in runtime.devices.values():
                        self.assertTrue(d.interrupted)
                    raise StopAsyncIteration()

        with redirect_stdout(StringIO()) as trace:
            try:
                async with asyncio.timeout(8):
                    await run()
            except* StopAsyncIteration:
                pass
        self.assertEqual(
            {
                e["session"]
                for e in map(json.loads, trace.getvalue().splitlines())
                if e["op"] == "interrupted"
            },
            {"seat0", "seat1"},
        )

    async def test_desktop_viewer_and_a11y_gating_and_clock_buckets(self):
        root = self.fixture("a11y", "<button>Export</button>")
        (root / "report.csv").write_text("team,total\nDesign,100\n")
        async with self.pool.open(0, root, dict(surface="browser")) as d:
            await d.act(dict(kind="wait", ms=200, think_ms=350))
            self.assertEqual(d.last_event["modeled_user_ms"], 350)
            self.assertEqual(d.last_event["intentional_wait_ms"], 200)
            self.assertIsNone(d.last_event["clock_distortion"])
            with self.assertRaises(ValueError):
                await d.act(dict(kind="a11y"))
            _, png = await d.act(dict(kind="desktop", file="report.csv", app="viewer"))
            self.assertIsNotNone(Image.open(BytesIO(png)).getbbox())
            self.assertTrue(d.last_event["emulation_limit"])
            self.assertTrue(d.last_event["clock_distortion"])
        async with self.pool.open(1, root, dict(surface="browser", accessibility=True)) as d:
            info, _ = await d.act(dict(kind="a11y"))
            self.assertIn("Export", info)

    async def test_browser_watch_catches_transient_flash_and_scrub_recovers_frame(self):
        root = self.fixture(
            "flash",
            """<style>body{margin:0;background:#f0f4f8}#toast{display:none;position:fixed;inset:20px;background:#dc2626}</style>
            <div id="toast"></div>
            <script>
            setTimeout(()=>{document.getElementById('toast').style.display='block'}, 900)
            setTimeout(()=>{document.getElementById('toast').style.display='none'}, 1150)
            </script>""",
        )
        async with self.pool.open(0, root, dict(surface="browser")) as d:
            info, final_png = await d.act(
                dict(kind="watch", ms=2000, fps=10, strategy="change", max_frames=5)
            )
            self.assertIn("clip-1", info)
            self.assertEqual(len(d.last_media), 1)
            self.assertEqual(color(final_png), (240, 244, 248))
            sampled_ts = d.last_event["sampling"]["timestamps_ms"]
            self.assertTrue(any(900 <= t <= 1150 for t in sampled_ts), sampled_ts)

            _, scrubbed = await d.act(dict(kind="scrub", clip_id="clip-1", at_ms=1000))
            self.assertEqual(color(scrubbed), (220, 38, 38))

    async def test_thinking_passes_before_a_watch_as_before_any_action(self):
        root = self.fixture(
            "toast", "<body style='background:white'><script>setTimeout(()=>document.body.style.background='red',3000)</script>"
        )
        async with self.pool.open(0, root, dict(surface="browser")) as d:
            _, png = await d.act(dict(kind="watch", ms=100, think_ms=5000))
            self.assertEqual(color(png), (255, 0, 0))
            self.assertEqual(d.last_event["modeled_user_ms"], 5000)
            with self.assertRaises(ValueError):
                await d.act(dict(kind="scrub", at_ms=0, think_ms=-1))

    async def test_long_watch_leaves_other_seats_responsive(self):
        root = self.fixture(
            "motion",
            "<canvas id=c width=1000 height=700></canvas><script>let n=0;setInterval(()=>{const x=c.getContext('2d');"
            "x.fillStyle=`hsl(${n*37},80%,50%)`;x.fillRect((n*53)%900,(n*29)%600,120,90);n++},50)</script>",
        )
        async with self.pool.open(0, root, dict(surface="browser")) as d:
            longest = 0

            async def heartbeat():
                nonlocal longest
                loop = asyncio.get_running_loop()
                while True:
                    before = loop.time()
                    await asyncio.sleep(0.01)
                    longest = max(longest, loop.time() - before)

            beat = asyncio.create_task(heartbeat())
            await d.act(dict(kind="watch", ms=16000, fps=8, max_frames=9))
            await asyncio.sleep(0.05)
            beat.cancel()
        self.assertLess(longest, 1)

    async def test_watch_of_a_live_page_reports_when_frames_were_really_taken(self):
        import time

        async def fetch(*_):
            return 200, {"content-type": "text/html"}, b"<body>live</body>"

        async with self.pool.open(
            0, self.root, dict(surface="browser", url="https://subject.invalid/", _fetch=fetch)
        ) as d:
            fast = d.page.screenshot

            async def slow(**kwargs):
                await asyncio.sleep(0.4)
                return await fast(**kwargs)

            d.page.screenshot = slow
            started = time.monotonic()
            await d.act(dict(kind="watch", ms=1000, fps=8, strategy="even"))
            real_ms = 1000 * (time.monotonic() - started)
        sampling = d.last_event["sampling"]
        self.assertGreater(sampling["duration_ms"], real_ms - 1000)
        self.assertLess(sampling["duration_ms"], real_ms)
        self.assertLessEqual(sampling["total_frames"], 1 + real_ms / 400)

    def sound_page(self):
        if not shutil.which("pulseaudio"):
            self.skipTest("pulseaudio only installed in runtime container")
        return self.fixture(
            "tone",
            """<body style="margin:0;background:white"><script>
            const ctx = new AudioContext();
            setTimeout(() => {
              const osc = ctx.createOscillator();
              osc.connect(ctx.destination);
              osc.start();
              osc.stop(ctx.currentTime + 0.3);
              document.body.style.background = 'red';
            }, 1200);
            </script></body>""",
        )

    async def test_first_watch_hears_a_sound_when_the_screen_shows_it(self):
        async with self.pool.open(2, self.sound_page(), dict(surface="browser", audio=True)) as d:
            await d.act(dict(kind="watch", ms=2500, fps=20))
            seen = next(f.timestamp_ms for f in d._clips["clip-1"].frames if color(f.image) == (255, 0, 0))
            (clip,) = [c for c in d.last_media if c.kind == "audio"]
        with wave.open(BytesIO(clip.data), "rb") as w:
            rate = w.getframerate()
            samples = struct.unpack(f"<{w.getnframes()}h", w.readframes(w.getnframes()))
        heard = 1000 * next(i for i, s in enumerate(samples) if abs(s) > 500) / rate
        self.assertAlmostEqual(heard, seen, delta=250)
        self.assertAlmostEqual(1000 * len(samples) / rate, d.last_event["sampling"]["duration_ms"], delta=50)
        self.assertAlmostEqual(clip.duration_ms, 1000 * len(samples) / rate, delta=1)
        self.assertIn("sound", d.instructions)

    async def test_watch_stops_the_run_when_its_sound_is_lost(self):
        async with self.pool.open(2, self.sound_page(), dict(surface="browser", audio=True)) as d:
            for comm in Path("/proc").glob("[0-9]*/comm"):
                if comm.read_text().strip() == "pulseaudio":
                    os.kill(int(comm.parent.name), signal.SIGKILL)
            with self.assertRaises(RuntimeError):
                await d.act(dict(kind="watch", ms=500))
