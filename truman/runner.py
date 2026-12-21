import asyncio
import base64
import json
import os
import secrets
import sys
import tempfile
import time
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path

from .cli import RUN_LIMITS, SELF_LIMITS, access


class Slots:
    def __init__(self, count):
        self.capacity = count
        self.free = list(range(count))
        self.condition = asyncio.Condition()

    @asynccontextmanager
    async def reserve(self, n):
        if not 0 < n <= self.capacity:
            raise ValueError("insufficient slots")
        async with self.condition:
            await self.condition.wait_for(lambda: len(self.free) >= n)
            seats = self.free[:n]
            del self.free[:n]
        try:
            yield seats
        finally:
            async with self.condition:
                self.free.extend(seats)
                self.condition.notify_all()


def check_action(action, state, intent, human):
    if not intent or not action.get("kind"):
        raise ValueError("Provide intent and action kind")
    if human and not all(state and state.get(k) for k in ("noticed", "belief", "mood", "goal")):
        raise ValueError("State requires noticed, belief, mood, goal before action")


async def main():
    from .runtime import Link, Runtime, emit

    job = json.loads(sys.stdin.readline())
    link = Link()
    timeout = job.get("timeout", RUN_LIMITS["timeout"])
    async with AsyncExitStack() as stack:
        receiver = asyncio.create_task(link.receive())
        stack.callback(receiver.cancel)
        runtime = Runtime(link, job.get("slots", 1), job.get("calls", RUN_LIMITS["calls"]))
        runtime.owner = asyncio.current_task()
        await runtime.start(stack)
        if job["op"] == "ask":
            async with asyncio.timeout(timeout):
                result = await runtime.ask(job["prompt"])
        else:
            result = await execute(job, runtime, stack, timeout=timeout)
        emit(
            "resources",
            peak_bytes=int(Path("/sys/fs/cgroup/memory.peak").read_text()),
            calls=runtime.calls,
        )
        emit("result", value=result)


def snapshot(root, sid, stage, names=None):
    from .runtime import emit

    files = {}
    for p in root.iterdir() if names is None else (root / n for n in names):
        if p.is_symlink() or not p.is_file() or p.name.startswith("."):
            continue
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            data = f.read((8 << 20) + 1)
        if len(data) > 8 << 20:
            raise ValueError(f"File exceeds 8 MiB: {p.name}")
        emit("file", path=f"{sid}/{stage}/{p.name}", data=base64.b64encode(data).decode())
        files[p.name] = data.decode(errors="replace")
    return files


def populate(root, files, uid):
    for name, data in files.items():
        p = root / name
        if not p.is_relative_to(root) or ".." in p.parts or any(x.is_symlink() for x in (p, *p.parents)):
            raise ValueError("Invalid fixture path")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.unlink(missing_ok=True)
        p.write_text(data)
        p.chmod(0o755 if name.startswith("bin/") else 0o600)
        os.chown(p, uid, uid)


def _state_delta(previous, current, step):
    if not current:
        return None
    changed = {
        k: current[k]
        for k in ("noticed", "belief", "mood", "goal")
        if k in current and (not previous or previous.get(k) != current[k])
    }
    return {"step": step, "changed": changed} if changed else None


class Session:
    def __init__(self, sid, device, config, family):
        self.sid = sid
        self.device = device
        self.human = config.get("participant", "human") == "human"
        self.cut = config.get("variant") == "interrupted"
        self.interrupted = False
        self.stop_reason = None
        self.family = family
        self.downloads = {}
        self.step = 0
        self.last_state = None
        self.state_history = []
        self.lock = asyncio.Lock()
        self.closed = False

    async def use(self, action, state, intent):
        from mcp.types import ImageContent, TextContent

        from .runtime import emit

        async with self.lock:
            if self.closed or self.interrupted:
                return "Device closed. Finish now."
            check_action(action, state, intent, self.human)
            self.step += 1
            info = dict(session=self.sid, step=self.step)
            t = time.monotonic()
            delta = _state_delta(self.last_state, state, self.step) if self.human else None
            if self.human and state:
                self.last_state = {k: state[k] for k in ("noticed", "belief", "mood", "goal")}
                if delta:
                    self.state_history.append(delta)
            emit("before", **info, action=action, state=state, state_delta=delta, intent=intent, time=t)
            if self.cut and action["kind"] != "observe":
                self.interrupted = True
                self.stop_reason = "external_interruption"
                if hasattr(self.device, "disconnect"):
                    await self.device.disconnect()
                emit("interrupted", **info, reason="Device disconnected externally")
                return "Device disconnected externally. Stop now."
            text, png = await self.device.act(action)
            if names := getattr(self.device, "last_event", {}).get("downloads"):
                self.downloads.update(snapshot(self.device.root, self.sid, "downloads", names))
            if self.family and self.family.active:
                await asyncio.wait([self.family.active], timeout=12)
                text, png = await self.device.act({"kind": "observe"})
            image = None
            reply = []
            if png:
                image = f"{self.sid}/screen-{self.step}.png"
                encoded = base64.b64encode(png).decode()
                emit("file", path=image, data=encoded)
                reply.append(ImageContent(type="image", data=encoded, mimeType="image/png"))
            if text:
                reply.append(TextContent(type="text", text=text))
            emit(
                "after",
                **info,
                text=text,
                image=image,
                physical=getattr(self.device, "last_event", None),
                elapsed=time.monotonic() - t,
            )
            if getattr(self.device, "crashed", False):
                self.interrupted = True
                self.stop_reason = "app_crash"
                emit("interrupted", **info, reason="App process exited unexpectedly")
            return reply


def _classify_failure(exc, session):
    if session.stop_reason:
        return session.stop_reason
    msg = str(exc).lower()
    if "budget" in msg:
        return "budget_exhausted"
    if session.interrupted:
        return "device_fault"
    return "provider_error"


async def experience(runtime, pool, slot, config, family=None, replay=None, role="participant", timed_out=None):
    from .ios_device import IOSDevice
    from .runtime import emit
    from .terminal import Terminal

    async def fetch(method, url, headers, data):
        status, h, b = await runtime.link.call(
            "fetch", method=method, url=url, headers=headers, body=base64.b64encode(data or b"").decode()
        )
        return status, h, base64.b64decode(b)

    async def ios_call(sub, **data):
        return await runtime.link.call("ios", sub=sub, **data)

    async with AsyncExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        uid = 20000 + slot
        os.chown(root, uid, uid)
        populate(root, config.get("files", {}), uid)
        if family:
            await family.listen(stack, root, uid)
        seed = config.get("seed", secrets.randbits(32))
        surface = config["surface"]
        if surface not in ("terminal", "desktop", "browser", "ios"):
            raise ValueError(surface)
        if surface == "terminal":
            cm = Terminal(slot, root, config)
        elif surface == "ios":
            cm = IOSDevice(slot, root, dict(config, seed=seed), ios_call)
        else:
            cm = pool.open(slot, root, dict(config, seed=seed, _fetch=fetch))
        device = await stack.enter_async_context(cm)

        async def capture(stage):
            if surface == "ios":
                return await device.snapshot_container(sid, stage)
            return snapshot(root, sid, stage)
        try:
            sid = await runtime.new("seat" + str(slot), role=role)
        except TypeError:
            sid = await runtime.new("seat" + str(slot))
        session = Session(sid, device, config, family)
        if surface == "browser":

            def disconnected():
                session.interrupted = True
                session.stop_reason = "device_fault"
                emit("interrupted", session=sid, reason="Shared Chromium disconnected")

            browser = device.context.browser
            browser.on("disconnected", disconnected)
            stack.callback(browser.remove_listener, "disconnected", disconnected)
        runtime.devices[slot] = session
        stack.callback(runtime.devices.pop, slot)
        instructions = (
            """Act as the person described below. Use only ordinary product interfaces. Never inspect implementation files or automation internals. First observe. Update compact state from the preceding observation before every action. Distinguish expectations, prior delays and progress. Include think_ms when considering a screen. Stop when satisfied or when alternatives outweigh continuing. Give a short first impression, result and any remaining uncertainty when done.
"""
            + config["model_profile"]
            if session.human
            else """You are a developer agent in a disposable project. Complete the assignment using the installed public interface. Use the interactive shell. Report findings, supporting evidence, uncertainty and any friction using the tools. No simulated human state is needed."""
        )
        prompt = "\n".join([instructions, device.instructions, config["brief"]])
        emit("start", session=sid, prompt=prompt, slot=slot, seed=seed, role=role)
        if family:
            family.parent = sid
        answers = []
        snapshots = []
        error = None
        try:
            if replay is not None:
                session.human = False
                for action in replay:
                    if action["kind"] == "followup":
                        snapshots.append(await capture(0))
                        populate(root, config.get("updates", {}), uid)
                    else:
                        await session.use(action, None, "Directed replay")
                session.stop_reason = "replay_complete"
            else:
                answers.append(await runtime.prompt(sid, prompt))
            snapshots.append(await capture(len(snapshots)))
            if config.get("followup") and not session.interrupted and replay is None:
                populate(root, config.get("updates", {}), uid)
                followup_prompt = config["followup"]
                if session.human and session.last_state:
                    followup_prompt = (
                        f"Prior state: {json.dumps(session.last_state, ensure_ascii=False)}\n"
                        + followup_prompt
                    )
                emit("followup", session=sid, prompt=config["followup"])
                answers.append(await runtime.prompt(sid, followup_prompt))
                snapshots.append(await capture(1))
        except RuntimeError as exc:
            error = str(exc)
            session.interrupted = True
            session.stop_reason = _classify_failure(exc, session)
            emit("interrupted", session=sid, reason=error)
            if not snapshots:
                snapshots.append(await capture(0))
        except asyncio.CancelledError:
            if family and family.disconnected:
                session.interrupted = True
                session.stop_reason = "external_disconnect"
                if not snapshots:
                    snapshots.append(await capture(0))
            elif timed_out and timed_out.is_set():
                session.interrupted = True
                session.stop_reason = "timeout"
                emit("interrupted", session=sid, reason="Run timeout reached")
                if not snapshots:
                    snapshots.append(await capture(0))
            else:
                session.interrupted = True
                session.stop_reason = "cancelled"
                emit("interrupted", session=sid, reason="Cancelled")
                if not snapshots:
                    with suppress(OSError, ValueError):
                        snapshots.append(await capture(0))
                raise
        if session.stop_reason is None:
            session.stop_reason = "external_interruption" if session.interrupted else "voluntary"
        session.closed = True
        emit(
            "frozen",
            session=sid,
            answers=answers,
            stop_reason=session.stop_reason,
            final_state=session.last_state,
        )
        interview = ""
        if config.get("questions") and not session.interrupted and replay is None:
            try:
                interview = await runtime.prompt(
                    sid, "The session is over. No further actions. " + " ".join(config["questions"])
                )
            except RuntimeError as exc:
                error = error or str(exc)
        result = dict(
            id=sid,
            seed=seed,
            answers=answers,
            snapshots=snapshots,
            downloads=session.downloads,
            interview=interview,
            interrupted=session.interrupted,
            stop_reason=session.stop_reason,
            final_state=session.last_state,
            state_history=session.state_history,
        )
        if error:
            result["error"] = error
        return result


def authorize(depth, args):
    cmd = args.get("command")
    if depth:
        raise PermissionError("This project grants one level of QA for expenses only.")
    if cmd == "restart":
        if not args.get("run_id"):
            raise PermissionError("Provide a child session ID from this run to restart.")
        return
    if (
        args.get("scenario") != "expenses"
        or cmd not in ("prepare", "review", "challenge", "run")
        or args.get("participants", 1) != 1
    ):
        raise PermissionError("This project grants one level of QA for expenses only.")


async def execute(job, runtime, stack, timeout=None):
    from .visual import VisualPool

    pool = await stack.enter_async_context(VisualPool())
    slots = Slots(runtime.slots)
    timed_out = asyncio.Event()

    async def run(case):
        if job["op"] == "self":
            async with slots.reserve(2) as (a, b):
                family = Family(runtime, pool, b, case, owner=asyncio.current_task())
                outer = await experience(
                    runtime,
                    pool,
                    a,
                    outer_config(),
                    family=family,
                    role="outer_agent",
                    timed_out=timed_out,
                )
                return dict(outer=outer, children=family.children)
        async with slots.reserve(1) as (slot,):
            return await experience(
                runtime,
                pool,
                slot,
                case,
                replay=job.get("replay"),
                role="participant",
                timed_out=timed_out,
            )

    cases = job["cases"] if job["op"] == "self" else [job["review"]] * job["participants"]
    tasks = [asyncio.create_task(run(case)) for case in cases]
    if timeout is None:
        return list(await asyncio.gather(*tasks))
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    if pending:
        timed_out.set()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    results = []
    for task in tasks:
        if task.cancelled():
            results.append(dict(interrupted=True, stop_reason="timeout", answers=[], snapshots=[]))
        elif exc := task.exception():
            results.append(
                dict(interrupted=True, stop_reason="error", error=str(exc), answers=[], snapshots=[])
            )
        else:
            results.append(task.result())
    return results


def outer_config():
    return dict(
        surface="terminal",
        participant="agent",
        brief="Your team is about to ship an expense reporting tool. Someone in finance needs a monthly report without sitting next to a developer. Truman is installed. Use it to find out how that experience goes and bring back evidence for a colleague to decide what to do. Your project includes a public SKILL.md.",
        files={
            "bin/truman": "#!/usr/bin/env python3\n" + Path(__file__).with_name("cli.py").read_text(),
            "SKILL.md": Path("/opt/SKILL.md").read_text(),
            "README.md": "Project expenses. Disposable QA only. Finance needs a saved monthly total by team that staff can open and check. The expenses scenario includes synthetic finance data, an installed product, and an independent file check. Author your investigation question, user situation, and broad audience with truman prepare. One user at a time. Evidence is retained by session ID. Use only public commands.",
        },
    )


class Family:
    def __init__(self, runtime, pool, slot, case, owner=None):
        self.runtime, self.pool, self.slot, self.case = runtime, pool, slot, case
        self.owner = owner
        self.children = []
        self.active = self.review = None
        self.attempts = 0
        self.disconnected = False
        self.connections = set()

    async def listen(self, stack, root, uid):
        path = root / ".truman.sock"
        server = await asyncio.start_unix_server(self.connect, path)
        os.chown(path, uid, uid)
        await stack.enter_async_context(server)
        stack.push_async_callback(self.close)
        stack.callback(server.close)

    async def close(self):
        tasks = list(self.connections)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def connect(self, reader, writer):
        from .runtime import emit

        task = asyncio.current_task()
        self.connections.add(task)
        try:
            try:
                args = json.loads(await reader.readline())
                authorize(0, args)
                if self.active:
                    raise ValueError("Another operation is in progress")
                self.active = task
                async with asyncio.TaskGroup() as group:
                    result = group.create_task(self.command(args))
                    disconnect = group.create_task(reader.read(1))
                    await asyncio.wait([result, disconnect], return_when=asyncio.FIRST_COMPLETED)
                    if not result.done():
                        self.disconnected = True
                        emit("disconnect", session=self.parent)
                        result.cancel()
                        target = self.owner or getattr(self.runtime, "owner", None)
                        if target and not target.done():
                            target.cancel("Participant disconnected during active QA")
                        return
                    disconnect.cancel()
                response = {"text": result.result()}
            except (ValueError, PermissionError, ExceptionGroup) as exc:
                while isinstance(exc, ExceptionGroup):
                    exc = exc.exceptions[0]
                emit("command_error", session=self.parent, error=str(exc))
                response = {"error": str(exc)}
            writer.write(json.dumps(response).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
            if self.active is task:
                self.active = None
            self.connections.discard(task)

    async def _launch_child(self, previous=None):
        from .fixture import grade
        from .runtime import emit

        if self.attempts >= SELF_LIMITS["attempts"]:
            raise ValueError("Root attempt limit reached")
        self.attempts += 1
        child = await experience(self.runtime, self.pool, self.slot, self.review, role="participant")
        if previous:
            child["previous"] = previous
        child["grade"] = grade(self.case, child["snapshots"], downloads=child["downloads"])
        self.children.append(child)
        emit("child", session=self.parent, child=child["id"], grade=child["grade"], previous=previous)
        return json.dumps(
            {
                k: child[k]
                for k in ("id", "interrupted", "stop_reason", "grade", "answers", "interview")
                if k in child
            },
            ensure_ascii=False,
        )

    async def command(self, args):
        from .prepare import PRINCIPLES, challenge, prepare
        from .runtime import emit

        command = args["command"]
        emit("command", session=self.parent, command=command)
        loop = asyncio.get_running_loop()

        def ask(prompt):
            return asyncio.run_coroutine_threadsafe(self.runtime.ask(prompt), loop).result()

        if command == "prepare":
            missing = [k for k in ("question", "situation", "audience") if not (args.get(k) or "").strip()]
            if missing:
                raise ValueError(
                    "Supply " + ", ".join(f"--{k}" for k in missing) + " to prepare expenses."
                )
            case = {
                k: self.case[k]
                for k in ("variant", "surface", "participant", "files", "followup", "updates")
                if k in self.case
            }
            case.update(
                question=args["question"],
                situation=args["situation"],
                audience=args["audience"],
            )
            self.review = await asyncio.to_thread(prepare, case, ask)
            emit("review", session=self.parent, review=self.review)
            return PRINCIPLES + "\nPrepared expenses. Inspect the review before running."
        if not self.review:
            raise ValueError("Prepare this scenario first.")
        if command == "challenge":
            self.review = await asyncio.to_thread(challenge, self.review, args.get("evidence"), ask)
            emit("review", session=self.parent, review=self.review)
            return json.dumps(
                dict(
                    limits=SELF_LIMITS,
                    access=access(self.review),
                    **{k: self.review[k] for k in ("brief", "model_profile", "rewrites", "surface")},
                ),
                ensure_ascii=False,
            )
        if command == "review":
            return json.dumps(
                dict(
                    limits=SELF_LIMITS,
                    access=access(self.review),
                    participants=1,
                    **{k: self.review[k] for k in ("brief", "model_profile", "rewrites", "surface")},
                ),
                ensure_ascii=False,
            )
        if command == "restart":
            run_id = args["run_id"]
            if not any(c.get("id") == run_id for c in self.children):
                raise PermissionError("Provide a child session ID from this run to restart.")
            return await self._launch_child(previous=run_id)
        return await self._launch_child()


if __name__ == "__main__":
    asyncio.run(main())
