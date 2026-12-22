<p align="center">
  <img src="assets/logo.svg" alt="Truman logo" width="128" height="128">
</p>

<h1 align="center">Truman</h1>

<p align="center"><strong>Leak-free black-box QA for software built with coding agents.</strong></p>

Truman runs fresh, isolated simulated users against your running app — browser, CLI/TUI, Linux desktop, native iOS, or a plugged-in custom device — without leaking your implementation, git history, or intended solution into the test session.

Scripted E2E tests verify that a known path still works. They cannot tell you whether a first-time user understands what to do, discovers a gesture, notices an error, or trusts a misleading success message. Truman separates **who knows the answer** (you and your developer agent) from **who experiences the product** (a fresh participant inside an isolated sandbox), then checks outcomes independently against real artifacts.

## How it works

```text
Developer agent (any harness) or Python host
  ├─ Blind profile author  → builds a user mental model before seeing the app
  ├─ Independent censor    → strips hints and answers from the brief, explains every edit
  └─ Isolated participant  → interacts through scoped device tools only; outcomes graded outside
```

- **Strict knowledge boundary:** Participants never see your conversation, source checkout, tests, or research question.
- **Disclosed overrides:** Coaching a run is allowed only through explicit overrides that stamp disclosures and strip unaided-discovery claims.
- **Independent grading & replay:** Artifacts, downloads, screenshots, and crash logs are captured outside participant reach; recorded physical inputs replay deterministically without model inference.
- **Standalone CLI or embeddable library:** Run out of the box via the network-isolated Docker runtime and portable agent skill, or import `truman` as a pure-Python library with your own agent executor and device/CUA driver.

## Install

Requires Docker (Linux ARM64 engine with Landlock ABI 3), [`uv`](https://docs.astral.sh/uv/), and any OpenAI-compatible streaming `/v1/responses` endpoint (`--surface ios` also requires macOS, Xcode Simulator, and [`axe`](https://github.com/cameroncooke/AXe)).

```sh
docker build -t truman:local .
uv tool install --editable .
truman install-skills
```

Then ask your coding agent in any repository:

> Use `/truman` to QA `<feature or UX question>` against a disposable local instance.

Only send synthetic data to test runs.

## Where things live

| Topic | Source of truth |
| --- | --- |
| Agent workflow & CLI usage | [`skill/SKILL.md`](skill/SKILL.md) and `truman --help` ([`truman/cli.py`](truman/cli.py)) |
| Provider endpoint & config resolution | [`truman/broker.py`](truman/broker.py) |
| Blind profile author, censor, challenges & overrides | [`truman/prepare.py`](truman/prepare.py) |
| Feedback mode, looking beyond intended behavior | [`docs/spec.md`](docs/spec.md#feedback-mode) and [`truman/feedback.py`](truman/feedback.py) |
| Pure-Python BYO Executor / BYO Device library, sensory modalities & video scrubbing | [`truman/__init__.py`](truman/__init__.py), [`truman/sdk.py`](truman/sdk.py), and [`truman/media.py`](truman/media.py) |
| Native iOS host preflight & Simulator/device broker | [`truman/ios_broker.py`](truman/ios_broker.py) |
| Product specification, surfaces, timing & known limits | [`docs/spec.md`](docs/spec.md) |
| Bounded self-qualification (`truman self-qa`) | [`.qa/README.md`](.qa/README.md) |
| Container image & test suite | [`Dockerfile`](Dockerfile) and [`tests/`](tests/) |

## License

[MIT](LICENSE)
