import asyncio
import ctypes as C
import errno
import fcntl
import os
import pty
import shlex
import signal
import subprocess
import socket
import struct
import sys
import termios
import time
from contextlib import suppress
from pathlib import Path


def _restrict(root):
    libc = C.CDLL(None, use_errno=True)

    def syscall(n, *args):
        result = libc.syscall(n, *args)
        if result < 0:
            raise OSError(C.get_errno(), os.strerror(C.get_errno()))
        return result

    # Linux landlock.h: ABI 3 covers through LANDLOCK_ACCESS_FS_TRUNCATE.
    create, add, restrict = 444, 445, 446
    if syscall(create, 0, 0, 1) < 3:
        raise RuntimeError("Terminal requires Landlock ABI 3 or newer")
    rights = (1 << 15) - 1
    policy = syscall(create, struct.pack("Q", rights), 8, 0)
    read_exec = (1 << 0) | (1 << 2) | (1 << 3)
    rules = {root: rights, "/usr": read_exec, "/dev/tty": 6, "/dev/null": 6}
    if os.path.exists("/etc/terminfo"):
        rules["/etc/terminfo"] = read_exec
    for path, mask in rules.items():
        fd = os.open(path, os.O_PATH)
        try:
            syscall(add, policy, 1, struct.pack("Qi", mask, fd), 0)
        finally:
            os.close(fd)
    if libc.prctl(38, 1, 0, 0, 0) < 0:
        raise OSError(C.get_errno(), "PR_SET_NO_NEW_PRIVS")
    syscall(restrict, policy, 0)
    os.close(policy)


def _local_sockets_only():
    class Condition(C.Structure):
        _fields_ = [("arg", C.c_uint), ("op", C.c_uint), ("a", C.c_uint64), ("b", C.c_uint64)]

    sec = C.CDLL("libseccomp.so.2")
    sec.seccomp_init.restype = C.c_void_p
    context = C.c_void_p(sec.seccomp_init(0x7FFF0000))
    if not context:
        raise MemoryError("seccomp_init")
    block = 0x50000 | errno.EPERM
    # SCMP_CMP_NE on socket's domain limits the developer client to local IPC.
    domain = Condition(0, 1, socket.AF_UNIX, 0)
    for name in [b"socket", b"io_uring_setup"]:
        n = sec.seccomp_syscall_resolve_name(name)
        code = sec.seccomp_rule_add_array(context, block, n, int(name == b"socket"), C.byref(domain))
        if code < 0:
            raise OSError(-code, name.decode())
    code = sec.seccomp_load(context)
    if code < 0:
        raise OSError(-code, "seccomp_load")
    sec.seccomp_release(context)


def _human_console(root):
    # Readline leaves queued terminal input available to interactive products.
    import readline

    readline.parse_and_bind("tab: self-insert")
    products = {
        p.name: p
        for p in (Path(root) / "bin").glob("*")
        if not p.is_symlink() and p.is_file() and os.access(p, os.X_OK)
    }
    print("Installed products:", ", ".join(sorted(products)) or "none")
    while True:
        try:
            argv = shlex.split(input("$ "))
            if not argv:
                continue
            cmd, *args = argv
            if cmd == "exit":
                return
            if cmd in products:
                subprocess.run([products[cmd], *args])
            elif cmd == "pwd" and not args:
                print(root)
            elif cmd == "ls" and all(a in {"-a", "-l", "-la", "-al", "."} for a in args):
                subprocess.run(["/usr/bin/ls", *args])
            elif (
                cmd in {"cat", "head", "tail", "wc"}
                and args
                and all(
                    Path(a).name == a
                    and not a.startswith(".")
                    and not Path(a).is_symlink()
                    and Path(a).is_file()
                    for a in args
                )
            ):
                subprocess.run(["/usr/bin/" + cmd, "--", *args])
            else:
                print(
                    "Restricted terminal. Use installed products, ls, pwd, or cat/head/tail/wc on plain workspace files."
                )
        except KeyboardInterrupt:
            print()
        except EOFError:
            return
        except (ValueError, OSError) as exc:
            print(exc)


def _launch():
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    root = os.getcwd()
    _local_sockets_only()
    _restrict(root)
    if sys.argv[1] == "human":
        return _human_console(root)
    os.execv("/bin/bash", ["bash", "--norc", "--noprofile", "-i"])


class Terminal:
    instructions = (
        "Interactive shell. Actions: observe; type with text (include newline to submit, "
        "or send literal control characters); interrupt; resize with rows and cols; "
        "scroll with lines above current view; wait with ms."
    )

    def __init__(self, slot: int, root: Path, config: dict):
        self.root = root
        self.uid = 20000 + slot
        self.human = config.get("participant") == "human"
        self.last_event = {}
        if self.human:
            self.instructions += " Restricted terminal. Use installed products directly, one command per line. Diagnostics: ls, pwd, cat, head, tail, wc on plain workspace files."

    async def __aenter__(self):
        import pyte

        self.loop = asyncio.get_running_loop()
        self.screen = pyte.HistoryScreen(100, 28, history=2000)
        self.stream = pyte.ByteStream(self.screen)
        self.master, slave = pty.openpty()
        try:
            termios.tcsetwinsize(slave, (self.screen.lines, self.screen.columns))
            os.fchown(slave, self.uid, self.uid)
            os.set_blocking(self.master, False)
            self.proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                str(Path(__file__).resolve()),
                "human" if self.human else "agent",
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=self.root,
                start_new_session=True,
                user=self.uid,
                group=self.uid,
                extra_groups=[],
                env=dict(
                    PATH=f"{self.root}/bin:/usr/local/bin:/usr/bin:/bin",
                    HOME=str(self.root),
                    TMPDIR=str(self.root),
                    TERM="xterm-256color",
                    LANG="C.UTF-8",
                    PS1="$ ",
                ),
            )
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)
        self.loop.add_reader(self.master, self._read)
        return self

    def _read(self):
        try:
            chunk = os.read(self.master, 8192)
        except BlockingIOError:
            return
        except OSError as e:
            if e.errno != errno.EIO:
                raise
            chunk = b""
        if chunk:
            self.stream.feed(chunk)
        else:
            self.loop.remove_reader(self.master)

    async def _write(self, message):
        data = memoryview(message.encode())
        while data:
            try:
                data = data[os.write(self.master, data) :]
            except BlockingIOError:
                await asyncio.sleep(0.01)

    def _snapshot(self, offset):
        past = self.screen.history.top
        offset = min(len(past), max(offset, 0))
        lines = self.screen.display
        if offset:
            start = len(past) - offset
            tail = list(past)[start : start + self.screen.lines]
            lines = ["".join(row[x].data for x in range(self.screen.columns)) for row in tail] + lines[
                : self.screen.lines - len(tail)
            ]
        result = "\n".join(line.rstrip() for line in lines).rstrip()
        if self.proc.returncode is not None:
            result += f"\n[Shell exited with status {self.proc.returncode}]"
        return result

    async def act(self, action: dict) -> tuple[str, None]:
        start = time.monotonic()
        think_ms = int(action.get("think_ms", 0))
        if not 0 <= think_ms <= 60000:
            raise ValueError("Duration outside 0–60000 ms")
        delay = 0.15
        intentional_wait_ms = 0
        offset = 0
        match action:
            case {"kind": "type", "text": str(text)}:
                await asyncio.wait_for(self._write(text), 3)
            case {"kind": "interrupt"}:
                await self._write("\x03")
            case {"kind": "resize", "cols": int(cols), "rows": int(rows)} if (
                1 <= rows <= 100 and 1 <= cols <= 300
            ):
                termios.tcsetwinsize(self.master, (rows, cols))
                self.screen.resize(lines=rows, columns=cols)
            case {"kind": "scroll", "lines": int(n)}:
                offset = n
            case {"kind": "wait", "ms": int(ms)} if 0 <= ms <= 60000:
                delay = ms / 1000
                intentional_wait_ms = ms
            case {"kind": "observe"}:
                pass
            case _:
                raise ValueError(self.instructions)
        await asyncio.sleep(delay)
        wall_ms = round(1000 * (time.monotonic() - start))
        self.last_event = {
            "clock": "live",
            "clock_distortion": "Terminal processes advance during inference",
            "modeled_user_ms": think_ms,
            "intentional_wait_ms": intentional_wait_ms,
            "app_response_ms": max(0, wall_ms - intentional_wait_ms),
            "wall_ms": wall_ms,
        }
        return self._snapshot(offset), None

    def _is_zombie(self, proc_dir: Path) -> bool:
        with suppress(FileNotFoundError, ProcessLookupError, PermissionError):
            stat = (proc_dir / "stat").read_text()
            return stat.rsplit(")", 1)[-1].split()[0] == "Z"
        return True

    async def disconnect(self):
        if self.proc.returncode is None:
            with suppress(ProcessLookupError):
                os.kill(self.proc.pid, signal.SIGKILL)
        for p in Path("/proc").glob("[0-9]*"):
            with suppress(FileNotFoundError, ProcessLookupError):
                if p.stat().st_uid == self.uid and not self._is_zombie(p):
                    os.kill(int(p.name), signal.SIGKILL)
        with suppress(ProcessLookupError):
            await asyncio.wait_for(self.proc.wait(), 2)

    async def __aexit__(self, *exc):
        self.loop.remove_reader(self.master)
        os.close(self.master)
        # A detached job can outlive both its shell and the shell's process group.
        async with asyncio.timeout(4):
            if self.proc.returncode is None:
                with suppress(ProcessLookupError):
                    os.kill(self.proc.pid, signal.SIGKILL)
            await self.proc.wait()
            while True:
                remaining = False
                for p in Path("/proc").glob("[0-9]*"):
                    with suppress(FileNotFoundError, ProcessLookupError):
                        if p.stat().st_uid == self.uid:
                            pid = int(p.name)
                            if self._is_zombie(p):
                                with suppress(ChildProcessError):
                                    os.waitpid(pid, os.WNOHANG)
                                continue
                            remaining = True
                            os.kill(pid, signal.SIGKILL)
                if not remaining:
                    break
                await asyncio.sleep(0.02)


if __name__ == "__main__":
    _launch()
