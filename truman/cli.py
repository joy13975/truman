"""Public client shared by the host and the scoped terminal installation."""

import argparse
import fnmatch
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path


RUN_LIMITS = dict(timeout=420, calls=64, attempts=3)
FEEDBACK_LIMITS = dict(timeout=1200, calls=96, attempts=3)
SELF_LIMITS = dict(timeout=1200, calls=200, attempts=2)
MODES = ("qa", "feedback")
_LIMIT_FLAGS = (
    ("timeout", "Wall-clock timeout in seconds"),
    ("calls", "Max inference calls for the run chain"),
)


def limits_for(review, participants):
    if review.get("mode") != "feedback":
        return dict(RUN_LIMITS)
    return dict(FEEDBACK_LIMITS, calls=FEEDBACK_LIMITS["calls"] * participants)


def access(review):
    match review["surface"]:
        case "terminal":
            return (
                "terminal, installed commands and file diagnostics"
                if review["participant"] == "human"
                else "terminal, isolated developer shell"
            )
        case "browser":
            mode = "same origin only" if review.get("url") else "offline"
            extras = []
            if review.get("accessibility"):
                extras.append("accessibility tree enabled")
            if review.get("audio"):
                extras.append("isolated audio enabled")
            suffix = ", " + ", ".join(extras) if extras else ""
            return f"browser and desktop apps (editor, viewer), {mode}{suffix}"
        case "desktop":
            return "desktop apps (editor, viewer), offline (Linux Xvfb emulation)"
        case "ios":
            ios = review.get("ios") or {}
            target = ios.get("target", "simulator")
            extra = ", accessibility tree enabled" if review.get("accessibility") else ""
            if target == "device":
                return f"physical iOS device ({ios.get('udid', 'unspecified')}), shares device network{extra}"
            dev = ios.get("device_type", "iPhone 17 Pro")
            return f"native iOS Simulator ({dev}, headless AXe, shares host network){extra}"
    raise ValueError("Unsupported surface")


def parser():
    app = argparse.ArgumentParser(description="Explore software through independent user sessions.")
    commands = app.add_subparsers(dest="command", required=True)

    def scenario(name, summary):
        cmd = commands.add_parser(name, help=summary, description=summary)
        cmd.add_argument(
            "scenario", nargs="?", default="expenses", help="scenario name (default expenses)"
        )
        return cmd

    prepare = scenario(
        "prepare", "Describe a private question, audience and situation for independent review."
    )
    prepare.add_argument("--surface", choices=("terminal", "browser", "desktop", "ios"))
    prepare.add_argument("--url", help="Target URL for browser surface")
    prepare.add_argument("--touch", action="store_true", help="Enable touch viewport and touch events")
    prepare.add_argument("--audio", action="store_true", help="Enable isolated browser audio capture")
    prepare.add_argument("--accessibility", action="store_true", help="Enable accessibility tree snapshot action")
    prepare.add_argument("--file", help="Starting workspace file for desktop surface")
    prepare.add_argument("--app", help="Path to iOS .app bundle for ios surface")
    prepare.add_argument("--bundle-id", help="iOS app bundle identifier (default from Info.plist)")
    prepare.add_argument("--ios-device", help="iOS Simulator device type (default iPhone 17 Pro)")
    prepare.add_argument("--ios-runtime", help="iOS Simulator runtime (default newest installed iOS)")
    prepare.add_argument("--base-udid", help="Shutdown Simulator UDID to APFS-clone for faster boot")
    prepare.add_argument("--udid", help="Explicit physical iOS device UDID (opt-in Tier 2)")
    prepare.add_argument("--launch-arg", action="append", help="Repeatable launch argument for iOS app")
    prepare.add_argument("--appearance", choices=("light", "dark"), help="iOS Simulator appearance")
    prepare.add_argument("--record-video", action="store_true", help="Record H.264 video of iOS Simulator run")
    prepare.add_argument("--conditions", help="Prepared starting conditions description")
    prepare.add_argument("--participant", choices=("human", "agent"))
    prepare.add_argument("--question", help="Private investigation, including what you want to find out")
    prepare.add_argument("--situation", help="Draft of the user's ordinary need")
    prepare.add_argument("--audience", help="Intended users, preferences, experience and constraints")
    prepare.add_argument(
        "--mode",
        choices=MODES,
        help="qa checks intended behavior; feedback looks past it from one simulated person's need (default qa)",
    )
    prepare.add_argument("--profile", help="Reuse a saved profile by name")
    prepare.add_argument("--profile-name", help="Save or version the generated human profile under this name")
    prepare.add_argument("--need", help="Feedback: what this person wants from life, never a product feature")
    prepare.add_argument("--alternative", help="Feedback: what this person does about that need today")
    prepare.add_argument("--needs", type=int, dest="need_count", help="Feedback: draft this many different needs")
    prepare.add_argument("--intent", help="Feedback: what the product promises today (private)")
    prepare.add_argument("--non-goals", help="Feedback: what the product deliberately leaves out (private)")
    prepare.add_argument("--interview", action="store_true", help="Ask for missing audience details")
    review = scenario(
        "review", "Show the proposed briefing, explanations and access without starting a session."
    )
    review.add_argument("--participants", type=int, default=1)
    review.add_argument("--slots", type=int, default=None)
    challenge = scenario("challenge", "Ask for reconsideration of a rewrite.")
    challenge.add_argument("--evidence", required=True)
    override = scenario("override", "Replace a briefing with disclosed assistance.")
    override.add_argument("--brief", required=True)
    override.add_argument("--reason", required=True)
    override.add_argument("--actor", default="host")
    run = scenario("run", "Accept the reviewed briefing and collect fresh evidence.")
    run.add_argument("--participants", type=int, default=1)
    run.add_argument("--slots", type=int, default=None)
    run.add_argument("--max-cost", type=float, default=None, help="Optional USD spend ceiling for root chain")
    for cmd in (review, run):
        for flag, help_text in _LIMIT_FLAGS:
            cmd.add_argument(f"--{flag}", type=int, default=None, help=help_text)
    for name, summary in [
        ("restart", "Start a fresh attempt linked to an earlier run."),
        ("replay", "Reproduce a recorded action sequence without testing discovery."),
    ]:
        cmd = commands.add_parser(name, help=summary)
        cmd.add_argument("run_id")
        if name == "replay":
            cmd.add_argument("--session", help="Participant ID (default first participant)")
    select = commands.add_parser("select", help="Match changed paths against scenario patterns.")
    select.add_argument("paths", nargs="*", help="Paths, default git diff HEAD")
    models = commands.add_parser(
        "models", help="Inspect live model capabilities and optional AA cost-frontier candidates."
    )
    models.add_argument("--benchmarks", help="Path to AA benchmark JSON (or set TRUMAN_AA_BENCHMARKS)")
    models.add_argument("--visual", action="store_true", help="Require image input capability")
    models.add_argument("--effort", default="medium")
    models.add_argument("--min-score", type=float, default=30.0)
    models.add_argument("--aa-version", help="Filter to one Artificial Analysis Intelligence Index version")
    rep = commands.add_parser("report", help="Print an agent-ready digest of a completed or interrupted run.")
    rep.add_argument("run_id", nargs="?", help="Run ID (default latest run in .truman/runs)")
    fb = commands.add_parser("feedback", help="Turn finished feedback runs into qualified hypotheses.")
    fb.add_argument("run_ids", nargs="+", help="Run IDs to read together")
    commands.add_parser("install-skills", help="Symlink Truman's portable skill into installed agent harnesses.")
    commands.add_parser("self-qa", help="Qualify Truman through a bounded exercise.")
    return app


def client(path, args):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(path))
        sock.sendall(json.dumps(vars(args)).encode() + b"\n")
        with sock.makefile("r") as stream:
            reply = json.loads(stream.readline())
    if reply.get("error"):
        raise RuntimeError(reply["error"])
    print(reply["text"])


def show(value):
    print(json.dumps(value, indent=2, ensure_ascii=False))


def save(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_suffix("." + uuid.uuid4().hex)
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    temp.replace(path)


def load(path):
    return json.loads(path.read_text())


def name(value):
    if not value or value in {".", ".."} or Path(value).name != value:
        raise ValueError("Use a simple scenario name or run ID")
    return value


def select(paths):
    if not paths:
        paths = subprocess.check_output(["git", "diff", "--name-only", "-z", "HEAD"], text=True).split(
            "\0"
        )[:-1]
    return [
        file.stem
        for file in sorted(Path(".qa").glob("*.json"))
        if any(
            fnmatch.fnmatch(path, pattern)
            for pattern in load(file).get("paths", [])
            for path in paths
        )
    ]


def skill_path():
    root = Path(__file__).resolve().parents[1]
    candidate = root / "skill" / "SKILL.md"
    return candidate if candidate.is_file() else root / "SKILL.md"


def checksum():
    package = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for path in [skill_path(), *sorted(package.glob("*.py"))]:
        digest.update(path.name.encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def install_skills():
    source = skill_path().parent.resolve()
    if not (source / "SKILL.md").is_file() or source.name != "skill":
        raise ValueError(f"Skill directory not found at {source}")
    home = Path.home()
    targets = [
        home / ".claude" / "skills",
        home / ".codex" / "skills",
        home / ".agents" / "skills",
        home / ".config" / "opencode" / "skills",
    ]
    installed = []
    for base in targets:
        if not base.is_dir():
            continue
        link = base / "truman"
        if link.is_symlink() or link.exists():
            if link.is_symlink() and link.resolve() == source:
                installed.append(str(link))
                continue
            raise ValueError(f"Refusing to overwrite existing path {link}")
        link.symlink_to(source)
        installed.append(str(link))
    return {"source": str(source), "installed": installed}


def build_report_digest(runs_dir: Path, run_id: str | None = None) -> dict:
    if run_id:
        folder = runs_dir / name(run_id)
    else:
        candidates = [p for p in runs_dir.iterdir() if p.is_dir() and (p / "report.json").is_file()] if runs_dir.is_dir() else []
        if not candidates:
            raise ValueError("No runs found under .truman/runs")
        folder = max(candidates, key=lambda p: (p / "report.json").stat().st_mtime)
    if not (folder / "report.json").is_file():
        raise ValueError(f"Run report not found in {folder}")
    report = load(folder / "report.json")
    events_path = folder / "events.jsonl"
    by_session = {}
    events_count = 0
    if events_path.is_file():
        for line in events_path.read_text().splitlines():
            if not line.strip():
                continue
            ev = json.loads(line)
            events_count += 1
            sid = ev.get("session")
            if sid:
                by_session.setdefault(sid, []).append(ev)
    folder_resolved = folder.resolve()
    sessions = []
    for p in report.get("results", []):
        sid = p.get("id")
        trace = by_session.get(sid, [])
        completed = [e for e in trace if e.get("op") == "after"]
        completed_steps = {e.get("step") for e in completed}

        def evidence(rel):
            path = (folder / rel).resolve()
            return str(path) if path.is_relative_to(folder_resolved) and path.is_file() else None

        screens = [path for e in completed if e.get("image") and (path := evidence(e["image"]))]
        media = []
        for e in completed:
            for item in e.get("media") or []:
                if item.get("path") and (path := evidence(item["path"])):
                    media.append(dict(item, path=path))
            meta = e.get("meta") or {}
            if meta.get("source_video") and (path := evidence(meta["source_video"])):
                media.append(dict(kind="video", label="source-video", clip_id=meta.get("clip_id"), path=path))
        actions = [
            {
                "step": e.get("step"),
                "kind": (e.get("action") or {}).get("kind"),
                "intent": e.get("intent"),
                "state_delta": e.get("state_delta"),
            }
            for e in trace
            if e.get("op") == "before" and e.get("step") in completed_steps
        ]
        sessions.append(
            {
                "id": sid,
                "stop_reason": p.get("stop_reason"),
                "interrupted": p.get("interrupted", False),
                "answers": p.get("answers", []),
                "interview": p.get("interview", ""),
                "final_state": p.get("final_state"),
                "action_count": len(actions),
                "actions": actions,
                "screenshots": screens,
                **({"media": media} if media else {}),
                "artifacts": sorted(
                    {k for snap in p.get("snapshots", []) for k in snap.keys()} | set((p.get("downloads") or {}).keys())
                ),
                **({"error": p["error"]} if p.get("error") else {}),
            }
        )
    digest = {}
    for k in (
        "disclosure",
        "override_disclosure",
        "isolation_disclosures",
        "qualification",
        "id",
        "status",
        "scenario",
        "mode",
        "previous",
        "root_id",
        "attempt",
        "build",
        "elapsed_s",
        "resources",
        "inference",
        "timing",
        "checks",
        "cases",
        "missing",
        "review",
        "error",
    ):
        if k in report:
            digest[k] = report[k]
    if sessions:
        for session, user in zip(sessions, (report.get("qualification") or {}).get("simulated_users", []), strict=False):
            session["simulated_user"] = {k: user[k] for k in ("profile", "scenario", "need", "alternative")}
        digest["sessions"] = sessions
    host_override = bool(report.get("disclosure") or report.get("override_disclosure"))
    unisolated = bool(report.get("isolation_disclosures"))
    no_actions = not sessions or any(s["action_count"] == 0 for s in sessions) or events_count == 0
    mode = report.get("mode", "unknown")
    status = report.get("status", "inconclusive")
    allows_unaided_discovery = (
        mode in ("exploratory", "targeted", "library")
        and status == "completed"
        and not host_override
        and not unisolated
        and not no_actions
        and all(not s.get("interrupted") for s in sessions)
    )
    session_summary = (
        ", ".join(
            f"{s['id'] or 'unassigned'}:{s.get('stop_reason') or 'unknown'}({s['action_count']}a)"
            for s in sessions
        )
        or "none"
    )
    flags = [
        flag
        for flag, active in (
            ("HOST_OVERRIDE", host_override),
            ("UNISOLATED", unisolated),
            ("NO_ACTIONS", no_actions),
        )
        if active
    ]
    run_key = report.get("id", folder.name)
    digest["provenance"] = {
        "run_id": run_key,
        "scenario": report.get("scenario"),
        "mode": mode,
        "status": status,
        "participants": len(sessions),
        "sessions": [
            {
                "id": s["id"],
                "stop_reason": s.get("stop_reason"),
                "action_count": s["action_count"],
                "interrupted": s.get("interrupted", False),
            }
            for s in sessions
        ],
        "events_recorded": events_count,
        "host_override": host_override,
        "unisolated": unisolated,
        "allows_unaided_discovery": allows_unaided_discovery,
        "citation": (
            f"truman:{run_key} | mode={mode} | status={status} "
            f"| sessions={session_summary} | flags={','.join(flags) if flags else 'clean'}"
        ),
    }
    digest["evidence_dir"] = str(folder_resolved)
    return digest


def image_checksum():
    from truman.broker import image_name

    return subprocess.check_output(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--pull",
            "never",
            "--entrypoint",
            "python",
            image_name(),
            "-c",
            "from truman.cli import checksum; print(checksum())",
        ],
        text=True,
    ).strip()


def build():
    local = checksum()
    if image_checksum() != local:
        raise ValueError("Stale Truman build. Rebuild the image from the installed checkout.")
    return local


def _summarize_usage(usage_events):
    def bucket(items):
        costs = [e["cost"] for e in items if e.get("cost") is not None]
        return dict(
            requests=len(items),
            models=sorted({e["served"] for e in items if e.get("served")}),
            known_tokens=sum((e.get("usage") or {}).get("total_tokens", 0) for e in items),
            unknown_cost_requests=sum(e.get("cost") is None for e in items),
            known_cost=sum(costs) if costs else None,
        )

    summary = bucket(usage_events)
    roles = sorted({e.get("role", "participant") for e in usage_events})
    summary["by_role"] = {
        role: bucket([e for e in usage_events if e.get("role", "participant") == role]) for role in roles
    }
    return summary


def _summarize_timing(events):
    modeled_user_ms = 0
    app_response_ms = 0
    intentional_wait_ms = 0
    inference_ms = 0
    transport_ms = 0
    distortions = set()
    emulation_limits = set()
    for e in events:
        if e.get("op") == "after":
            phys = e.get("physical") or {}
            modeled_user_ms += phys.get("modeled_user_ms", 0)
            app_response_ms += phys.get("app_response_ms", 0)
            intentional_wait_ms += phys.get("intentional_wait_ms", 0)
            if phys.get("clock_distortion"):
                distortions.add(phys["clock_distortion"])
            if phys.get("emulation_limit"):
                emulation_limits.add(phys["emulation_limit"])
        elif e.get("op") == "inference_timing":
            inference_ms += e.get("inference_ms", 0)
            transport_ms += e.get("transport_ms", 0)
    return dict(
        modeled_user_ms=modeled_user_ms,
        app_response_ms=app_response_ms,
        intentional_wait_ms=intentional_wait_ms,
        inference_ms=inference_ms,
        transport_ms=transport_ms,
        clock_distortions=sorted(distortions),
        emulation_limits=sorted(emulation_limits),
    )


def _dry_run_view(review, participants=1, slots=4, limits=None):
    view = {}
    for k in (
        "disclosure",
        "override_disclosure",
        "mode",
        "brief",
        "model_profile",
        "profile_version",
        "needs",
        "need_source",
        "rewrites",
        "surface",
        "participant",
        "override_feedback",
        "history",
    ):
        if k in review:
            view[k] = review[k]
    view.update(
        participants=participants,
        slots=slots,
        limits=dict(limits or limits_for(review, participants)),
        access=access(review),
        private={
            k: review[k]
            for k in ("question", "followup", "questions", "conditions", "intent", "non_goals")
            if k in review
        },
    )
    if review.get("check"):
        view["private"]["has_check"] = True
    return view


def _chain_usage(runs_dir: Path, run_id: str) -> dict:
    total_calls = 0
    total_elapsed = 0.0
    total_cost = 0.0
    any_cost = False
    attempts = 0
    root_id = run_id
    limits = None
    seen = set()
    cur = run_id
    while cur and cur not in seen:
        seen.add(cur)
        folder = runs_dir / name(cur)
        rep = load(folder / "report.json")
        job = load(folder / "job.json")
        attempts += 1
        total_calls += (rep.get("resources") or {}).get("calls", 0)
        total_elapsed += rep.get("elapsed_s", 0.0)
        kc = (rep.get("inference") or {}).get("known_cost")
        if kc is not None:
            total_cost += kc
            any_cost = True
        root_id = rep.get("root_id", cur)
        if not rep.get("previous"):
            limits = job.get("root_limits") or {
                "timeout": job.get("timeout", RUN_LIMITS["timeout"]),
                "calls": job.get("calls", RUN_LIMITS["calls"]),
                "attempts": job.get("attempts", RUN_LIMITS["attempts"]),
                "max_cost": job.get("max_cost"),
            }
            break
        cur = rep.get("previous")
    return dict(
        root_id=root_id,
        attempts=attempts,
        calls=total_calls,
        elapsed_s=total_elapsed,
        known_cost=total_cost if any_cost else None,
        limits=limits or dict(RUN_LIMITS, max_cost=None),
    )


def _asker(prep_usage):
    from truman import broker

    def ask(prompt):
        prep_out = Path(".truman/preparation") / uuid.uuid4().hex
        res = broker.invoke({"op": "ask", "prompt": prompt}, prep_out)
        events_file = prep_out / "events.jsonl"
        if events_file.is_file():
            for line in events_file.read_text().splitlines():
                ev = json.loads(line)
                if ev.get("op") == "usage":
                    ev["role"] = "review"
                    prep_usage.append(ev)
        return res

    return ask


def reviewed(args, scenario):
    from truman import prepare

    overlay = Path(".qa") / (name(scenario) + ".json")
    saved = Path(".truman/reviews") / (scenario + ".json")
    profiles = Path(".truman/profiles")
    prep_usage = []
    ask = _asker(prep_usage)
    if args.command == "prepare":
        print(prepare.PRINCIPLES, file=sys.stderr)
        source = load(overlay) if overlay.exists() else {}
        draft = dict(source)
        for key in (
            "surface", "url", "file", "conditions", "participant", "question", "audience", "situation",
            "mode", "profile", "need", "alternative", "need_count", "intent", "non_goals",
        ):
            if getattr(args, key, None):
                draft[key] = getattr(args, key)
        if getattr(args, "profile", None) and prepare.load_profile(args.profile, profiles) is None:
            raise ValueError(f"No saved profile named {args.profile} in {profiles}")
        for flag in ("touch", "audio", "accessibility"):
            if getattr(args, flag, False):
                draft[flag] = True

        def prompt_or_fail(flag, label):
            if not sys.stdin.isatty():
                raise ValueError(f"Missing required {flag} (non-interactive stdin)")
            return input(label).strip()

        if not draft.get("surface"):
            draft["surface"] = prompt_or_fail("--surface", "Surface (terminal/browser/desktop/ios) ")
        if draft["surface"] not in ("terminal", "browser", "desktop", "ios"):
            raise ValueError("Expected terminal, browser, desktop or ios")
        if draft.get("audio") and draft["surface"] != "browser":
            raise ValueError("Sound is captured on the browser surface only. Omit --audio.")
        if draft["surface"] == "browser" and not (draft.get("files") or draft.get("url")):
            draft["url"] = prompt_or_fail("--url", "Target URL ")
        if draft["surface"] == "ios":
            ios = dict(draft.get("ios") or {})
            if getattr(args, "app", None):
                ios["app"] = str(Path(args.app).expanduser().resolve())
            elif ios.get("app"):
                ios["app"] = str(Path(ios["app"]).expanduser().resolve())
            if getattr(args, "bundle_id", None):
                ios["bundle_id"] = args.bundle_id
            if getattr(args, "ios_device", None):
                ios["device_type"] = args.ios_device
            if getattr(args, "ios_runtime", None):
                ios["runtime"] = args.ios_runtime
            if getattr(args, "base_udid", None):
                ios["base_udid"] = args.base_udid
            if getattr(args, "udid", None):
                ios["target"] = "device"
                ios["udid"] = args.udid
            if getattr(args, "launch_arg", None):
                ios["launch_args"] = list(args.launch_arg)
            if getattr(args, "appearance", None):
                ios["appearance"] = args.appearance
            if getattr(args, "record_video", False):
                ios["record_video"] = True
            if not ios.get("app") and not ios.get("bundle_id"):
                raise ValueError("iOS surface requires --app PATH or --bundle-id ID")
            draft["ios"] = ios
        for field in ("question", "situation", *(["intent"] if draft.get("mode") == "feedback" else [])):
            if not draft.get(field):
                draft[field] = prompt_or_fail(f"--{field}", f"{field.capitalize()} ")
        needs_interview = draft.get("participant", "human") == "human" and (
            args.interview or (not draft.get("audience") and not draft.get("profile"))
        )
        if needs_interview:
            if not sys.stdin.isatty():
                raise ValueError("Missing required --audience (cannot run interactive interview on non-TTY stdin)")
            draft = prepare.interview(draft, force=bool(args.interview))
        review = prepare.prepare(draft, ask, profile_store=profiles)
        if getattr(args, "profile_name", None) and review.get("model_profile"):
            needs = review.get("needs") or [None]
            if len(needs) > 1:
                raise ValueError("A saved profile holds one need. Prepare with --needs 1 to save this person.")
            saved_profile = prepare.save_profile(
                args.profile_name, review["model_profile"], review.get("audience"), profiles, need=needs[0]
            )
            review["profile_version"] = {
                "name": saved_profile["name"],
                "version": saved_profile["version"],
            }
        review["prep_usage"] = prep_usage
    else:
        if not saved.is_file():
            raise ValueError(f"Run truman prepare {scenario} first")
        record = load(saved)
        source = record["source"]
        if (load(overlay) if overlay.exists() else {}) != source:
            raise ValueError(f"Scenario changed. Run truman prepare {scenario} again.")
        review = record["review"]
        if args.command == "challenge":
            print(prepare.PRINCIPLES, file=sys.stderr)
            review = prepare.challenge(review, args.evidence, ask)
            review["prep_usage"] = [*(review.get("prep_usage") or []), *prep_usage]
        elif args.command == "override":
            review = prepare.override(
                review, args.brief, args.reason, Path(__file__).resolve().parents[1], args.actor
            )
        else:
            return review
    save(saved, dict(source=source, review=review))
    return review


def _override_runs(scenario):
    saved = Path(".truman/reviews") / (scenario + ".json")
    if not saved.is_file():
        return []
    return list(load(saved).get("affected_runs", []))


def _record_override_run(scenario, run_id):
    saved = Path(".truman/reviews") / (scenario + ".json")
    if not saved.is_file():
        return
    record = load(saved)
    runs = record.setdefault("affected_runs", [])
    if run_id not in runs:
        runs.append(run_id)
        save(saved, record)


def execute(job, out, report, checker, prep_usage=None):
    from truman import broker

    save(out / "job.json", job)
    save(out / "report.json", report)
    started = time.monotonic()
    try:
        results = broker.invoke(job, out)
        events = []
        if (out / "events.jsonl").exists():
            events = [json.loads(line) for line in (out / "events.jsonl").read_text().splitlines()]
            res_ev = next((e for e in events if e["op"] == "resources"), None)
            if res_ev:
                report["resources"] = res_ev
            usage = [*(prep_usage or []), *(e for e in events if e["op"] == "usage")]
            report["inference"] = _summarize_usage(usage)
            report["timing"] = _summarize_timing(events)
        save(out / "results.json", results)
        if job["op"] == "self":
            from truman.release import judge

            report.update(judge(job["cases"], results, out))
        else:
            report["results"] = results
            if checker:
                grades = []
                for participant in results:
                    if participant.get("interrupted"):
                        grades.append(dict(status="inconclusive", reason="External interruption"))
                        continue
                    raw = subprocess.check_output(checker, input=json.dumps(participant), text=True)
                    grades.append(json.loads(raw))
                report["checks"] = grades
            report["status"] = "unproven" if any(r.get("interrupted") for r in results) else "completed"
    except RuntimeError as exc:
        report.update(status="unproven", error=str(exc))
        raise
    except KeyboardInterrupt:
        report["status"] = "interrupted"
        raise
    finally:
        report["elapsed_s"] = round(time.monotonic() - started, 3)
        save(out / "report.json", report)
    show(report)
    if report["status"] in ("failed", "unproven"):
        raise SystemExit(1)


def host(args):
    cmd = args.command
    if cmd == "select":
        return show(select(args.paths))
    if cmd == "install-skills":
        return show(install_skills())
    if cmd == "report":
        return show(build_report_digest(Path(".truman/runs"), args.run_id))
    if cmd == "models":
        from truman.broker import _load_config, fetch_models, select_candidates

        configured = os.environ.get("TRUMAN_MODEL") or _load_config().get("model")
        models = fetch_models()
        bench_path = args.benchmarks or os.environ.get("TRUMAN_AA_BENCHMARKS")
        if bench_path:
            benchmarks = load(Path(bench_path))
            return show(
                {
                    "configured": configured,
                    **select_candidates(
                        models,
                        benchmarks,
                        modalities=("image",) if args.visual else (),
                        effort=args.effort,
                        min_score=args.min_score,
                        aa_version=args.aa_version,
                    ),
                }
            )
        return show(
            dict(
                configured=configured,
                models=[
                    {
                        "slug": m.get("slug") or m.get("id"),
                        "input_modalities": m.get("input_modalities"),
                        "supports_tools": m.get("supports_tools", True),
                        "efforts": [e["effort"] for e in m.get("supported_reasoning_levels", [])],
                    }
                    for m in models
                ],
            )
        )
    runs = Path(".truman/runs")
    if cmd == "feedback":
        from truman.feedback import analyze

        usage = []
        result = {
            **analyze([runs / name(run_id) for run_id in args.run_ids], _asker(usage)),
            "runs": args.run_ids,
            "inference": _summarize_usage(usage),
        }
        path = Path(".truman/feedback") / (uuid.uuid4().hex + ".json")
        save(path, result)
        print(f"Saved {path}", file=sys.stderr, flush=True)
        return show(result)
    out = runs / uuid.uuid4().hex
    report = dict(id=out.name, status="inconclusive")
    checker = None
    prep_usage = None
    if cmd == "self-qa":
        from truman.fixture import make_case

        cases = [
            make_case(variant, "browser" if variant == "faulty" else "terminal")
            for variant in ("correct", "faulty", "interrupted", "revision")
        ]
        job = dict(op="self", slots=4, cases=cases, **SELF_LIMITS)
    else:
        if cmd in ("restart", "replay"):
            previous = runs / name(args.run_id)
            original = load(previous / "job.json")
            if original["op"] != "run":
                raise ValueError("Expected a participant run")
            report["previous"] = previous.name
            scenario = load(previous / "report.json")["scenario"]
            args.slots = original["slots"]
            args.participants = original["participants"]
        else:
            scenario = args.scenario
        review = reviewed(args, scenario)
        prep_usage = review.pop("prep_usage", None)
        disclosure = review.get("disclosure")
        override_disclosure = review.get("override_disclosure")
        if disclosure:
            if cmd != "override":
                print(disclosure, file=sys.stderr, flush=True)
            prefix = {"disclosure": disclosure}
            if override_disclosure:
                od = dict(override_disclosure)
                prior_runs = _override_runs(scenario)
                od["affected_runs"] = [*prior_runs, out.name] if cmd in ("run", "restart", "replay") else prior_runs
                prefix["override_disclosure"] = od
            report = {**prefix, **report}
        effective_limits = limits_for(review, getattr(args, "participants", 1))
        for flag, _ in _LIMIT_FLAGS:
            val = getattr(args, flag, None)
            if val is not None:
                if val <= 0:
                    raise ValueError(f"--{flag} must be a positive integer")
                effective_limits[flag] = val
        default_slots = 1 if review["surface"] == "ios" else 4
        if cmd not in ("run", "restart", "replay"):
            return show(
                _dry_run_view(
                    review,
                    participants=getattr(args, "participants", 1),
                    slots=getattr(args, "slots", None) or default_slots,
                    limits=effective_limits,
                )
            )
        if getattr(args, "slots", None) is None:
            args.slots = default_slots
        if min(args.slots, args.participants) < 1:
            raise ValueError("Positive participants and slots required")
        if review["surface"] == "ios":
            max_ios_slots = 1 if (review.get("ios") or {}).get("target") == "device" else 2
            if args.slots > max_ios_slots:
                raise ValueError(f"iOS target supports at most {max_ios_slots} concurrent slot(s)")
        checker = review.pop("check", None)
        if checker is not None and (
            not isinstance(checker, list)
            or not checker
            or not all(isinstance(token, str) for token in checker)
        ):
            raise ValueError("Expected check to be an argv array")
        report.update(
            scenario=scenario,
            mode=(
                "assisted"
                if disclosure
                else "feedback"
                if review.get("mode") == "feedback"
                else "targeted"
                if review.get("conditions")
                else "exploratory"
            ),
        )
        if review.get("mode") == "feedback":
            from truman.feedback import qualify

            first = {k: report[k] for k in ("disclosure", "override_disclosure") if k in report}
            report = {**first, "qualification": qualify(review, scenario, args.participants), **report}
        run_limits = dict(effective_limits)
        max_cost = getattr(args, "max_cost", None)
        if cmd == "restart":
            chain = _chain_usage(runs, args.run_id)
            root_limits = chain["limits"]
            remaining_attempts = root_limits["attempts"] - chain["attempts"]
            remaining_calls = root_limits["calls"] - chain["calls"]
            remaining_timeout = round(root_limits["timeout"] - chain["elapsed_s"], 3)
            max_cost = root_limits.get("max_cost")
            if remaining_attempts <= 0:
                raise ValueError("Root attempt limit reached; restart cannot refresh allowance.")
            if remaining_calls <= 0:
                raise ValueError("Root inference call limit exhausted; restart cannot refresh allowance.")
            if remaining_timeout <= 0:
                raise ValueError("Root time limit exhausted; restart cannot refresh allowance.")
            if max_cost is not None and chain["known_cost"] is not None:
                if chain["known_cost"] >= max_cost:
                    raise ValueError("Root cost limit exhausted; restart cannot refresh allowance.")
                max_cost = round(max_cost - chain["known_cost"], 6)
            run_limits = dict(
                timeout=remaining_timeout,
                calls=remaining_calls,
                attempts=remaining_attempts,
            )
            report["root_id"] = chain["root_id"]
            report["attempt"] = chain["attempts"] + 1
            report["budget_remaining"] = dict(run_limits, max_cost=max_cost)
        else:
            root_limits = dict(effective_limits, max_cost=max_cost)
            report["root_id"] = out.name
            report["attempt"] = 1
        job = dict(
            op="run",
            review=review,
            participants=args.participants,
            slots=args.slots,
            root_limits=root_limits,
            max_cost=max_cost,
            **run_limits,
        )
        if cmd == "replay":
            if original["review"] != review:
                raise ValueError("Replay needs the original approved scenario")
            participants = load(previous / "results.json")
            matches = [p for p in participants if args.session is None or p["id"] == args.session]
            if not matches:
                raise ValueError("Participant not found")
            target = matches[0]
            events = map(json.loads, (previous / "events.jsonl").read_text().splitlines())
            actions = [
                e["action"] if e["op"] == "before" else {"kind": "followup"}
                for e in events
                if e["op"] in ("before", "followup") and e["session"] == target["id"]
            ]
            if not actions:
                raise ValueError("No recorded actions")
            job.update(participants=1, replay=actions)
            if needs := review.get("needs"):
                review["needs"] = [needs[participants.index(target) % len(needs)]]
            review["seed"] = target["seed"]
            report.update(mode="replay", session=target["id"])
            report.pop("qualification", None)
        if disclosure:
            _record_override_run(scenario, out.name)
    report["build"] = build()
    print(f"Evidence in {out}", file=sys.stderr, flush=True)
    execute(job, out, report, checker, prep_usage=prep_usage)


def _raise_interrupt(_signum, _frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt()


def main(argv=None):
    app = parser()
    args = app.parse_args(argv)
    path = Path.home() / ".truman.sock"
    prev_term = None
    try:
        prev_term = signal.signal(signal.SIGTERM, _raise_interrupt)
    except ValueError:
        prev_term = None
    try:
        if path.exists():
            return client(path, args)
        return host(args)
    except KeyboardInterrupt:
        app.exit(130, "Interrupted. Any captured evidence has been retained.\n")
    except (OSError, ValueError, RuntimeError, EOFError, subprocess.SubprocessError) as exc:
        app.exit(1, f"truman: {exc}\n")
    finally:
        if prev_term is not None:
            signal.signal(signal.SIGTERM, prev_term)


if __name__ == "__main__":
    main()
