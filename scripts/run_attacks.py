"""Run attacks against a running AgentMesh and print each report.

    python scripts\\run_attacks.py                 the three required attacks
    python scripts\\run_attacks.py bad-work        one attack
    python scripts\\run_attacks.py all             also the sleeper test and the permission probe

Standard library only. Set AGENTMESH_URL if the backend is not on http://127.0.0.1:8000.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("AGENTMESH_URL", "http://127.0.0.1:8000")
REQUIRED = ["impersonation", "fake-reviews", "bad-work"]
EXTRA = ["sleeper-edge", "rbac-probe"]


def call(method: str, path: str, token: str = "") -> dict:
    req = urllib.request.Request(BASE + path, method=method, headers={"X-Operator-Token": token} if token else {})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def trust(rep: dict) -> str:
    skills = ", ".join(f"{k} {v['T']:.3f}" for k, v in rep["skills"].items())
    return f"{skills}, network {rep['E']:.3f}, {rep['status']}"


def show(r: dict) -> None:
    print(f"\n=== {r['attack_type']}: {'BLOCKED' if r['blocked'] else 'GOT THROUGH'} ===")
    print(f"Tried:    {r['attempted_action']}")
    for s in r["steps"][:6]:
        print(f"  - {s['action']}\n      -> {s['http_status'] or ''} {s['response']}")
    if len(r["steps"]) > 6:
        print(f"  ... and {len(r['steps']) - 6} more attempts")
    print(f"Before:   {trust(r['reputation_before'])}\nAfter:    {trust(r['reputation_after'])}")
    print(f"Why:      {r['explanation']}\nEvidence: audit events {r['evidence_event_ids']}")


def main() -> int:
    arg = sys.argv[1] if len(sys.argv) > 1 else "required"
    names = {"required": REQUIRED, "all": REQUIRED + EXTRA}.get(arg, [arg])
    if not set(names) <= set(REQUIRED + EXTRA):
        print(f"Unknown attack {arg!r}. Choose from: {', '.join(REQUIRED + EXTRA)}, all")
        return 2
    try:
        token = call("GET", "/operator/session")["token"]
        reports = [call("POST", f"/attacks/{n}", token) for n in names]
    except urllib.error.HTTPError as err:
        print(f"The backend refused: {err.code} {err.read().decode()}")
        return 1
    except urllib.error.URLError as err:
        print(f"Cannot reach {BASE}: {err.reason}. Is the backend running?")
        return 1
    for r in reports:
        show(r)
    return 0 if all(r["blocked"] for r in reports if r["attack_type"] in REQUIRED) else 1


if __name__ == "__main__":
    sys.exit(main())
