---
name: truman
description: Run black-box, leak-free QA or simulated user feedback on disposable software through the installed truman CLI and return an evidence-backed report directly to the user. Use whenever asked to QA, usability-test, or verify user discovery on a repo or feature without teaching a simulated user the answer, or to learn how a product could improve beyond what it does today.
---

Use the installed `truman` CLI (`truman --help`) to run isolated black-box QA and report the findings directly in your reply. The supervising human does not run `truman` or open `.truman/` files manually — you own setup, review, execution, teardown, and reporting.

## 1. Prepare the target repo (automatic, zero human steps)

1. Confirm the target is disposable (never run against production or shared stateful infrastructure). Start a local disposable server/fixture if needed, and stop it when finished.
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
truman review <name> --participants <N>
```

For native iOS (`--surface ios`), Truman boots a headless ephemeral iOS Simulator (APFS-cloned if `--base-udid` is set, deleted on exit) on the macOS host via `axe serve` while keeping the participant isolated inside the `--network none` container. Screenshots are 1:1 logical points (`tap`, `hold`, `drag`, `scroll`, `gesture`, `type`, `button`, opt-in `a11y`). Pass `--udid <UDID>` only when explicitly targeting a connected physical iPhone/iPad.

Rules:
- Keep the private investigation separate from what the participant hears. Supply starting conditions through the product, not the brief.
- Never teach a solution, select for a specific gesture, or assume users will discover a control.
- Read `truman review` (`brief`, `model_profile`, `rewrites`, `access`, `limits`, `private`). If a censor edit harms realism, dispute it with evidence via `truman challenge <name> --evidence "..."`.
- Use `truman override <name> --brief "..." --reason "..."` only when deliberately testing assisted operation; overrides cannot establish unaided discovery.

## 3. Run, reproduce, and inspect

- Run fresh participants: `truman run <name> --participants <N>` (override model or reasoning effort via `TRUMAN_MODEL` / `TRUMAN_EFFORT` if needed).
- Read the structured digest with `truman report` (defaults to latest run) or `truman report <RUN_ID>`. Inspect retained screenshots (`.truman/runs/<RUN_ID>/<session_id>/screen-*.png`) when visual evidence matters.
- Reproduce a finding without model inference via `truman replay <RUN_ID> --session <SESSION_ID>`.
- Restart an interrupted run within the root budget via `truman restart <RUN_ID>`. Keep all failed and interrupted attempts.

## 4. Surface the QA report directly to the user

Present the verdict in your response — never tell the human to go read `.truman/` files:
- If any `HOST OVERRIDE` occurred, put **HOST OVERRIDE**, the run ID, justification, and lost claims at the very top above all findings.
- Report observed user actions, first difficulty, recovery, stopping reason (`voluntary` vs external interruption/cutoff), discrepancies against independent checks, and remaining uncertainty.
- Cite run ID, session IDs, and artifact/screenshot evidence inline.
- Separate difficulties using Truman from defects or friction in the subject product.
- Distinguish unaided discovery from targeted starts, assisted runs, replays, interruptions, and unvisited paths. Never claim human prevalence from simulated sessions.
- Note environment limits when relevant (e.g., single-origin HTTP browser broker, Linux Xvfb desktop emulation, uncalibrated motor/human model).

## 5. Feedback mode: improve the product beyond what it does today

QA (`--mode qa`, the default) checks that intended features work and the baseline experience holds. Feedback (`--mode feedback`) watches a person with a need of their own meet the product, and looks for what it does not attempt yet. Run QA first, or start from a build without known defects, so defects do not drown the feedback.

```sh
truman prepare <name> --mode feedback --profile <saved-profile> \
  --surface browser --url http://127.0.0.1:<port>/ \
  --question "<private research interest>" --situation "<ordinary reason to open it>" \
  --intent "<what the product promises today>" --non-goals "<what it deliberately leaves out>" \
  [--needs <N>]
truman review <name> --participants <N>
truman run <name> --participants <N>
truman feedback <RUN_ID> [<RUN_ID> ...]
```

- Any QA profile works here. Truman drafts a need and what the person does about it today, and shows both in `truman review`; the saved profile does not change. `--needs N` drafts N different needs for the same person and gives one to each participant.
- To define a feedback profile, pass `--audience`, `--need` and `--alternative` with `--profile-name`. QA refuses such a profile, because a personal need has no promised outcome to check.
- A need is about the person's life ("wants to do less reading while playing"), never a feature ("wants voice control"). If you already suspect the answer, put it in `--question`, not in the need.
- `truman feedback` reads finished runs together. It returns at most five `beyond` items plus `undiscovered` and `broken` ones, which belong in a QA run.

Report feedback as what one modelled person did in one situation, never as a fact about the product or its users:
- Open with `qualification.notice`, then name the profile, scenario, assigned need and `need_source`.
- Keep each `statement` attached to its simulated user and scenario. Never shorten it to "users want" or "the product lacks".
- Give `seen_in` as a count of simulated sessions, never as a share of users. Include `would_be_wrong_if` and any `rejected` or omitted items.
- Present `direction_to_test` as an experiment. Ask before filing issues or building from it.
