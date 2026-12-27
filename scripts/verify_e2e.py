"""End-to-end check of a running AgentMesh, through the UI's own address and proxy.

    python scripts\\verify_e2e.py

It resets the demo first and again at the end (the audit log is kept). Needs STEP_DELAY_MS of 300 or more, so there is
time to press stop mid-step; Docker Compose uses 900. Standard library only. Set AGENTMESH_UI_URL to use another address.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import sys
import time
from urllib.parse import urlsplit

URL = urlsplit(os.environ.get("AGENTMESH_UI_URL", "http://127.0.0.1:5173"))
token = ""
failures = 0


def request(method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection(URL.hostname, URL.port or 80, timeout=120)
    try:
        conn.request(method, path, json.dumps(body) if body is not None else None,
                     {"Content-Type": "application/json", **(headers or {})})
        res = conn.getresponse()
        return res.status, b"" if res.status == 101 else res.read()
    finally:
        conn.close()


def get(path: str) -> dict | list:
    status, raw = request("GET", f"/api{path}")
    if status != 200:
        raise RuntimeError(f"GET {path} answered {status}: {raw[:200]!r}")
    return json.loads(raw)


def op(path: str, body: dict | None = None) -> dict:
    status, raw = request("POST", f"/api{path}", body, {"X-Operator-Token": token})
    if status not in (200, 201, 202):
        raise RuntimeError(f"POST {path} answered {status}: {raw[:200]!r}")
    return json.loads(raw)


def check(label: str, ok: bool, detail: object = "") -> None:
    global failures
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {label}{f' ({detail})' if detail != '' else ''}", flush=True)


def wait_until(what: str, done, timeout_s: float = 60.0):
    """Poll `done` until it returns something true, and return that."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            result = done()
        except (OSError, http.client.HTTPException, RuntimeError):
            result = None
        if result:
            return result
        time.sleep(0.1)
    raise RuntimeError(f"timed out waiting for {what}")


def run_tasks(body: dict) -> list[dict]:
    """Start tasks and wait for them to end."""
    ids = op("/runs", body)["run_ids"]
    return [wait_until(f"run {i}", lambda i=i: (r := get(f"/runs/{i}"))["status"] in ("completed", "failed") and r)
            for i in ids]


def author_of(run: dict) -> str:
    names = {a["agent_id"]: a["name"] for a in get("/agents")}
    return names[run["result"]["team"][1]] if run["result"] else "nobody"


def check_ui() -> None:
    status, page = request("GET", "/")
    scripts = re.findall(rb'src="(/[^"]+\.(?:js|tsx))"', page)
    check("UI page and its script load", status == 200 and bool(scripts)
          and all(request("GET", s.decode())[0] == 200 for s in scripts))
    status, _ = request("GET", "/api/ws/events?after_seq=0", headers={
        "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode()})
    check("Live event stream opens through the proxy", status == 101, status)


def check_access() -> None:
    check("Operator route refuses a caller with no token", request("POST", "/api/runs", {"topic": "x"})[0] == 401)
    status, _ = request("GET", "/api/operator/session", headers={"X-Agent-Id": "did:agent:someone"})
    check("Agents cannot fetch the operator token", status == 403, status)
    status, _ = request("GET", "/api/health", headers={"Host": "evil.example"})
    check("A foreign host name is refused", status in (400, 403), status)


def check_handover() -> None:
    op("/demo/agents", {"name": "Nova-Author", "capabilities": ["author"]})
    topic = next(iter(get("/topics")))
    # No normal task before the batch: it would give Quill a third success, and the two would then tie exactly.
    batch = run_tasks({"topic": topic, "stakes": "probation", "batch_count": 3, "probation_skill": "author"})
    check("The new agent earns 3 checked probation tasks", [author_of(r) for r in batch] == ["Nova-Author"] * 3)
    choice = next(d for d in batch[0]["discoveries"] if d["step_index"] == 1)
    scores = {c["name"]: c["score"] for c in choice["rationale"]["candidates"]}
    check("At first the new agent scores below the proven one", scores["Nova-Author"] < scores["Quill-Author"],
          f"{scores['Nova-Author']:.3f} against {scores['Quill-Author']:.3f}")
    after = run_tasks({"topic": topic})[0]
    check("The new agent then wins open work", author_of(after) == "Nova-Author", author_of(after))


def check_topics() -> None:
    for topic, title in get("/topics").items():
        run = run_tasks({"topic": topic})[0]
        team = run["result"]["team"] if run["result"] else []
        check(f"Three agents finish: {title}", run["status"] == "completed" and len(set(team)) == 3)


def check_stop() -> None:
    run_id = op("/runs", {"topic": next(iter(get("/topics")))})["run_ids"][0]
    wait_until("the first step", lambda: get(f"/runs/{run_id}")["discoveries"])
    op("/governance/kill-switch")
    stopped_at = get("/health")["audit_seq"]
    halted = wait_until("the halt", lambda: (r := get(f"/runs/{run_id}"))["status"] != "running" and r)
    time.sleep(1.5)   # long enough for the step in progress to try to hand in its work
    late = [e for e in get(f"/audit?after_seq={stopped_at}&type=STEP_ACCEPTED") if e["run_id"] == run_id]
    check("Stop halts a task mid-step and accepts nothing more", halted["status"] == "halted" and not late,
          halted["status"])
    op("/governance/reset-kill-switch")
    done = wait_until("the resumed run", lambda: (r := get(f"/runs/{run_id}"))["status"] == "completed" and r)
    accepted = [a["idempotency_key"] for a in done["attempts"] if a["status"] == "accepted"]
    check("It resumes and finishes with no duplicate result", len(accepted) == len(set(accepted)) == 3)


def check_attacks() -> None:
    for kind in ("impersonation", "fake-reviews", "bad-work", "rbac-probe"):
        r = op(f"/attacks/{kind}")
        check(f"Attack blocked: {kind}", r["blocked"] is True,
              f"{len(r['evidence_event_ids'])} evidence events, now {r['reputation_after']['status']}")
    r = op("/attacks/sleeper-edge")
    print(f"[INFO] Sleeper test, expected to get through in local mode: {'blocked' if r['blocked'] else 'got through'}")


def check_records(noted_head: str) -> None:
    p = get("/health")["params"]
    sim = op("/replay/simulate", {"threshold": p["trust_threshold"], "anchor": p["eigentrust_anchor"],
                                  "penalty": p["bad_work_penalty"]})
    check("Trust replay reproduces every recorded choice", 0 < sim["decisions"] == sim["baseline_matches"],
          f"{sim['baseline_matches']} of {sim['decisions']}")
    for t in get("/metrics/summary")["targets"]:
        check(f"Target met: {t['name']}", t["met"] is True, f"{t['value']}, goal {t['goal']}")
    chain = get(f"/audit/verify?expected_head={noted_head}")
    check("Audit chain is intact and still holds the hash noted at the start", chain["ok"], f"{chain['checked']} events")


def main() -> int:
    global token
    began = time.monotonic()
    health = wait_until("the backend", lambda: get("/health"), 90)
    if health["params"]["step_delay_ms"] < 300:
        print("STEP_DELAY_MS must be 300 or more for the stop test. Restart the backend with STEP_DELAY_MS=900.")
        return 2
    if health["kill_switch"] == "on":
        print("All agents are stopped. Press 'Allow work again' in the UI, then run this again.")
        return 2
    token = get("/operator/session")["token"]
    noted_head = health["audit_head"]
    op("/demo/reset")
    for step in (check_ui, check_access, check_handover, check_topics, check_stop, check_attacks):
        step()
    check_records(noted_head)
    op("/demo/reset")
    print(f"\n{'ALL CHECKS PASSED' if not failures else f'{failures} CHECKS FAILED'} in {time.monotonic() - began:.0f} s")
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError) as err:
        print(f"[FAIL] {err}")
        sys.exit(1)
