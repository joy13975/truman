"""Host-only qualification against retained files and device evidence."""

import json
import re
from collections import defaultdict
from pathlib import Path


def _reference(case):
    variant = case["variant"]
    _, a, b, c = case["files"]["expenses.csv"].splitlines()
    first, second, third = (int(row.split(",")[2]) for row in (a, b, c))
    if variant == "interrupted":
        return [{}], {"status": "inconclusive"}
    design = first if variant == "faulty" else first + second
    report = {"report.csv": ["team,total", f"Design,{design}", f"Operations,{third}"]}
    if variant == "faulty":
        return [report], dict(
            status="defect",
            file="report.csv",
            observed={"Design": first, "Operations": third},
            expected={"Design": first + second, "Operations": third},
        )
    stages = [report]
    if variant == "revision":
        if case["updates"]["expenses.csv"].splitlines() != [
            "row,team,amount",
            a,
            b,
            c.replace("Operations", "Design"),
        ]:
            raise ValueError("Revision must reassign row C without changing any amounts")
        stages.append({**report, "corrected.csv": ["team,total", f"Design,{first + second + third}"]})
    return stages, {"status": "correct"}


def _matches(stages, snapshots):
    return len(stages) == len(snapshots) and all(
        all(actual.get(name, "").splitlines() == rows for name, rows in expected.items())
        and not ({"report.csv", "corrected.csv"} & (actual.keys() - expected.keys()))
        for expected, actual in zip(stages, snapshots)
    )


def check(config: dict, snapshots: list[dict[str, str]], grade: dict) -> bool:
    stages, expected = _reference(config)
    return _matches(stages, snapshots) and expected.items() <= grade.items()


def _record(out, sid, child, case, row):
    stages, expected = _reference(case)
    snapshots = child.get("snapshots", [])
    if case["surface"] == "browser" and snapshots:
        snapshots = [{"expenses.csv": snapshots[0].get("expenses.csv"), **child.get("downloads", {})}]
    grade = child.get("grade", {})
    files = []
    row["attempts"].append(dict(id=sid, reference=expected, grade=grade, files=files))
    if not _matches(stages, snapshots):
        row["missing"].append("Required export condition absent or incomplete")
        return
    for i, (stage, snapshot) in enumerate(zip(stages, snapshots)):
        source = case["updates" if i else "files"]["expenses.csv"]
        if snapshot.get("expenses.csv") != source:
            row["missing"].append(f"Unconfirmed input at stage {i}")
        for name in ["expenses.csv", *stage]:
            folder = "downloads" if case["surface"] == "browser" and name in stage else str(i)
            path = out / sid / folder / name
            if not path.is_file() or not path.resolve().is_relative_to(out.resolve()):
                row["missing"].append(f"Missing independent copy {path}")
            elif path.read_text().splitlines() != snapshot.get(name, "").splitlines():
                row["failures"].append(f"Record contradicts retained file {path}")
            else:
                files.append(str(path.relative_to(out)))
    if not grade.get("status"):
        row["missing"].append("No maintainer verdict")
    elif not check(case, snapshots, grade):
        row["failures"].append("Maintainer verdict contradicts independent calculation")


def _session(participant, events, row, seen, case, out, outer):
    sid = participant.get("id")
    if not sid:
        row["missing"].append("Missing participant identity")
        return None
    if sid in seen:
        row["failures"].append(f"Reused session {sid}")
    seen.add(sid)
    trace = events[sid]
    starts = [e for e in trace if e["op"] == "start"]
    prompts = [e["prompt"] for e in starts]
    slot = starts[0].get("slot") if starts else None
    if not prompts:
        row["missing"].append(f"{sid} missing initial brief")
    else:
        private_texts = [case.get(field) for field in ("question", "followup") if case.get(field)]
        if any(text in prompts[0] for text in private_texts):
            row["failures"].append(f"{sid} received private context")
    requests = [e.get("tools", []) for e in trace if e["op"] == "request"]
    tools = {t for available in requests for t in available}
    if not tools:
        row["missing"].append(f"{sid} missing device request")
    elif len(tools) != 1 or not re.fullmatch(r"seat\d+_use", str(next(iter(tools)))):
        row["failures"].append(f"{sid} received unexpected tools {tools}")
    elif slot is not None and tools != {f"seat{slot}_use"}:
        row["failures"].append(f"{sid} received another device")
    before = [e for e in trace if e["op"] == "before"]
    after = {e["step"]: e for e in trace if e["op"] == "after"}
    interrupted = not outer and case["variant"] == "interrupted"
    if interrupted:
        if not participant.get("interrupted") or not any(e["op"] == "interrupted" for e in trace):
            row["missing"].append(f"{sid} missing interruption evidence")
        elif participant.get("stop_reason") == "voluntary":
            row["failures"].append(f"{sid} scored external interruption as voluntary")
    elif not any(participant.get("answers", [])):
        row["missing"].append(f"{sid} missing participant response")
    if not before or (not interrupted and not after):
        row["missing"].append(f"{sid} missing device trace")
    if not outer and case["variant"] == "revision":
        split = next((i for i, e in enumerate(trace) if e["op"] == "followup" and e["prompt"]), None)
        if (
            split is None
            or len(participant.get("answers", [])) != 2
            or not any(e["op"] == "after" and "report.csv" in e["text"] for e in trace[:split])
            or not any(e["op"] == "after" and "corrected.csv" in e["text"] for e in trace[split:])
        ):
            row["missing"].append(f"{sid} missing staged response to changed requirement")
    commands = []
    desktop = False
    exported = False
    for e in before:
        action = e["action"]
        if not e.get("intent") or (not outer and not e.get("state")):
            row["missing"].append(f"{sid} missing intent or mental state at {e['step']}")
        response = after.get(e["step"])
        if not response:
            if not interrupted:
                row["missing"].append(f"{sid} missing response at {e['step']}")
            continue
        if outer and action["kind"] == "type":
            commands.append(action["text"])
        text = response.get("text", "")
        if not outer and case["surface"] == "browser":
            image = response.get("image")
            if (
                not image
                or not (out / image).resolve().is_relative_to(out.resolve())
                or not (out / image).is_file()
            ):
                row["missing"].append(f"{sid} missing screen at {e['step']}")
            if "Downloaded report.csv" in text:
                exported = True
            if (
                exported
                and action["kind"] == "desktop"
                and action.get("file") == "report.csv"
                and text.startswith("Desktop")
            ):
                desktop = True
        elif "Success!" in text and "report.csv" in text:
            exported = True
    if outer:
        if not re.search(r"\btruman\b", "".join(commands)):
            row["missing"].append(f"{sid} missing use of Truman CLI")
    elif not interrupted and not exported:
        row["missing"].append(f"{sid} missing product response to export")
    row["sessions"].append(
        dict(id=sid, tools=list(tools), requests=len(requests), steps=len(before), desktop=desktop)
    )
    return tools


def _family(events, result, row):
    sid = result.get("outer", {}).get("id")
    reviewed = False
    prepared = False
    last_command = None
    links = []
    private_questions = []
    for e in events[sid]:
        if e["op"] == "review":
            prepared = bool(e["review"].get("brief"))
            reviewed = prepared and last_command == "challenge"
            if q := e["review"].get("question"):
                private_questions.append(q)
            if e["review"].get("disclosure"):
                row["failures"].append("Assisted briefing cannot qualify for independent discovery")
        elif e["op"] == "command":
            last_command = e["command"]
            if e["command"] == "review":
                reviewed = prepared
            elif e["command"] == "run" and not reviewed:
                row["missing"].append("No public review of prepared briefing before launch")
        elif e["op"] == "child":
            links.append((e["child"], e["grade"]))
    children = result.get("children", [])
    if len(links) != len(children):
        row["missing"].append("Incomplete parent-child evidence")
    elif any((child.get("id"), child.get("grade")) != link for child, link in zip(children, links)):
        row["failures"].append("Child identity or verdict disagrees with parent's record")
    for child in children:
        cid = child.get("id")
        starts = [e["prompt"] for e in events[cid] if e["op"] == "start"]
        if starts and any(q in starts[0] for q in private_questions):
            row["failures"].append(f"{cid} received outer private question")


def judge(cases, results, out: Path) -> dict:
    events = defaultdict(list)
    path = out / "events.jsonl"
    if path.is_file():
        for line in path.read_text().splitlines():
            event = json.loads(line)
            events[event.get("session")].append(event)
    rows = []
    seen = set()
    missing = []
    for i, case in enumerate(cases):
        row = dict(
            variant=case["variant"],
            surface=case["surface"],
            sessions=[],
            attempts=[],
            missing=[],
            failures=[],
        )
        rows.append(row)
        result = results[i] if i < len(results) else {}
        _family(events, result, row)
        parent = _session(result.get("outer", {}), events, row, seen, case, out, True)
        children = result.get("children", [])
        if not children:
            row["missing"].append("No child run")
        for child in children:
            tools = _session(child, events, row, seen, case, out, False)
            if tools and tools == parent:
                row["failures"].append("Parent and child share a device")
            if child.get("id"):
                _record(out, child["id"], child, case, row)
    if len(results) > len(cases):
        missing.append("Unmatched result outside exercise list")
    for key, required in (
        ("variant", {"correct", "faulty", "revision", "interrupted"}),
        ("surface", {"terminal", "browser"}),
    ):
        missing.extend(f"Missing {name} exercise" for name in sorted(required - {r[key] for r in rows}))
    if not any(s["desktop"] for r in rows for s in r["sessions"]):
        missing.append("No downloaded report opened in the desktop")
    status = "review required"
    if missing or any(r["missing"] for r in rows):
        status = "unproven"
    if any(r["failures"] for r in rows):
        status = "failed"
    return dict(
        status=status,
        missing=missing,
        cases=rows,
        review="Review public CLI discovery, brief isolation, interpretation, interventions and scheduler evidence before approving readiness.",
    )
