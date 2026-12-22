import base64
import concurrent.futures
import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

IMAGE = "truman:local"
DEFAULT_EFFORT = "medium"
DEFAULT_CONFIG_PATH = Path.home() / ".config/truman/config.json"


def image_name() -> str:
    return os.getenv("TRUMAN_IMAGE") or IMAGE


def inference_headers(key, session):
    return {"Authorization": "Bearer " + key, "x-opencode-session-id": session}


def _load_config():
    path = Path(os.environ["TRUMAN_CONFIG"]) if os.getenv("TRUMAN_CONFIG") else DEFAULT_CONFIG_PATH
    if not path.is_file():
        return {}
    return json.loads(path.read_text())


def _resolve_connection():
    cfg = _load_config()
    key = os.getenv("TRUMAN_KEY") or cfg.get("api_key") or os.getenv("OPENAI_API_KEY")
    endpoint = (
        os.getenv("TRUMAN_ENDPOINT")
        or cfg.get("endpoint")
        or os.getenv("OPENAI_BASE_URL")
        or ("https://api.openai.com/v1" if os.getenv("OPENAI_API_KEY") else None)
    )
    model = os.getenv("TRUMAN_MODEL") or cfg.get("model")
    effort = os.getenv("TRUMAN_EFFORT") or cfg.get("effort") or DEFAULT_EFFORT
    models_path = os.getenv("TRUMAN_MODELS_PATH") or cfg.get("models_path") or "/models"
    if not endpoint or not key:
        raise ValueError(
            "Configure TRUMAN_ENDPOINT and TRUMAN_KEY (or OPENAI_API_KEY, or ~/.config/truman/config.json)"
        )
    return endpoint.rstrip("/"), key, model, effort, models_path


def _validate_model(model, route, effort, modalities):
    levels = model.get("supported_reasoning_levels")
    if levels is not None and effort not in [e["effort"] for e in levels]:
        raise ValueError(f"Unavailable route or effort {route} {effort}")
    supported = model.get("input_modalities")
    if supported is not None:
        missing = sorted(set(modalities) - set(supported))
        if missing:
            raise ValueError(f"{route} lacks {', '.join(missing)} input")
    if model.get("supports_tools") is False:
        raise ValueError(f"{route} lacks tool support")


def fetch_models(endpoint=None, key=None, models_path=None):
    if endpoint is None:
        endpoint, key, _, _, cfg_models_path = _resolve_connection()
        models_path = models_path or cfg_models_path
    else:
        models_path = models_path or "/models"
    res = httpx.get(
        endpoint.rstrip("/") + models_path,
        headers={"Authorization": "Bearer " + key},
        trust_env=False,
        timeout=15,
    )
    res.raise_for_status()
    payload = res.json()
    return payload.get("models") if "models" in payload else payload.get("data", [])


def select_candidates(
    models,
    benchmarks,
    *,
    modalities=(),
    effort="medium",
    min_score=30,
    aa_version=None,
):
    versions = {b.get("aa_version") for b in benchmarks if b.get("aa_version")}
    if aa_version is None:
        if len(versions) > 1:
            raise ValueError(f"Specify aa_version across mixed benchmark versions: {sorted(versions)}")
        aa_version = next(iter(versions), None)
    by_slug = {m.get("slug") or m.get("id"): m for m in models}
    eligible = []
    for entry in benchmarks:
        if aa_version is not None and entry.get("aa_version") != aa_version:
            continue
        if entry.get("effort") != effort:
            continue
        score = entry.get("score")
        cost = entry.get("cost")
        slug = entry.get("slug") or entry.get("model")
        if score is None or cost is None or score <= min_score or slug not in by_slug:
            continue
        model = by_slug[slug]
        try:
            _validate_model(model, slug, effort, modalities)
        except ValueError:
            continue
        eligible.append(
            {
                "slug": slug,
                "score": float(score),
                "cost": float(cost),
                "effort": effort,
                "aa_version": entry.get("aa_version"),
            }
        )
    frontier = [
        item
        for item in eligible
        if not any(
            other["slug"] != item["slug"]
            and other["cost"] <= item["cost"]
            and other["score"] >= item["score"]
            and (other["cost"] < item["cost"] or other["score"] > item["score"])
            for other in eligible
        )
    ]
    frontier.sort(key=lambda x: (x["cost"], -x["score"], x["slug"]))
    eligible.sort(key=lambda x: (x["cost"], -x["score"], x["slug"]))
    return {"aa_version": aa_version, "eligible": eligible, "frontier": frontier}


def provider(*, modalities=(), model_override=None):
    endpoint, key, route, effort, models_path = _resolve_connection()
    route = model_override or route
    if not route:
        raise ValueError("Configure TRUMAN_MODEL (or set \"model\" in ~/.config/truman/config.json)")
    try:
        models = fetch_models(endpoint, key, models_path=models_path)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (404, 405):
            raise
        return endpoint, key, route, effort
    model = next((m for m in models if (m.get("slug") or m.get("id")) == route), None)
    if models and not model:
        raise ValueError(f"Unavailable model or route: {route}")
    if model:
        _validate_model(model, route, effort, modalities)
    return endpoint, key, route, effort


def pre_delivery_error(message):
    return "dial tcp " in message and "connect: operation timed out" in message


def receipt(raw):
    for line in reversed(raw.splitlines()):
        if line.startswith(b"data: {"):
            event = json.loads(line[6:])
            if event.get("type") == "response.completed":
                response = event["response"]
                usage = response.get("usage") or {}
                return dict(
                    usage={k: v for k, v in usage.items() if k != "attribution"},
                    served=response.get("model"),
                    cost=usage.get("cost"),
                )
    return dict(usage=None, served=None, cost=None)


def invoke(job, out):
    plan = job.get("review", {})
    req_modalities = set()
    if job["op"] == "self" or plan.get("surface") in ("browser", "desktop", "ios"):
        req_modalities.add("image")
    if plan.get("audio"):
        req_modalities.add("audio")
    endpoint, key, model, effort = provider(modalities=req_modalities)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if job["op"] == "ask":
        from truman.sdk import make_responses_ask

        usage_log = []
        ask = make_responses_ask(
            endpoint=endpoint, api_key=key, model=model, effort=effort, usage_log=usage_log
        )
        result = ask(job["prompt"])
        if usage_log:
            with (out / "events.jsonl").open("a") as f:
                for entry in usage_log:
                    print(json.dumps(entry, ensure_ascii=False), file=f)
        return result
    ios_broker = None
    if plan.get("surface") == "ios":
        from truman.ios_broker import _IOSBroker

        ios_broker = _IOSBroker(plan, out)
    name = "truman-" + uuid.uuid4().hex
    cmd = [
        "docker",
        "run",
        "--pull",
        "never",
        "--rm",
        "-i",
        "--init",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/tmp:exec,nosuid,nodev,size=1g",
        "--shm-size=512m",
        "--memory",
        "5g",
        "--security-opt",
        "no-new-privileges",
        "--cap-drop",
        "ALL",
    ]
    for cap in ["KILL", "SETUID", "SETGID", "DAC_OVERRIDE", "CHOWN", "FOWNER"]:
        cmd.extend(["--cap-add", cap])
    cmd.extend([image_name()])
    lock = threading.Lock()
    allowed = urlsplit(plan.get("url", ""))
    max_cost = job.get("max_cost")
    spent_cost = 0.0

    def record(entry):
        with lock, (out / "events.jsonl").open("a") as f:
            print(json.dumps(entry, ensure_ascii=False), file=f)

    def dispatch(event):
        nonlocal spent_cost
        if event["op"] == "inference":
            with lock:
                if max_cost is not None and spent_cost >= max_cost:
                    raise RuntimeError("cost budget exhausted")
            body = event["body"]
            body.update(model=model, store=False, stream=True, reasoning={"effort": effort})
            session = event["session"]
            role = event.get("role", "participant")
            record(
                dict(
                    op="request",
                    model=model,
                    effort=effort,
                    session=session,
                    role=role,
                    tools=[t.get("name") for t in body.get("tools", [])],
                )
            )
            inference_ms = 0
            for attempt in range(2):
                start = time.monotonic()
                response = httpx.post(
                    endpoint + "/responses",
                    headers=inference_headers(key, session),
                    json=body,
                    timeout=100,
                    trust_env=False,
                )
                elapsed = time.monotonic() - start
                inference_ms = round(1000 * elapsed)
                rec = receipt(response.content)
                if rec["cost"] is not None:
                    with lock:
                        spent_cost += rec["cost"]
                record(
                    dict(
                        op="usage",
                        session=session,
                        role=role,
                        status=response.status_code,
                        elapsed=elapsed,
                        inference_ms=inference_ms,
                        **rec,
                    )
                )
                if attempt or response.status_code != 500 or not pre_delivery_error(response.text):
                    break
                record(
                    dict(
                        op="retry",
                        session=session,
                        role=role,
                        reason="Provider could not establish upstream connection",
                    )
                )
            if response.is_error:
                raise RuntimeError(f"Provider HTTP {response.status_code}: {response.text[:300]}")
            return {"text": response.text, "inference_ms": inference_ms}
        if event["op"] == "fetch":
            url = urlsplit(event["url"])
            if (
                not allowed.hostname
                or (url.scheme, url.netloc) != (allowed.scheme, allowed.netloc)
                or url.scheme not in ("http", "https")
            ):
                raise ValueError("Outside approved origin")
            res = httpx.request(
                event["method"],
                url.geturl(),
                headers={
                    k: v
                    for k, v in event["headers"].items()
                    if k.lower() not in {"host", "content-length", "accept-encoding"}
                },
                content=base64.b64decode(event["body"]),
                trust_env=False,
                timeout=30,
            )
            return [
                res.status_code,
                {
                    k: v
                    for k, v in res.headers.items()
                    if k not in {"content-encoding", "transfer-encoding", "content-length"}
                },
                base64.b64encode(res.content).decode(),
            ]
        if event["op"] == "ios":
            if ios_broker is None:
                raise ValueError("iOS broker not active for this run")
            return ios_broker.handle(event)
        raise ValueError(event["op"])

    def send(data):
        payload = memoryview((json.dumps(data) + "\n").encode())
        with lock:
            while payload:
                payload = payload[os.write(p.stdin.fileno(), payload) :]

    def answer(event):
        try:
            data = {"value": dispatch(event)}
        except Exception as e:
            err = f"{type(e).__name__}: {e}"
            if isinstance(e, subprocess.CalledProcessError) and e.stderr:
                err = f"{err} ({e.stderr.strip()[:300]})"
            data = {"error": err}
            record(dict(op="error", request=event.get("id"), error=err))
        try:
            send(dict(data, id=event["id"]))
        except BrokenPipeError:
            record(dict(op="disconnected", request=event["id"]))
            raise

    try:
        with (
            (out / "runner.log").open("w") as log,
            subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log) as p,
            concurrent.futures.ThreadPoolExecutor(8) as pool,
        ):
            try:
                send(job)
                result = None
                pending = []
                for line in p.stdout:
                    e = json.loads(line)
                    if "id" in e:
                        pending.append(pool.submit(answer, e))
                    elif e["op"] == "result":
                        result = e["value"]
                    elif e["op"] == "file":
                        target = (out / e["path"]).resolve()
                        if not target.is_relative_to(out.resolve()):
                            raise ValueError("Unsafe output")
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(base64.b64decode(e["data"]))
                    else:
                        record(e)
                if p.wait() or result is None:
                    raise RuntimeError(
                        f"Run failed. See {out}/runner.log\n" + (out / "runner.log").read_text()[-900:]
                    )
                for f in pending:
                    f.result()
                record(dict(op="cleanup", container=name, removed=True))
                return result
            finally:
                if ios_broker is not None:
                    ios_broker.begin_close()
                if p.poll() is None:
                    subprocess.run(
                        ["docker", "kill", name],
                        stdout=log,
                        stderr=log,
                        timeout=15,
                        check=False,
                    )
                    try:
                        p.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait(timeout=5)
    finally:
        if ios_broker is not None:
            ios_broker.close_all()
