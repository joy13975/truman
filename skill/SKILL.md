---
name: truman
description: Run black-box, leak-free QA on disposable software through the installed truman CLI and return an evidence-backed report directly to the user. Use whenever asked to QA, usability-test, or verify user discovery on a repo or feature without teaching a simulated user the answer.
---

Use the installed `truman` CLI (`truman --help`) or Python SDK (`truman.run_study` / `truman.replay_study` with `IOSDeviceAdapter` / `Device`) to run isolated black-box QA and report findings directly in your reply. You own setup, review, execution, teardown, and reporting — never tell the human to run `truman` or open `.truman/` files.

**Never bypass Truman with ad-hoc driver scripts.** Do not import internal brokers, call AXe/Playwright/simctl directly with hardcoded coordinates, or write PNGs into `.truman/<custom>/` as Truman QA. Every "Truman verified" claim must come from `truman run`, `truman replay`, or `truman.run_study()` recorded under `.truman/runs/<RUN_ID>/` and inspected via `truman report <RUN_ID>`. Scripted driver checks are separate engineering tests.

## 1. Prepare the target repo (automatic, zero human steps)

1. Confirm the target is disposable (never run against production or shared stateful infrastructure). Start a local disposable server/fixture with realistic content (e.g. enough content to scroll, realistic menus/popups open, non-trivial state), and stop it when finished.
2. Ensure `.truman/` is listed in the repo's `.gitignore` before running `truman`.
3. Check for existing scenarios (`truman select` or `.qa/*.json`). If none exist, run non-interactively with flags — do not wait on interactive prompts or require the human to author `.qa/` files first. Only add `.qa/<name>.json` when the repo wants to reuse a scenario or outcome checker.

## 2. Author and review without leaking the answer

Run non-interactive `prepare`, then inspect `review` before launching participants:

```sh
truman prepare <name> \
  --surface <browser|terminal|desktop|ios> \
  [--url http://127.0.0.1:<port>/] [--touch] [--accessibility] \
  [--app path/to/App.app --ios-device "iPhone 17 Pro" --launch-arg KEY --launch-arg VAL] \
  --question "<private research question — may name the mechanism>" \
  --situation "<ordinary user goal — never name buttons, gestures, or commands>" \
  --audience "<broad user background, literacy, and constraints>" \
  [--profile-name <reusable-profile>]
truman review <name> --participants <N> [--timeout <SECONDS>] [--calls <M>]
```

For native iOS (`--surface ios`), Truman boots a headless ephemeral iOS Simulator (APFS-cloned automatically from a cached clean base Simulator, deleted on exit) on the macOS host via `axe serve` while keeping the participant isolated inside the `--network none` container. Screenshots are 1:1 logical points (`tap`, `hold`, `drag`, `path`, `scroll`, `gesture`, `type`, `button`, opt-in `a11y`). Pass `--udid <UDID>` only when explicitly targeting a connected physical iPhone/iPad.

Rules:
- Keep the private investigation separate from what the participant hears. Supply starting conditions through the product, not the brief.
- Never teach a solution, select for a specific gesture, or assume users will discover a control.
- Read `truman review` (`brief`, `model_profile`, `rewrites`, `access`, `limits`, `private`). If a censor edit harms realism, dispute it with evidence via `truman challenge <name> --evidence "..."`.
- Use `truman override <name> --brief "..." --reason "..."` only when deliberately testing assisted operation; overrides cannot establish unaided discovery.

## 3. Run, two-gate usability verification, and inspect

- Run fresh participants with explicit budgets when a repo caps test duration: `truman run <name> --participants <N> [--timeout <SECONDS>] [--calls <M>]` (override model or reasoning effort via `TRUMAN_MODEL` / `TRUMAN_EFFORT` if needed). Prefer `--timeout` over wrapping `truman` in an external shell `timeout`.
- **Two-gate check for new UI controls and gestures:**
  1. **Unaided (`truman run`):** Test whether a fresh participant discovers and uses the new control under realistic starting conditions.
  2. **Assisted (only if unvisited):** Never report an unvisited control as verified. Run a disclosed assisted session (`truman override <name> --brief "..." --reason "Unvisited in <RUN_ID>; verify assisted usability"` -> `truman run <name>`) so an isolated participant still visually locates and operates it under real motor jitter, scrolling, and system menus. Report both runs separately.
- Read the structured digest with `truman report` (defaults to latest run) or `truman report <RUN_ID>`. Inspect retained screenshots (`.truman/runs/<RUN_ID>/<session_id>/screen-*.png`) when visual evidence matters.
- Reproduce a finding without model inference via `truman replay <RUN_ID> --session <SESSION_ID>`.
- Restart an interrupted run within the root budget via `truman restart <RUN_ID>`. Keep all failed and interrupted attempts.

## 4. Surface the QA report directly to the user

Present the verdict in your response:
- Put any `HOST OVERRIDE` or `UNISOLATED` disclosure (banner, run ID, justification, lost claims) above all findings.
- Quote the verbatim `provenance.citation` line from `truman report <RUN_ID>` for every Truman run cited.
- Report observed user actions, first difficulty, recovery, stopping reason (`voluntary` vs external interruption/cutoff), discrepancies against independent checks, and remaining uncertainty.
- Separate difficulties using Truman from defects or friction in the subject product.
- Distinguish unaided discovery (`provenance.allows_unaided_discovery: true`) from assisted runs (`HOST OVERRIDE`), replays, interruptions, and unvisited paths. Never claim human prevalence from simulated sessions.
- Note environment limits when relevant (e.g., single-origin HTTP browser broker, Linux Xvfb desktop emulation, Simulator haptics/120Hz limits, uncalibrated motor model).
