import asyncio
import os
import random
import re
import secrets
import sys
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.async_api import async_playwright

# Headless Chromium shares its platform clipboard across BrowserContexts.
_CLIPBOARD = """
(() => {
  const copy = window.trumanCopy;
  if (navigator.clipboard) Object.defineProperty(navigator, 'clipboard', {
      value: {writeText: text => copy(String(text))}
  });
  for(const type of ['copy','cut','paste']) {
    window.addEventListener(type, e => {
      if (!e.isTrusted) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      if(type === 'paste') return;
      const el = document.activeElement;
      if (el?.type === 'password') return;
      const text = el?.selectionStart != null ?
        el.value.slice(el.selectionStart,el.selectionEnd) : String(window.getSelection());
      if(text) {
        copy(text);
        if(type === 'cut') document.execCommand('delete');
      }
    }, true);
  }
})()
"""

_EDITOR = """
import tkinter as tk,sys
from pathlib import Path
f=Path(sys.argv[1])
window=tk.Tk()
window.geometry("960x640+0+0")
label=tk.Label(window,text=f.name+'     Ctrl+S to save')
label.pack()
text=tk.Text(window,font=('DejaVu Sans Mono',15),undo=True)
text.pack(fill='both',expand=True)
text.insert('1.0', f.read_text() if f.exists() else '')
text.mark_set('insert','1.0')
text.focus_force()
def save(_):
 f.write_text(text.get('1.0','end-1c'))
 label.config(text=f.name+'     Saved')
 return 'break'
text.bind('<Control-s>',save)
def activate(stream,_):
 stream.readline()
 window.lift()
 text.focus_force()
 print('ready',flush=True)
window.tk.createfilehandler(sys.stdin,tk.READABLE,activate)
window.mainloop()
"""


_VIEWER = """
import csv,sys,tkinter as tk
from pathlib import Path
f=Path(sys.argv[1])
window=tk.Tk()
window.geometry("960x640+0+0")
tk.Label(window,text=f.name+'     Read-only viewer').pack()
body=tk.Text(window,font=('DejaVu Sans Mono',15))
body.pack(fill='both',expand=True)
raw=f.read_text() if f.exists() else ''
if f.suffix.lower()=='.csv' and raw.strip():
 rows=list(csv.reader(raw.splitlines()))
 widths=[max(len(r[i]) if i<len(r) else 0 for r in rows) for i in range(max(len(r) for r in rows))]
 rendered='\\n'.join(' | '.join((r[i] if i<len(r) else '').ljust(widths[i]) for i in range(len(widths))) for r in rows)
else:
 rendered=raw
body.insert('1.0',rendered)
body.config(state='disabled')
def activate(stream,_):
 stream.readline()
 window.lift()
 window.focus_force()
 print('ready',flush=True)
window.tk.createfilehandler(sys.stdin,tk.READABLE,activate)
window.mainloop()
"""

_APPS = {"editor": _EDITOR, "viewer": _VIEWER}


async def _stop(proc):
    if proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 2)
        except TimeoutError:
            proc.kill()
            await proc.wait()


async def _run(env, *args):
    p = await asyncio.create_subprocess_exec(*args, env=env, stdout=asyncio.subprocess.DEVNULL)
    try:
        if await asyncio.wait_for(p.wait(), 4):
            raise RuntimeError(f"{args[0]} failed")
    finally:
        await _stop(p)


class VisualPool:
    def __init__(self):
        self.stack = AsyncExitStack()
        self.lock = asyncio.Lock()
        self.x11_lock = asyncio.Lock()
        self.browser = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.stack.aclose()

    async def _browser(self, touch):
        async with self.lock:
            if self.browser is None or not self.browser.is_connected():
                pw = await self.stack.enter_async_context(async_playwright())
                self.browser = await pw.chromium.launch(
                    executable_path="/usr/bin/chromium",
                    args=["--mute-audio", "--disable-background-networking"],
                )
                self.stack.push_async_callback(self.browser.close)
                self.checked = False
            if touch and not self.checked:
                async with AsyncExitStack() as stack:
                    probe = Device(0, None, dict(touch=True), stack)
                    probe.context = await self.browser.new_context(has_touch=True, is_mobile=True)
                    stack.push_async_callback(probe.context.close)
                    probe.page = await probe.context.new_page()
                    await probe.page.set_content(
                        '<script>onpointerdown=e=>{if(e.pointerType==="touch")window.timer=setTimeout(()=>document.title="ok",500)};onpointerup=()=>clearTimeout(window.timer)</script>'
                    )
                    await probe.contact([(0, 10, 10), (600, 10, 10)])
                    if await probe.page.title() != "ok":
                        raise RuntimeError("Touch hold unavailable")
                    self.checked = True
            return self.browser

    async def preflight(self):
        await self._browser(True)

    @asynccontextmanager
    async def open(self, slot: int, root: Path, config: dict):
        async with AsyncExitStack() as stack:
            d = Device(slot, root, config, stack, x11_lock=self.x11_lock)
            if config["surface"] == "desktop":
                await d.editor(config.get("file", "notes.txt"))
            else:
                await d.start(await self._browser(d.touch))
            yield d


class Device:
    instructions = 'Screen pixels, origin upper left. Use JSON kind observe, tap x y, hold x y ms, drag x y to_x to_y ms (optional hold_ms before moving), scroll x y dy, key key, type text, wait ms. Optional think_ms is time considering the screen. Fields are separate JSON keys. Desktop opens a file using {"kind":"desktop","file":"name","app":"editor"|"viewer"} (default editor).'

    def __init__(self, slot, root, config, stack, x11_lock=None):
        self.root = root
        self.config = config
        self.stack = stack
        self.x11_lock = x11_lock or asyncio.Lock()
        self.slot = slot
        self.windows = {}
        self.display = None
        self.env = None
        self.context = None
        self.touch = config.get("touch", False)
        self.accessibility = bool(config.get("accessibility", False))
        self.frozen = False
        self.last_event = {}
        self.seed = config.get("seed", 0)
        self.rng = random.Random(self.seed)
        self.sigma = 2.5 if self.touch else 1
        self.bias = [self.rng.gauss(0, self.sigma / 2) for _ in range(2)]
        self.downloads = []
        self.chooser = None
        self.denied = []

    def path(self, name):
        if Path(name).name != name or name in ("", "..") or (self.root / name).is_symlink():
            raise ValueError("Choose a file in this workspace")
        return self.root / name

    async def start_display(self):
        home = self.stack.enter_context(tempfile.TemporaryDirectory())
        auth = Path(home) / "authority"
        auth.touch()
        display = f":{100 + self.slot}"
        env = dict(
            HOME=home, XAUTHORITY=str(auth), DISPLAY=display, LANG="C.UTF-8", PATH="/usr/bin:/bin"
        )
        await _run(env, "xauth", "add", display, ".", secrets.token_hex(16))
        async with self.x11_lock:
            os.makedirs("/tmp/.X11-unix", mode=0o1777, exist_ok=True)
            server = await asyncio.create_subprocess_exec(
                "Xvfb",
                display,
                "-screen",
                "0",
                "960x640x24",
                "-nolisten",
                "tcp",
                "-auth",
                str(auth),
                env=env,
            )
            self.stack.push_async_callback(_stop, server)
            for _ in range(100):
                if Path("/tmp/.X11-unix/X" + display[1:]).exists():
                    break
                await asyncio.sleep(0.02)
        self.display = env

    async def editor(self, name, app_name="editor"):
        if app_name not in _APPS:
            raise ValueError(f"Unsupported desktop app {app_name}")
        path = self.path(name)
        if self.display is None:
            await self.start_display()
        self.env = self.display
        key = (app_name, name)
        if key not in self.windows:
            if path.exists():
                path.read_text()
            app = await asyncio.create_subprocess_exec(
                "/usr/bin/python3",
                "-I",
                "-c",
                _APPS[app_name],
                str(path),
                env=self.env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            self.stack.push_async_callback(_stop, app)
            self.windows[key] = app
        app = self.windows[key]
        app.stdin.write(b"activate\n")
        if not await asyncio.wait_for(app.stdout.readline(), 5):
            raise RuntimeError("Desktop app failed")

    async def disconnect(self):
        if self.context is not None:
            await self.context.close()
        for app in list(self.windows.values()):
            await _stop(app)

    async def start(self, browser):
        self.instructions += " Browser also supports back, tab index (zero based), upload file after clicking a file chooser, browser to return from desktop."
        if self.accessibility:
            self.instructions += " Accessible navigation: a11y returns the page accessibility tree."
        self.url = self.config.get("url", "https://truman.invalid/")
        if "url" in self.config and "_fetch" not in self.config:
            raise ValueError("Live URL needs an approved broker connection")
        self.context = await browser.new_context(
            viewport=dict(width=402, height=874) if self.touch else dict(width=1024, height=720),
            has_touch=self.touch,
            is_mobile=self.touch,
            service_workers="block",
        )
        self.stack.push_async_callback(self.context.close)
        self.clipboard = ""

        def copy(text):
            if isinstance(text, str):
                self.clipboard = text

        await self.context.expose_function("trumanCopy", copy)
        await self.context.add_init_script(_CLIPBOARD)
        await self.context.route("**/*", self.route)
        await self.context.route_web_socket("**/*", lambda ws: ws.close())

        def register(p):
            p.on("download", lambda d: self.downloads.append(d))
            p.on("filechooser", lambda chooser: setattr(self, "chooser", chooser))

        self.context.on("page", register)
        self.page = await self.context.new_page()
        self.context.set_default_timeout(8000)
        self.frozen = "url" not in self.config
        if self.frozen:
            epoch = datetime.now(timezone.utc)
            await self.page.clock.install(time=epoch)
            await self.page.clock.pause_at(epoch + timedelta(seconds=1))
        await self.page.goto(self.url, wait_until="domcontentloaded")

    async def route(self, r):
        req = r.request
        parts = urlsplit(req.url)
        if parts[:2] != urlsplit(self.url)[:2]:
            self.denied.append(parts.netloc)
            await r.abort()
        elif self.frozen:
            site = (self.root / "site").resolve()
            path = (site / unquote(parts.path).lstrip("/")).resolve()
            if path.is_dir():
                path = (path / "index.html").resolve()
            if path.is_relative_to(site) and path.is_file():
                await r.fulfill(path=path)
            else:
                await r.fulfill(status=404, body="Not found")
        else:
            status, headers, body = await self.config["_fetch"](
                req.method, req.url, await req.all_headers(), req.post_data_buffer or b""
            )
            await r.fulfill(status=status, headers=headers, body=body)

    async def delay(self, ms, bucket="app_response_ms"):
        if not 0 <= ms <= 60000:
            raise ValueError("Duration outside 0–60000 ms")
        if self.frozen and not self.env:
            self.last_event[bucket] = self.last_event.get(bucket, 0) + ms
            await self.page.clock.run_for(ms)
        else:
            await asyncio.sleep(ms / 1000)
            if bucket != "app_response_ms":
                self.last_event[bucket] = self.last_event.get(bucket, 0) + ms

    def points(self, a):
        def target(k):
            return [
                round(int(a[k + axis]) + bias + self.rng.gauss(0, self.sigma))
                for axis, bias in zip("xy", self.bias)
            ]

        start = target("")
        kind = a["kind"]
        hold = int(a.get("ms", 700) if kind == "hold" else a.get("hold_ms", 0) if kind == "drag" else 80)
        pts = [(0, *start)]
        if hold:
            pts.append(
                (
                    max(1, round(hold * self.rng.uniform(0.94, 1.06))),
                    *(
                        start
                        if self.rng.random() < 0.25
                        else [v + self.rng.randint(-1, 1) for v in start]
                    ),
                )
            )
        if kind == "drag":
            end = target("to_")
            arc = self.rng.uniform(-10, 10)
            delay = pts[-1][0]
            duration = int(a.get("ms", 400))
            pause = self.rng.randrange(3, 10)
            for step in range(1, 13):
                u = step / 12
                t = u * u * (3 - 2 * u)
                pts.append(
                    (
                        round(duration * (0.92 * u + (0.08 if step >= pause else 0))) + delay,
                        *(round(v + (w - v) * t + arc * t * (1 - t)) for v, w in zip(start, end)),
                    )
                )
        return pts

    async def contact(self, points):
        self.last_event["points"] = points
        touch = self.touch and not self.env
        if touch:
            cdp = await self.context.new_cdp_session(self.page)

        async def emit(phase, x, y):
            if self.env:
                args = {"Start": ["mousedown", "1"], "Move": [], "End": ["mouseup", "1"]}[phase]
                await _run(self.env, "xdotool", "mousemove", str(x), str(y), *args)
            elif touch:
                await cdp.send(
                    "Input.dispatchTouchEvent",
                    dict(type="touch" + phase, touchPoints=[] if phase == "End" else [dict(x=x, y=y)]),
                )
            else:
                await self.page.mouse.move(x, y)
                if phase == "Start":
                    await self.page.mouse.down()
                if phase == "End":
                    await self.page.mouse.up()

        last = 0
        try:
            for i, (ms, x, y) in enumerate(points):
                await self.delay(ms - last, "modeled_user_ms")
                last = ms
                await emit("Move" if i else "Start", x, y)
            await emit("End", x, y)
        finally:
            if touch:
                await cdp.detach()

    async def act(self, a):
        start = time.monotonic()
        modeled = self.frozen and not self.env
        self.last_event = {
            "intended": a,
            "seed": self.seed,
            "denied": self.denied,
            "clock": "modeled" if modeled else "live",
            "clock_distortion": (
                None if modeled else "Live browser or desktop clock advances during model inference"
            ),
            "modeled_user_ms": 0,
            "intentional_wait_ms": 0,
            "app_response_ms": 0,
        }
        kind = a["kind"]
        if a.get("think_ms"):
            think = int(a["think_ms"])
            if not 0 <= think <= 60000:
                raise ValueError("Duration outside 0–60000 ms")
            if modeled:
                await self.delay(think, "modeled_user_ms")
            else:
                self.last_event["modeled_user_ms"] += think
        a11y_text = None
        if kind in ("tap", "drag", "hold"):
            await self.contact(self.points(a))
        elif kind == "desktop":
            await self.editor(a["file"], a.get("app", "editor"))
        elif kind == "wait":
            await self.delay(int(a["ms"]), "intentional_wait_ms")
        elif kind == "browser" and self.context:
            self.env = None
        elif kind == "a11y" and self.accessibility and not self.env and self.context:
            a11y_text = await self.page.locator(":root").aria_snapshot()
        elif kind == "scroll":
            x, y = int(a["x"]), int(a["y"])
            delta = round(int(a["dy"]) * self.rng.uniform(0.91, 1.09))
            self.last_event["dy"] = delta
            if self.env:
                await _run(
                    self.env,
                    "xdotool",
                    "mousemove",
                    str(x),
                    str(y),
                    "click",
                    "--repeat",
                    str(max(1, round(abs(delta) / 100))),
                    "5" if delta > 0 else "4",
                )
            elif self.touch:
                await self.contact(
                    self.points(dict(kind="drag", x=x, y=y, to_x=x, to_y=min(870, max(4, y - delta))))
                )
            else:
                await self.page.mouse.move(x, y)
                await self.page.mouse.wheel(0, delta)
        elif kind != "observe":
            if self.env:
                if kind == "key":
                    key = a["key"]
                    if not re.fullmatch(
                        r"(?i)(?:(?:ctrl|control|shift|alt)\+)*(?:[a-z0-9]|end|home|left|right|up|down|return|enter|escape|delete|space|backspace|tab)",
                        key,
                    ):
                        raise ValueError("Unsupported desktop shortcut")
                    token = key.split("+")[-1].lower()
                    keysym = {"enter": "Return", "backspace": "BackSpace", "space": "space"}.get(
                        token, token.capitalize() if len(token) > 1 else token
                    )
                    args = ["key", "--", key[: -len(token)].lower() + keysym]
                elif kind == "type":
                    args = ["type", "--", a["text"]]
                else:
                    raise ValueError("Unsupported desktop action")
                await _run(self.env, "xdotool", *args)
            elif kind == "key":
                key = a["key"]
                if key.lower() in ("control+v", "ctrl+v", "control+shift+v", "shift+insert"):
                    if self.clipboard:
                        await self.page.keyboard.insert_text(self.clipboard)
                else:
                    await self.page.keyboard.press(key)
            elif kind == "type":
                await self.page.keyboard.insert_text(a["text"])
            elif kind == "back":
                await self.page.go_back(wait_until="domcontentloaded")
            elif kind == "tab":
                self.page = self.context.pages[int(a["index"])]
                await self.page.bring_to_front()
            elif kind == "upload" and self.chooser:
                await self.chooser.set_files(self.path(a["file"]))
                self.chooser = None
            else:
                raise ValueError("Unsupported browser action")
        await self.delay(160, "app_response_ms")
        if self.env:
            capture = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-c",
                "from PIL import ImageGrab; import sys; ImageGrab.grab().save(sys.stdout.buffer, 'PNG')",
                env=self.env,
                stdout=asyncio.subprocess.PIPE,
            )
            try:
                image, _ = await asyncio.wait_for(capture.communicate(), 4)
                if capture.returncode:
                    raise RuntimeError("Screenshot failed")
            finally:
                await _stop(capture)
            self.last_event["emulation_limit"] = (
                "Linux Xvfb desktop cannot establish native iOS or macOS behavior"
            )
            info = "Desktop 960x640"
        else:
            image = await self.page.screenshot(timeout=4000)
            info = f"Browser {self.page.viewport_size} tabs={len(self.context.pages)}"
            if a11y_text is not None:
                info += "\n" + a11y_text
        while self.downloads:
            d = self.downloads.pop(0)
            path = self.path(d.suggested_filename)
            index = 1
            while path.exists():
                path = path.with_name(f"{index}-{d.suggested_filename}")
                index += 1
            await d.save_as(path)
            self.last_event.setdefault("downloads", []).append(path.name)
            info += f" Downloaded {path.name}."
        wall_ms = round(1000 * (time.monotonic() - start))
        active_modeled = self.frozen and not self.env
        self.last_event["clock"] = "modeled" if active_modeled else "live"
        self.last_event["clock_distortion"] = (
            None if active_modeled else "Live browser or desktop clock advances during model inference"
        )
        self.last_event["wall_ms"] = wall_ms
        if not active_modeled:
            real_user_wait = self.last_event["intentional_wait_ms"] + (
                self.last_event["points"][-1][0] if self.last_event.get("points") else 0
            )
            self.last_event["app_response_ms"] = max(0, wall_ms - real_user_wait)
        return info, image
