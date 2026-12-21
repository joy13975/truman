<p align="center">
  <img src="assets/logo.svg" alt="Truman logo" width="128" height="128">
</p>

<h1 align="center">Truman</h1>

<p align="center"><strong>Leak-free black-box QA for software built with coding agents.</strong></p>

Truman runs fresh, network-isolated simulated users against your running app — browser, CLI/TUI, Linux desktop, or native iOS — without leaking your implementation, git history, or intended solution into the test session.

Scripted E2E tests verify that a known path still works. They cannot tell you whether someone encountering your product for the first time understands what to do, discovers a gesture, notices an error, or trusts a misleading success message. Truman separates **who knows the answer** (you and your developer agent) from **who experiences the product** (a fresh participant inside an isolated sandbox), then verifies outcomes independently against real artifacts.

## How it works

```text
Your developer agent (Claude Code, Codex, OpenCode, or CLI)
  └─ truman prepare / review / run / report
       ├─ Blind profile author   → builds a user mental model before seeing the app
       ├─ Independent censor     → strips hints & answers from the participant brief
       └─ Host broker            → mediates LLM inference, single-origin HTTP, & iOS Simulator
            └─ Network-isolated Docker container (--network none)
                 └─ Fresh OpenCode participant(s) with scoped device tools
                      ├─ Browser  (isolated Chromium contexts, touch/mouse, downloads)
                      ├─ CLI/TUI  (real PTY, Landlock + seccomp AF_UNIX-only, per-slot UID)
                      ├─ Desktop  (isolated Xvfb display, editor + file/CSV viewer)
                      └─ Native iOS (host-brokered headless iOS Simulator / device via AXe)
```

Key properties:

- **Strict knowledge boundary.** Participants never inherit your chat history, repo checkout, source code, test assertions, or scenario name. An independent censor reviews every brief, profile, and attachment before a session starts and explains every edit.
- **Disclosed overrides, never silent coaching.** You can challenge a censor rewrite with evidence (`truman challenge`) or force an assisted test (`truman override`). Overrides stamp a prominent `HOST OVERRIDE` disclosure at the top of the report and strip unaided-discovery claims.
- **Independent outcome verification.** A participant can believe a wrong export succeeded. Truman captures downloads, workspace files, screenshots, app container files, and `.ips` crash reports outside the participant's reach and evaluates them with host-side checks.
- **Seeded motor variation & deterministic replay.** Pointer and touch inputs use seeded bias, drift, and curved paths; hit testing stays inside the app. Any recorded session can be replayed verbatim (`truman replay`) without model inference.
- **Agent-native across harnesses.** One CLI and one portable skill ([`skill/SKILL.md`](skill/SKILL.md)) work with Claude Code, Codex, OpenCode, or any agent that runs shell commands and reads JSON.

## Requirements

- **Docker** with a Linux ARM64 engine supporting Landlock ABI 3
- **[`uv`](https://docs.astral.sh/uv/)** (Python 3.12+)
- **Inference endpoint:** any streaming OpenAI-compatible `/v1/responses` endpoint (`TRUMAN_ENDPOINT`, `TRUMAN_KEY`, `TRUMAN_MODEL`, or `OPENAI_API_KEY`, or `~/.config/truman/config.json`)
- **For `--surface ios` (macOS only):** Xcode with an iOS Simulator runtime and [`axe`](https://github.com/cameroncooke/AXe) (`brew install cameroncooke/axe/axe`)

## Install

From a checkout of this repository:

```sh
docker build -t truman:local .
uv tool install --editable .
truman install-skills
truman --help
```

`truman install-skills` symlinks [`skill/`](skill/SKILL.md) into `~/.claude/skills/truman`, `~/.codex/skills/truman`, `~/.agents/skills/truman`, and `~/.config/opencode/skills/truman` (for whichever harnesses exist on your machine).

Rebuild the Docker image (`docker build -t truman:local .`) after modifying `truman/` or `skill/SKILL.md`. The CLI checks the installed package checksum against `truman:local` before launching runs.

### Provider configuration

Configure any OpenAI-compatible streaming Responses API endpoint via environment variables:

```sh
export TRUMAN_ENDPOINT="https://api.openai.com/v1"
export TRUMAN_KEY="sk-..."           # or OPENAI_API_KEY
export TRUMAN_MODEL="gpt-5"          # model id supported by your endpoint
export TRUMAN_EFFORT="medium"        # optional; reasoning effort level (default: medium)
```

Or save defaults in `~/.config/truman/config.json` (override path with `TRUMAN_CONFIG`):

```json
{
  "endpoint": "https://api.openai.com/v1",
  "api_key": "sk-...",
  "model": "gpt-5",
  "effort": "medium"
}
```

Environment variables take precedence over `config.json`. Only send synthetic data to test runs: scenario text and device observations are transmitted to the configured inference provider.

## Quick start

### Through your developer agent (recommended)

After running `truman install-skills`, ask your coding agent in any repository:

> Use `/truman` to QA `<feature or UX question>` against a disposable local instance.

Your agent handles `.gitignore` (`.truman/`), non-interactive `truman prepare` / `review` / `run`, and summarizes the structured findings from `truman report` directly in chat.

### Directly from the CLI

Add `.truman/` to `.gitignore` in the target repository (it stores private research questions, profiles, screenshots, and reports).

**Browser example (non-interactive):**

```sh
truman prepare checkout \
  --surface browser \
  --url http://127.0.0.1:3000/ \
  --touch \
  --question "Can a first-time visitor find how to apply a promo code without help?" \
  --situation "You are buying a single item and want to apply code SAVE10 before paying." \
  --audience "Everyday mobile shoppers comfortable with iOS Safari, new to this store."

truman review checkout
truman run checkout --participants 4
truman report
```

**Native iOS example (ephemeral headless iOS Simulator):**

```sh
# One-time host preflight: prevent Simulator from touching your Mac clipboard or keyboard
defaults write com.apple.iphonesimulator PasteboardAutomaticSync -bool false
defaults write com.apple.iphonesimulator ConnectHardwareKeyboard -bool false

truman prepare tabs \
  --surface ios \
  --app build/Debug-iphonesimulator/MyApp.app \
  --ios-device "iPhone 17 Pro" \
  --launch-arg=-TestOrigin --launch-arg=http://127.0.0.1:3000 \
  --question "Can a user find an offscreen tab and return to their starting tab?" \
  --situation "Check the Planning tab, then return to where you started." \
  --audience "iOS users familiar with developer tools, first time using this app."

truman review tabs
truman run tabs --participants 1
truman report
```

## Reusable repository overlays (`.qa/`)

To share scenarios or automated outcome checkers across runs, add `.qa/<name>.json` in your target repository:

```json
{
  "surface": "browser",
  "url": "http://127.0.0.1:3000/",
  "touch": true,
  "question": "Can a new player discover that holding the clock advances crop growth?",
  "situation": "You would like to harvest your first crop before leaving.",
  "conditions": "All chores completed in a fresh garden",
  "paths": ["src/garden/*"]
}
```

Then select matching scenarios from a diff and run them:

```sh
truman select src/garden/clock.ts
truman prepare garden --interview
truman review garden
truman run garden --participants 4
```

| Overlay field | Purpose |
| --- | --- |
| `surface` | `"browser"`, `"terminal"`, `"desktop"`, or `"ios"`. |
| `audience` / `profile` | Broad user description, saved profile name under `.truman/profiles/`, or reviewed `model_profile`. Use `--profile-name` on `prepare` to version a profile. |
| `participant` | `"human"` (default, uses a pre-exposure mental model and motor variation) or `"agent"` (developer agent with isolated shell). |
| `files` | Map relative paths to UTF-8 contents (`site/index.html` for offline browser, executable under `bin/` for terminal, text/CSV file for desktop). Non-code attachments are reviewed by the censor. |
| `accessibility` | Boolean (default `false`) enabling opt-in ARIA / iOS accessibility tree snapshots. |
| `followup`, `updates` | Follow-up prompt and updated files delivered to the same participant after the first stage. |
| `questions` | Private retrospective interview questions asked after device interaction freezes. |
| `check` | Host-side argv command that reads participant artifacts JSON on stdin and prints a JSON verdict on stdout. |
| `paths` | Glob patterns matched by `truman select`. |

## CLI reference

| Command | Purpose |
| --- | --- |
| `truman prepare <name>` | Author a scenario (interactive or via flags), build a blind user profile, and run independent censor review. |
| `truman review <name>` | Dry-run inspection of the reviewed brief, profile, rewrites, device access, and limits before starting sessions. |
| `truman challenge <name> --evidence ...` | Dispute a censor rewrite with evidence and receive a reasoned revision. |
| `truman override <name> --brief ... --reason ...` | Replace the brief for an explicitly assisted run (stamps `HOST OVERRIDE` on reports). |
| `truman run <name> [--participants N] [--slots M] [--max-cost USD]` | Launch fresh isolated participants against the reviewed scenario. |
| `truman report [RUN_ID]` | Print a structured JSON digest of the latest (or specified) run, including timing, usage by role, and artifacts. |
| `truman replay <RUN_ID> [--session ID]` | Deterministically replay recorded physical inputs without model inference. |
| `truman restart <RUN_ID>` | Start a linked fresh attempt after interruption, deducting prior spend/calls/time from root limits. |
| `truman select [paths...]` | List `.qa/*.json` scenarios matching changed paths (defaults to `git diff HEAD`). |
| `truman models [--benchmarks FILE] [--visual]` | Inspect live provider capabilities and optional Artificial Analysis cost-frontier candidates. |
| `truman install-skills` | Symlink `skill/` into installed coding agent skill directories. |
| `truman self-qa` | Run Truman's bounded two-level self-qualification suite (see [`.qa/README.md`](.qa/README.md)). |

## Python library (BYO Executor & BYO Device)

If your application already owns an agent runtime or browser/CUA substrate (for example, an orchestrator running inside cloud containers where Docker-in-Docker is unavailable), import `truman` directly as a pure-Python library (`httpx` only — no Docker, Playwright, or MCP runtime required):

```python
import asyncio
from pathlib import Path
from truman import (
    Device, DeviceObservation, IsolationAttestation,
    ResponsesExecutor, make_responses_ask, prepare_scenario, run_study, replay_study,
)

class MyScopedBrowser(Device):
    instructions = "Viewport 1280x800. Use tap x y, type text, observe."
    viewport = (1280, 800)
    brokered_scope = True  # host enforces origin/auth isolation outside the agent

    async def act(self, command: dict) -> DeviceObservation:
        ...  # forward perturbed command to your CUA / browser adapter

review = prepare_scenario(
    {
        "surface": "custom",
        "question": "Can a first-time user export the summary without hints?",
        "situation": "You need a CSV summary of this month's records.",
        "audience": "Operations analyst comfortable with web apps, new to this tool.",
    },
    ask=make_responses_ask(),
)

executor = ResponsesExecutor()  # or subclass Executor for your own agent runtime
report = asyncio.run(
    run_study(
        review,
        executor=executor,
        device_factory=lambda slot, seed: MyScopedBrowser(),
        participants=2,
        checker=lambda participant: {"has_csv": bool(participant["downloads"])},
    )
)
# Deterministically replay any recorded session without model inference:
replay = asyncio.run(
    replay_study(Path(".truman/runs") / report["id"], device_factory=lambda s, seed: MyScopedBrowser())
)
```

- **Isolation contract:** Every `Executor` declares an `IsolationAttestation(fresh_session=..., scoped_tools=..., brokered_scope=...)` (with `brokered_scope` also satisfiable by `Device.brokered_scope = True`). `run_study()` fails loud if any invariant is unattested unless `allow_unisolated=True` is explicitly passed, in which case `report["isolation_disclosures"]` stamps the missing guarantees and strips unaided-discovery claims.
- **MCP bridge:** For MCP-native BYO executors (such as an external OpenCode room), `async with serve_device_mcp(device_session) as mcp_url:` exposes any `DeviceSession` over Streamable HTTP as a single scoped `use` tool.
- **Unified reports:** Library runs write the same `.truman/runs/<id>/` layout (`job.json`, `events.jsonl`, `results.json`, `report.json`, screenshots, stage snapshots) and work with `truman report` / `build_report_digest()`.

## Surfaces, isolation, and limits

| Surface | Isolation | Known limits |
| --- | --- | --- |
| **Browser** | Shared Chromium inside `--network none` container; fresh context per participant; host broker allows HTTP only to target origin; WebSockets, service workers, and audio disabled. | Isolates client state only; reset or partition server-side state per participant. Local pages use a controlled JS clock; remote pages disclose live-clock distortion. |
| **CLI / TUI** | Real PTY, Landlock ABI 3 filesystem rules, `libseccomp` AF_UNIX-only filter, per-slot UID. | Suitable for trusted disposable programs, not hostile multi-tenant untrusted binaries. |
| **Desktop** | Isolated Linux Xvfb display with plain-text editor and read-only file/CSV viewer; isolated clipboard and focus. | Linux Xvfb emulation cannot establish native macOS or Windows behavior. |
| **Native iOS** | Ephemeral headless iOS Simulator (`xcrun simctl` create or APFS clone, deleted on exit) driven via `axe serve` on host; participant stays in `--network none` Docker; 1:1 logical-point VLM screenshots + full-res archive, container snapshots, and `.ips` crash reports. Opt-in physical device via `--udid`. | Simulator shares the macOS host network and cannot measure 120Hz ProMotion frame pacing or physical haptics. Max 2 concurrent simulator slots (1 for physical device). |

Simulated sessions generate usability hypotheses — they do not measure prevalence among real humans. Truman separates `modeled_user_ms`, `app_response_ms`, `intentional_wait_ms`, `inference_ms`, and `transport_ms`, reports unknown provider costs as `null` rather than `$0`, and retains partial evidence on errors, timeouts, and interruptions.

## Documentation and development

- [`docs/spec.md`](docs/spec.md) — product specification, knowledge boundaries, mental-model loop, runtime, and inference contract
- [`skill/SKILL.md`](skill/SKILL.md) — portable agent skill installed by `truman install-skills`
- [`.qa/README.md`](.qa/README.md) — bounded two-level self-qualification protocol (`truman self-qa`)

Run the test suite and linter:

```sh
docker run --rm --init --network none -v "$PWD/tests:/opt/tests:ro" --entrypoint python truman:local -m unittest discover -s /opt/tests -v
uv run ruff check truman tests
```

## License

[MIT](LICENSE)
