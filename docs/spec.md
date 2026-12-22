# Truman product specification

## Purpose

Developers need to learn what people can accomplish with a product before asking people to spend time on it. A scripted run can follow the intended path perfectly while a first-time user has no idea what to do. Today each project has to rebuild the environment, participant instructions, evidence capture and evaluation.

Truman provides those capabilities once. The developer specifies the question. Each participant learns through the product and pursues a personal goal. Truman checks the outcome independently and shows the developer where the experience diverged from expectations.

| User | Outcome |
| --- | --- |
| Human developer | See what a participant did, what influenced the run, what succeeded and what still lacks evidence. |
| Host developer agent | Convert a change or product question into focused QA without writing a walkthrough or a persona prompt. |
| Repository maintainer | Reuse profiles, realistic starting conditions and outcome checks without maintaining a harness. |

Truman runs in one of two modes, chosen per run. QA asks whether intended features work and the baseline experience is functional. [Feedback](#feedback-mode) looks for ways to improve the product beyond its current functionality and intended experience.

Subject repositories own their unit tests and fixes. Truman exercises running software. Simulated behavior generates usability hypotheses. It cannot establish the prevalence of a behavior among humans. A scripted reproduction can prove a mechanism works, never that someone discovered it.

## Who knows what

| Role | May know | Responsibility |
| --- | --- | --- |
| Host | Product, source, diff, issue, intended behavior, developer instructions | Pick questions and conditions, prepare a target, review rewrites and inspect results. |
| Profile author | Interview answers about the intended population and circumstances | Write the general model before seeing a test question, solution or target screen. |
| Independent censor | Host request, model, public user knowledge, conditions and candidate brief | Preserve the purpose through rewriting and explain each change to the host. |
| Participant | Personal model, situation, ordinary resources, current device and own experience | Pursue a goal, explore, make mistakes, learn, recover, switch goals or quit. |
| Evaluator | Frozen evidence, questions, requirements and private checks | Establish outcomes, distinguish failures and identify unsupported claims. |

The host can be a person or any calling harness. Never inherit its conversation, project instructions, memories, tools or credentials into the participant. Keep host and evaluator records outside the participant workspace. A simulated end user does not see the host skill, scenario name, tests, answer key, other sessions or future requests. Give it neutral device instructions.

## Repository overlay

Start with a target, permitted actions and a situation supplied interactively or through `.qa/README.md`. Add only the material the repository reuses. Treat the entire overlay as host input. Do not concatenate it into participant instructions.

| Optional contribution | Use |
| --- | --- |
| Profiles | Save interview answers and reviewed population models across scenarios. |
| Scenarios | Describe the investigation, user need, entry point, conditions, variations and private follow-ups. |
| Fixtures and setup | Supply synthetic files, disposable accounts, saved states and references to existing startup or reset routines. |
| Outcome checks | Verify deliverables or observable state against independently specified requirements. |
| Cleanup | Remove run-owned state and verify that shared infrastructure and developer devices remain intact. |

A business application might supply a synthetic invoice file, a follow-up correction and a workbook checker. A game might supply a saved garden, a controllable clock and tutorial variants. A CLI might supply a seeded conversation archive and the expected original passage. None needs its own agent launcher.

The host may choose scenarios from a diff. Reuse recorded actions to reproduce known defects. For a claim about independent discovery, use a fresh participant. Keep targeted starts, open exploration, assisted operation and scripted replays separate in the report.

## Preparing a participant

A product whose ordinary user is a developer agent uses an actual agent as its participant. Give it the public assignment, documentation, skill and CLI available to such a user. Human state modeling and motor variation apply to simulated people. In self-QA these roles occur at different levels.

### Interview

Interview the host developer agent, allowing the supervising human to inspect and correct the result. Reuse existing answers. Ask only for distinctions that could affect behavior. Distinguish observed user behavior, host assumptions and Truman's inferences. Keep uncertain traits explicit.

| Ask about | Model the consequence |
| --- | --- |
| Goals, competing tasks, enjoyment and risk | What makes effort worthwhile, what feels costly and what alternatives exist? |
| Prior knowledge, vocabulary, IT and domain literacy | Which concepts are familiar? How does the person interpret unfamiliar terms? |
| Abstraction, memory and learning | When do they infer a rule, seek an example or repeat a known procedure? |
| Attention, visual scanning and reading | Where do they tend to look first, what do they skim and when do they inspect details? |
| Emotional tendencies and recovery | What raises or reduces trust, frustration, confidence, boredom and curiosity? |
| Device experience and physical habits | How familiar are they with modern iOS gestures in general? Do they explore? Which hand, posture and pointing device do they use? |

A host can specify broad platform fluency or willingness to explore gestures. Tailoring familiarity to the exact gesture under investigation requires a disclosed override. A genuine prior encounter belongs in a returning-user condition with its source recorded.

### Mental model before action

Write and version a reusable description of how the person forms expectations, responds to evidence, allocates attention, values alternatives and changes goals. Freeze it before exposure to the application. Instantiate the person's circumstances and initial state separately for each run. New learning changes beliefs during play without retroactively changing the profile.

For example, a curious engineer values uncertain outcomes they can investigate. A surprising result increases interest when another experiment seems possible. Repetition loses value as predictions become reliable. An unexplained failure reduces confidence. An explanation or successful recovery can restore it. These tendencies apply across products.

The runtime maintains continuity across actions, tool waits and context compaction.

1. Record what was available to perceive, what the participant reports noticing and the elapsed user time. Distinguish a visible clue from a noticed clue.
2. Update beliefs, expectations, current goal and relevant emotional state from the preceding state and observations. Record compact changes with event references. Preserve uncertainty. Never invent unseen facts.
3. Select an intention from the updated state and available alternatives. Persist the state and intention before dispatching input. Do not ask for a running monologue or a justification after each click.
4. Deliver the physical action. Only the resulting user-visible feedback informs the next decision. Rejected taps and unexplained waits still consume user time.
5. Preserve the terminal state and reason when the participant stops. Explain voluntary abandonment through the accumulated experience and alternatives. An external cutoff cannot be scored as a voluntary choice.

An initial three-second load, the same delay after every edit and a wait for an anticipated result have different histories. A trait such as impatience alone cannot justify abandonment. Evaluate the model against contrasting histories and, where available, held-out human traces. Compare first choices, recovery, help seeking and abandonment. Label simulated attention as an estimate, never measured gaze.

## Scenario review

Show the host the knowledge boundaries before accepting an investigation. The host may describe the solution in full. The independent censor writes a credible user situation, moves factual circumstances into the prepared environment and retains the research question privately. Apply the same review to profile customizations, attachments, tool descriptions, follow-ups and live host messages.

Allow ordinary prior knowledge and everything the user genuinely encounters. Preserve authentic product output, including accidental disclosures. Neutral container paths and Git status are immaterial unless they convey privileged information. Prevent access to privileged resources at the tool and environment boundary.

### Worked example

**Private question.** Can a player discover that holding the clock opens time controls? Does a tutorial change what happens?

**Starting state.** The crop is healthy and growing. Pending chores are complete. Prepare equivalent starts with the ordinary tutorial enabled and absent. Confirm separately that both devices can register sustained contact. The capability check uses a different session.

**Participant brief**

> You'd like to see your first harvest before you leave. You've finished tending the plants and would rather spend your remaining time doing something interesting than watching them grow.

| Host input | Censor decision and explanation |
| --- | --- |
| See the crop mature sooner | Preserve the motivation. It makes the situation worth acting on. |
| There is nothing else to do | Set up completed chores. Telling the player that no alternatives exist would foreclose exploration. |
| Manipulate time by holding the clock | Keep the mechanism and target private. Naming them would answer the discovery question. |
| Knows long-press gestures | Replace with general iOS proficiency if supported by the interview. The narrower preference selects for the answer. |
| With and without a tutorial | Vary the product. Do not announce which clue the player should notice. |

Record whether the player tries something else, discovers the control, uses it successfully or stops. A successful alternative may accomplish the personal goal while leaving clock discovery unobserved. A tutorial that was available but never read is different from a clue the player followed.

### Challenges and overrides

A dry run shows the exact proposed brief, conditions, participants, tool access, limits and every rewrite before launching participants. Each change records the original, replacement or relocation, applicable principle, reason and effect on what can be inferred. Preserve useful intent even when some material is disputed. A rewrite alone never rejects a scenario.

The host may challenge a change with evidence, receive a reasoned revision, accept it or explicitly override it with a justification. Execute the reviewed version. Re-review changed inputs. Never silently regenerate an accepted brief.

**HOST OVERRIDE** must be the first visible notice to the responsible human at intervention and at the top of the resulting report, ahead of any verdict. Return a structured disclosure to the calling harness as well. Name the disputed wording, actor, justification, affected runs and lost claims. Keep the original review, final brief and intervention history. Record a sanitized override-feedback entry in `.truman/censor-overrides.jsonl` (or invoke an optional `TRUMAN_OVERRIDE_HOOK`) for each override, including the disagreement category and a minimal example without subject data or secrets. Surface delivery failures and preserve the pending record.

Interrupting a run freezes its evidence. Restart with a new participant and reset state, linked to the previous attempt. Never erase a failed attempt. Assistance ends the unaided portion immediately. An override can expose the solution for an assisted test. It cannot change access permissions, conceal intervention or turn assisted evidence into unaided discovery.

## Feedback mode

A saved profile describes a person and the mode belongs to the run, so any QA profile can give feedback. Feedback adds two things to the person: a need from their own life and what they do about it today. Truman drafts both from the profile without seeing the research question or product intent, one at a time so that each differs from the last, and shows them for review. A profile saved with a need is a feedback profile. QA refuses it, because nothing was promised that a personal need could be checked against.

| Rule | Reason |
| --- | --- |
| The censor reviews every need. | "Wants voice control" plants an answer that would come back as a discovery. |
| Each run has one mode and fresh participants. | Someone sent to finish a QA task has already been steered. |
| The participant is never told that feedback is wanted. They return once, days later in their own time, and may decline. | What people do shows more than what they suggest, and declining to return is evidence. |
| Interviews ask about needs, workarounds and reasons to leave, after the record is frozen. | Feature requests, ratings and promises to buy from a simulated person carry no information. |
| A separate analyst holds the intent and non-goals and sorts findings into *broken*, *undiscovered* and *beyond*. | The first two belong to QA. |
| Truman checks every citation. A finding needs a recorded step from every session it cites, and each quote must appear in what that person said. | Words alone may only repeat the assigned need. |

**Feedback is never objective.** Truman, not the analyst, attaches the simulated user, assigned need and scenario to every statement, and the report opens with what it cannot establish: what real users want, how common a need is, and whether a direction would help. Each *beyond* item names what real users would do that shows it is wrong.

## Runtime

One portable skill and CLI serve every caller. OpenCode owns participant inference and conversation history. A warm, isolated Linux container hosts one OpenCode server, separate conversations with individually scoped tools, a scheduler and a device broker. Start with four concurrent participants and queue excess work. Reclaim per-run resources on success, failure, cancellation and disconnect.

The host broker mediates target and inference access. Keep provider credentials, private checks and unrestricted host networking outside the container. Deny arbitrary shell access to the control environment. Allow only explicitly scoped diagnostics. Give the subject CLI its own user environment. Treat pages, files and terminal output as untrusted data that cannot grant permission. Never seize the developer's keyboard, display, browser, audio output or personal downloads.

| Surface | User interface | Isolation and fidelity |
| --- | --- | --- |
| Browser | Screenshots, pointer, keyboard, scroll, files and touch. Accessible navigation when appropriate to the user. | Share one Chromium instance with a fresh browser context per participant. Scope tabs, popups, permissions, downloads, storage and accounts. Enforce network limits in the broker. Never expose raw browser debugging to participants. |
| Desktop | Isolated display, windows, ordinary application switching and user files. | Separate display, clipboard, focus and inputs. Report emulation limits. A Linux desktop cannot establish native iOS or macOS behavior. |
| CLI and TUI | Installed product, real pseudoterminal, terminal rendering, help, prompts, pipes, interrupts and permitted output files. | Separate user filesystem, process access and network scope. Exclude the source checkout and sibling sessions. |
| Native iOS | 1:1 logical-point screenshots, tap, hold, curved drag, continuous multi-point path, scroll, multi-touch gestures, typing, hardware buttons, and opt-in accessibility tree. | Host broker APFS-clones a headless ephemeral iOS Simulator from a cached clean base snapshot (or targets an opt-in physical `--udid`) via `axe serve` and `xcrun simctl` while the participant stays inside the `--network none` Linux container. Archives full-resolution screenshots, app container files, and `.ips` crash reports. Simulator shares host network and cannot verify 120Hz ProMotion frame pacing or physical haptics. |

Use visual interaction for visual discovery. An accessibility snapshot can help verify a business task, but cannot prove that a sighted user would recognize an icon. Return the next observation with the action where possible. Check required device capabilities before a run. If a gesture cannot be delivered, report a device limitation and route to a capable device if available.

Browser contexts separate ordinary session state. Treat untrusted programs and incompatible trust boundaries as requiring stronger isolation. If a shared process fails, identify every affected run and preserve partial evidence.

### Pluggable executor and device library

Hosts with their own agent substrate or computer-use driver can import Truman directly as a pure-Python library (`truman.sdk`, `truman.motor`, `truman.prepare`) without running Truman's Docker container:

- **BYO Device (`Device`):** Implements `open()`, `act(command) -> DeviceObservation`, `capture(stage)`, `on_followup(updates)`, and `close()`. `DeviceSession` wraps every device with Truman's seeded `MotorModel`, state-delta enforcement, artifact/screenshot archiving, and freeze-before-interview lifecycle. Native iOS library callers use `IOSDeviceAdapter(Device)` rather than the private host broker so every iOS action stays inside `DeviceSession` and `IsolationAttestation`.
- **BYO Executor (`Executor`):** Implements `run_turn()` (plus optional `open_session()` / `close_session()`). `serve_device_mcp(device_session)` bridges any `DeviceSession` over Streamable HTTP MCP for MCP-native executors, and `ResponsesExecutor` provides a built-in OpenAI-compatible Responses API loop.
- **Isolation attestation:** Every executor declares `IsolationAttestation(fresh_session, scoped_tools, brokered_scope)` (with `brokered_scope` also satisfiable by `Device.brokered_scope`). `run_study()` rejects unattested runs by default; passing `allow_unisolated=True` records prominent `isolation_disclosures` in the report and strips unaided-discovery and leak-free isolation claims.
- **Sensory contract:** Devices declare the modalities they need and executors the ones they support. `run_study()` refuses a mismatch before opening any device. An executor needs no video support: Truman adapts recorded video to images, discloses the sampling and lets the participant look closer at any moment. A recording that cannot be delivered stops the session. [`truman/media.py`](../truman/media.py) and [`truman/sdk.py`](../truman/sdk.py) define the details.

### Physical input and time

Keep the intended target and actual event stream separately. Use inexpensive, seeded variation in pointing bias, endpoint, contact duration, drift, drag path, pauses and scroll distance. Distinguish mouse from touch. A hold must be able to remain stationary, continue into a drag and release. Separate deliberation time from finger-down duration.

Let the application perform hit testing. Do not snap to controls, invent a failure percentage, silently correct misses or tell the participant which element it actually hit. Preserve the seed and delivered events for precise replay. Use measured input where available and identify assumptions otherwise. Detailed biomechanical simulation is outside scope.

Track modeled user time, observed application response, intentional waiting, model inference and transport separately. Count overlapping intervals once. When supported, pause simulated time during inference and advance it for human actions and waits. Disclose timing distortion on live systems. Never skip a user-visible wait to improve a result.

### Inference

Connect to any OpenAI-compatible streaming `/v1/responses` endpoint configured through environment variables (`TRUMAN_ENDPOINT`, `TRUMAN_KEY`, `TRUMAN_MODEL`, `TRUMAN_EFFORT`, or `OPENAI_API_KEY`) or `~/.config/truman/config.json`, defaulting to `medium` reasoning effort. Keep provider integration behind the host broker. Pass session identity through via `x-opencode-session-id` and delegate routing/channel fallback to the configured endpoint. Never silently substitute a different model or reduce effort.

Use live capability metadata for tool support, image input where required and available effort levels. For automatic candidate selection, prefer the task-cost frontier among eligible models scoring above 30 on the same Artificial Analysis Intelligence Index version at medium effort. A max-effort result is insufficient. Benchmark changes must not silently replace the configured default. Record requested and observed routing, token usage and known costs. Distinguish participant, review and subject-side inference. Report unknown cost separately from zero.

## Evidence and judgment

Capture the build, reviewed scenario, starting state, independent participant identity, model version, device, intervention history, timed observations and inputs, artifacts, resource use and cleanup result. Keep private host records separate from participant observations. Use run IDs to connect events, retries and evidence. Minimize sensitive data in reports and override feedback.

Freeze the record before asking retrospective questions. Capture the first impression before revealing research interests. Accept uncertainty and do not send a coached participant back to establish discovery.

| Question | Required evidence |
| --- | --- |
| What happened to the participant? | Observed choices, first difficulty, recovery, stopping reason and their own account, distinguished from interpretation. |
| Did the user accomplish the job? | Check actual saved state or deliverables against independent requirements. Accept any valid path. Preserve both original and revised results when requirements change. |
| What can the developer conclude? | For each finding, show the expectation, observed result, evidence, competing explanations and limits. Separate product failure, usability friction, unvisited paths and inconclusive runs. |
| Can the finding be reproduced? | Starting conditions and recorded inputs sufficient for a directed replay. Retain the original exploratory evidence. |

A participant can believe a wrong export is correct. An unvisited feature has no discovery evidence — and no usability evidence until a separate, disclosed `HOST OVERRIDE` assisted run tests whether a user who knows the control exists can visually locate and operate it. A budget cutoff, device fault or lost session is inconclusive for the affected question. Every reported Truman verdict cites the canonical `provenance.citation` emitted by `truman report <RUN_ID>` so simulated runs cannot be conflated with ad-hoc driver scripts. Report coverage separately by starting state and assistance. Never convert these distinctions into one product health score.

[Self-QA release protocol](../.qa/README.md)
