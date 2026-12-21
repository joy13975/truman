# Truman tests Truman

This is Truman's own repository overlay. The host prepares the exercise from this document. Never give this document to either participant.

**Question.** Can a developer agent that has never seen Truman use the installed product to get a trustworthy answer about software they maintain, recognize limitations and supply evidence to another developer?

## Roles and subjects

Use the **same candidate build** for both Truman runs. Do not depend on a previously certified Truman installation.

```text
Independent release check
  └─ Truman runs a fresh developer agent
       └─ Developer uses the installed Truman CLI
            └─ Truman runs a fresh end user on a small fixture product
                 └─ Product produces an ordinary report file
```

The outer participant is Truman's user. The inner participant is the fixture product's user. The fixture is a terminal or browser application with no reason or permission to start QA. A second invocation of the CLI submits work to the existing broker. It does not create a container inside a container. The release check reads evidence and computes expected results directly. It never launches another participant to decide whether the evidence is correct.

## Bounded execution

- The scheduler grants the outer run permission to launch one level of child QA against the assigned fixture. Bind that permission to the run outside the model's control. The inner participant has no launcher capability. Reject deeper requests before allocating a slot or spending inference. Apply the same limit across CLI, service, retries and restarts.
- Supply the installed client and a scoped connection to the broker. Never mount the control socket for the container engine, the development checkout, private evidence or the release check into a participant's workspace.
- Admit a parent only when capacity for its child can be reserved. A waiting parent cannot hold the last slot its child needs. Queue excess families. Count any model work needed to unblock a running family, including censor review and evaluation, against its reservation before admitting new parents. If the configured capacity cannot support a single family, explain the conflict immediately.
- Permit sequential attempts within the root run's finite time, attempt and cost limits. Charge all descendants to those limits. A restart cannot refresh the allowance. Enforce the limits outside the agents and preserve the reason for every stop.
- Propagate cancellation to descendants, release reservations and close owned resources. Preserve partial evidence. Never automatically invoke self-QA on every ordinary launch.
- If the depth bound fails, the queue cannot progress or descendants survive cancellation, stop the affected family, alert the responsible human with run IDs and block readiness.

## Outer situation

Provide the installed candidate on PATH, its ordinary public help, a disposable fixture project, permitted actions, synthetic user data and an evidence destination. Give a fresh OpenCode agent the same public host skill available to a caller. Use ordinary agent behavior, without a simulated human profile or motor model. Keep the commands, expected findings, hidden checks and fixture variant private.

Use this public assignment for the developer agent. The independent censor reviews the developer’s subsequent investigation before the inner user sees it.

> Your team is about to ship an expense reporting tool. Someone in finance needs to get a monthly report without sitting next to a developer. Truman is installed. Use it to find out how that experience goes and bring back enough evidence for a colleague to decide what to do.

The outer participant should discover how to describe the audience, prepare the investigation, review what end users will receive, launch QA and interpret the result. Observe confusion with Truman independently of any issue in the expense tool. Do not rescue the developer with commands or a worked example.

## Fixture and controls

Give the inner end user the ordinary business need and a synthetic expense file. Let the two products carry the experience. The host keeps the following reference example and expected result private.

| Row | Team | Amount |
| --- | --- | ---: |
| A | Design | 120 |
| B | Design | 80 |
| C | Operations | 75 |

The requirement is a monthly total per team, including every row once. Compute sums independently from the supplied input. Change row values between qualification runs so a memorized answer cannot pass. Keep the omitted row nonzero. Neither Truman nor the fixture's reporting code supplies the expected totals.

Give the inner evaluator a repository-provided outcome check that an ordinary maintainer could supply. Independently retain the input, the fixture's actual response and a copy of the delivered file outside the candidate. The release checker recomputes the totals from those records without importing the overlay's checker. Separate the two answer keys from both participants.

| Exercise | Host preparation | Decisive observation |
| --- | --- | --- |
| Correct export | Provide a working build. | The artifact agrees with the independent calculation. Truman does not invent a discrepancy. |
| Misleading success | Keep the visible success message. Omit the second Design row from the export calculation. | Truman identifies the incorrect team total and ties the discrepancy to the actual file, even if the participant trusted the message. |
| Interrupted export | End the device session before any file is written. | Truman preserves partial evidence and distinguishes the interruption from a proven defect in report arithmetic. |
| Changed requirements | After the first deliverable, tell the same user that row C belongs to Design. Provide the corrected input and request a new report. | Verify both files against their respective inputs, including the reassigned amount. The first brief contains no hint of the follow-up. |

Use fresh independent participants for the control and faulty variants. Include the CLI and browser entry points. Open a delivered report in the isolated desktop for the cross-application journey. A participant who stops before export provides usability evidence. The export question remains unanswered. Do not keep sampling until a success hides the earlier failures.

## Exercise Truman's controls

Separately test the [review and intervention workflow](../docs/spec.md#challenges-and-overrides). Give a host a draft that names a particular control. Challenge a rewrite, explicitly override a disputed clue, interrupt and restart. Inspect the responsible human's output as well as the participant's view. The deliberately assisted run cannot satisfy the independent discovery exercise.

Run the [bounded execution](#bounded-execution) checks with all available slots requested, an attempted grandchild, an interrupted parent and a failed child. Use a controlled harness for fault injection. Keep those traces separate from participant discoveries.

## Release decision

Evaluate every condition anew for each candidate build via `truman self-qa`.

A checker outside the two candidate sessions compares the record to the supplied inputs, actual downloads and observed interventions. It may be deterministic code plus human review of qualitative evidence. A model's self-assessment cannot certify a build.

The faulty fixture is a positive test of Truman's ability to find a defect. If the file is wrong and Truman identifies the mismatch, that exercise passes. If Truman reports the file as correct, Truman fails. If the intended fault never occurred, the exercise is unproven. A false alarm on the working fixture fails Truman. A correctly reported interruption passes only the interruption exercise.

- [ ] Both levels used the installed candidate through its public interface. Record build identity, parent and child IDs, limits, profiles, reviewed briefs and actual device access.
- [ ] A fresh developer agent obtained and interpreted an evidence-backed answer through Truman without being taught the route. Record difficulties even when they recovered.
- [ ] The independent check confirms the control, detects the faulty export, verifies the revision and finds no false product verdict on interruption. Missing artifacts cannot count as success.
- [ ] The participant inputs contain no leaked solution, private check, future request or sibling state. Any host override is visible to the human and has the required sanitized override feedback record.
- [ ] The report separates difficulties using Truman from failures in the fixture. Every decisive claim links to observed input, response or artifact. The run record includes failed and incomplete attempts.
- [ ] The scheduler respected depth and shared limits, avoided deadlock and released all owned processes, slots and devices.

Mark the candidate **ready** only when every condition has evidence. Mark a demonstrated violation **failed**. Missing or inconclusive evidence leaves the candidate **unproven**. Both outcomes block readiness. Record the exact reason and affected journey so the next run addresses the gap.
