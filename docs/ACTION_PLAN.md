# AgentMesh: Action Plan

Deadline **28 Dec, 7:00 PM IST**. One section at a time. Each ends with the 6-role report, then stops until you
reply `commit` or `approve`.

"Latest finish" includes your review. If we fall behind, use the cut list.

| # | Section | Latest finish (IST) |
|---|---|---|
| 0 | Docs and scaffolding | 27 Dec, 10:00 PM |
| 1 | Identity, crypto, database, permissions, audit | 27 Dec, 11:15 PM |
| 2 | Reputation and discovery | 28 Dec, 12:30 AM |
| 3 | Three-agent pipeline and self-healing | 28 Dec, 9:00 AM |
| 4 | Attacks | 28 Dec, 10:30 AM |
| 5 | Replay, simulator, metrics, WebSocket | 28 Dec, 12:00 PM |
| 6 | Judge UI | 28 Dec, 2:30 PM |
| 7 | Docker, end-to-end check, submission pack | 28 Dec, 4:30 PM |
| - | You record the demo; final fixes; **submit by 6:15 PM** | 28 Dec, 6:15 PM |

## Section 0: Docs
**Build:** `PRD.md`, `HLD.md`, this plan, `CLAUDE.md`, `AI_LOG.md`, `Makefile`, `.env.example`, `.gitignore`.
**Done when:** you approve the design.

## Section 1: Identity, crypto, database, permissions, audit
**Build:** `db.py`, `crypto.py`, `audit.py`, `registry.py`, first routes.
**Done when tests show:**
- A changed payload, wrong key, stale time and reused nonce are each rejected and logged.
- A forged message does not use up the victim's nonce.
- A card asking for `reputation:write` is rejected; a researcher calling `/reputation/adjust` gets 403.
- Editing, deleting or reordering an audit row makes verification fail at that row.

## Section 2: Reputation and discovery
**Build:** `reputation.py`, `discovery.py`, receipts, clique detector, circuit breaker.
**Done when tests show:**
- The strike table and handover table in the HLD are reproduced.
- A receipt works once, for the named reviewer and subject only.
- An isolated clique scores 0 with receipts off; the honest team is not flagged; a framed agent is not penalised.
- Every excluded candidate has a reason.

## Section 3: Pipeline and self-healing
**Build:** `corpus.json`, `agents.py`, `verifier.py`, `governance.py`, `pipeline.py`. The optional LLM adapter comes
last, after every local test passes.
**Done when tests show:**
- Every corpus topic completes with 3 different agents and no API key.
- Pausing, terminating or killing mid-step discards the late result.
- Failover finishes the task, a restart resumes it, and no step has two accepted results.
- A lying verifier is caught by the platform re-check.

## Section 4: Attacks
**Build:** `attacks.py`, routes, a small CLI.
**Done when tests show:** the three required attacks are blocked with correct before and after values; the victim's
reputation is unchanged; bad work still ends in a finished task; the sleeper result is reported as it happened.

## Section 5: Replay, simulator, metrics, WebSocket
**Build:** `replay.py`, `metrics.py`, WebSocket stream, demo reset, live registration.
**Done when tests show:** the simulator leaves the database unchanged; metrics match hand-counted rows; a
reconnecting client misses no events; a new agent takes over after 3 probation tasks.

## Section 6: Judge UI
**Build:** on the real API only:
- **Control bar:** kill switch, demo reset, mode label, audit chain badge.
- **Live Network:** agent graph, run task, "Run 3 Probation Tasks" (`batch_count: 3`), register new agent, step
  timeline with "Why selected?", per-agent stop.
- **Attack Arena:** 3 attacks, sleeper test, permission probe, each with before and after reputation.
- **Trust Replay:** scrub a past run; threshold, anchor and penalty sliders.
- **Metrics and Audit:** measured values against targets, filterable log, verify button.

**Done when:** production build passes, every button is exercised in a real browser, and loading, empty and error
states exist.

## Section 7: Docker and submission pack
**Build:** Dockerfiles, `docker-compose.yml`, `scripts/verify_e2e.py`, `README.md`, `DESIGN_AND_AI_LOG.md`,
`DEMO_SCRIPT.md`, `LIVE_CALL_MAP.md`.
**Done when:** a fresh clone passes the end-to-end script under Docker, the one-pager prints on one page, and a
secret scan is clean.
**Needs from you:** Docker Desktop running, and the recorded demo.

## If we run late, cut in this order

1. Simulator sliders in the UI (the API stays)
2. Live LLM mode
3. Replay tab
4. Animated graph (use a plain agent list)

**Never cut:** three-agent task, three attacks, stop controls, README, one-pager, AI log.

## Main risks

| Risk | Response |
|---|---|
| Judges see local mode as "not AI" | Label it clearly. If you have a key, show one LLM run in the demo |
| Too much for one 15-minute call | Pure modules, one idea each, and `LIVE_CALL_MAP.md` |
| Docker trouble at the end | Start Docker Desktop early and test the build in Section 6 |
