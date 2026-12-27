# AgentMesh: High-Level Design

## 1. Architecture

```
 Browser: React + Vite + Tailwind (4 tabs)
     | REST (operator token)            ^ WS /ws/events
     v                                  |
+-------------------- FastAPI, one process ---------------------+
| api/         routes, signed-envelope and permission checks    |
|                                                               |
| pipeline.py ---> discovery.py ---> reputation.py              |
|     |            (pure scoring)    (pure math)                |
|     |---> agents.py    local engine | optional LLM adapter    |
|     |---> verifier.py  (pure checks on the deliverable)       |
|     |---> governance.py (pause, terminate, kill switch)       |
|                                                               |
| attacks.py   sends hostile input through the same code paths  |
| replay.py    re-runs the pure math on recorded inputs         |
| crypto.py    Ed25519, canonical JSON, receipts                |
| audit.py     single writer: hash chain, then broadcast        |
+------------------------------+--------------------------------+
                               v
                 SQLite in WAL mode + corpus.json
```

`discovery`, `reputation` and `verifier` take plain data and return plain data. The simulator can therefore
reuse them without touching live state.

## 2. Agents

| Agent | Capabilities | `owner_principal` | Role |
|---|---|---|---|
| Atlas-Researcher | research | `owner:atlas-lab` | Team researcher |
| Quill-Author | author | `owner:quill-press` | Team author |
| Vera-Verifier | verify | `owner:vera-audit` | Team verifier and the pre-trusted anchor |
| Juno-Backup | research, author, verify | `owner:juno-ops` | Honest failover |
| ShadowSpoof, HypeBot + Sybil-1..4, SloppyAuthor, Sleeper | attack-specific | per attack | Created only when an attack runs |

Every seeded agent has its **own** owner, so the verifier-owner independence filter (section 6) never removes
the only verifier, and Juno can fail over for any role without colliding with the agent it replaces.

Starting reputation is **earned, not typed in**: demo reset runs 2 real bootstrap tasks through the pipeline.

## 3. Data schema (SQLite)

| Table | Key columns |
|---|---|
| `agents` | `agent_id` PK, name, owner_principal, public_key, card_json, status (`active`, `paused`, `quarantined`, `terminated`), created_at |
| `agent_permissions` | (agent_id, permission) PK. What the network **granted**, not what the card asks for |
| `nonces` | (sender_id, nonce) PK, expires_at |
| `skill_evidence` | id, agent_id, skill, kind (`success`, `penalty`), weight, run_id, created_at |
| `runs` | run_id PK, topic, stakes (`standard`, `probation`), probation_skill, batch_id, status, reworks, result_json, error, created_at |
| `steps` | `idempotency_key` = `task_id:step_index` PK, capability, status, accepted_attempt_id |
| `attempts` | attempt_id PK, idempotency_key, agent_id, status, output_json, latency_ms, error |
| `discoveries` | id, run_id, step_index, requester_id, inputs_json, rationale_json, latency_ms |
| `receipts` | receipt_id PK, run_id, reviewer_id, subject_id, server_signature, used_at |
| `reviews` | id, receipt_id UNIQUE when set, reviewer_id, subject_id, rating, status (`accepted`, `rejected`, `quarantined`) |
| `circuit_breakers` | agent_id PK, consecutive_failures, open_until |
| `system_state` | key PK, value (includes the kill switch) |
| `audit_events` | seq PK, ts, type, actor_id, run_id, body_json, prev_hash, event_hash |

A step can have many attempts but only one accepted result.
Agent private keys and the server key are generated at first start into a git-ignored data folder.

## 4. Crypto protocol

- **ID:** `did:agent:` + first 16 hex characters of SHA-256(public key). The registry stores the full key and
  rejects an ID that is already taken.
- **Envelope:** `{sender_id, timestamp_iso, nonce, payload, signature}`. The signature covers the other four
  fields as canonical JSON (`sort_keys=True`, `separators=(',', ':')`, UTF-8, NaN rejected). `payload` always
  names the `action`, so a signed bid cannot be reused as a review.
- **Check order:** sender known, time within 60 s, signature valid, nonce unused, status allows it, permission
  granted. The nonce is stored only **after** the signature passes. Otherwise a forger could use up a victim's
  nonces.
- **Failures:** 400 action not accepted on this route (checked before the nonce is stored, so a victim's real
  message replayed at the wrong route does not burn its nonce), 401 bad signature or stale, 409 replay, 403 no permission or terminated, 423 paused or kill
  switch on. Each logs `SECURITY_VIOLATION`.
- **Attribution:** on a bad signature we test the registered keys. If one matches, that agent signed the forgery
  and is penalised. The claimed sender never is. A replay carries the victim's valid signature, so it is blocked
  but proves nothing about who sent it.

**Permissions.** Grantable: `corpus:read`, `task:execute`, `discovery:request`, `review:submit`. A card asking
for `reputation:write` or `admin:control` is rejected.

Known injection phrases are flagged in the audit event. Pattern matching is weak, so the real protection is that
card text never enters an LLM prompt or the score.

**Operator routes reject agents explicitly.** On `POST /reputation/adjust` and every other operator route, a
request that carries a signed agent envelope (a body with `sender_id` and `signature`) or an `X-Agent-Id`
header gets **403**, even if it also has a valid token. A missing or wrong token without agent identity gets 401.
Both write `SECURITY_VIOLATION`. If the envelope's signature checks out, the event's `actor_id` is that agent;
otherwise the claimed sender is recorded only as a claim.

**Card text.** Each text field is capped in length. A card containing control or invisible format characters
(Unicode `Cc`/`Cf`) is **rejected**, not cleaned, because cleaning would break the card's signature.

**Operator.** Control routes need `X-Operator-Token`, a random value made at startup. The local UI fetches it
from `GET /operator/session`, and ports bind to 127.0.0.1. That route refuses agent headers and other web sites, and
the app answers only to local host names. A program already running on this machine could still fetch the token, so
this is not a login system.

## 5. Reputation

### 5.1 Skill trust (Beta)

```
T = alpha / (alpha + beta)
alpha = 2 + sum(success weight * exp(-delta * age))      success weight = 1
beta  = 2 + sum(penalty weight)                          penalty weight = 3
```

Only successes decay. If penalties decayed too, a bad agent could wait its way back to 0.50, above the threshold.
Only verified results change T. Peer reviews never do.

With threshold 0.45, strikes needed for exclusion:

| Verified successes | T before | Strikes | T after |
|---|---|---|---|
| 0 | 0.500 | 1 | 0.286 |
| 2 | 0.667 | 1 | 0.444 |
| 3 | 0.714 | 2 | 0.385 |
| 6 | 0.800 | 3 | 0.421 |

So one strike removes a newcomer but not an established agent. This is a real limit, and the sleeper test uses it.

### 5.2 Network trust (EigenTrust)

`t(k+1) = (1 - gamma) * C^T * t(k) + gamma * p`, with gamma 0.20, stopping at change < 1e-9 or 200 rounds.
`C` holds row-normalised positive reviews, `p` is the pre-trusted verifier, and an agent with no reviews passes
its weight to `p`. We divide by the largest value to get `E` between 0 and 1.

### 5.3 Why it is hard to cheat

| Layer | Stops |
|---|---|
| **Receipts.** A review needs an unused server-signed receipt for that exact reviewer, subject and finished run | Reviews from accounts that did no work |
| **EigenTrust.** Trust flows only from the anchor | Closed cliques. With every fake review counted (receipts off), an isolated ring of 5 scores exactly 0. One honest endorsement lets some trust in (0.171 for the leader in the test setup) |
| **Clique detector.** Flags a group that mostly reviews itself, has no path from the anchor, and shares an owner or a burst of sign-ups | The accounts themselves. Rejected reviews are kept as evidence |

The detector reads only review attempts that had **no valid receipt**; receipted reviews prove real, checked work.
That, plus the anchor condition, stops it flagging the honest team, whose members also review each other. It runs
after every review, so a ring is caught once 3 members connect; later members sharing its owner are caught in the
same step. The anchor is pinned by `agent_id` at seeding, never by name.
**Framing defence:** the subject of fake reviews is penalised only if it signed reviews inside the ring or shares
its owner. Otherwise anyone could get a rival penalised by praising it.

**Still possible:** accounts with different claimed owners that do real, correct work for each other; a compromised
anchor; a banned agent re-registering at 0.50. A returning agent gets probation work only.

## 6. Discovery

```
Score = 0.50*T_skill + 0.25*E_global + 0.15*R_availability + 0.10*S_latency
```

R is the success rate over the last 20 attempts. S = 2000 / (2000 + median latency in ms) over the last 20
accepted attempts. Both are 0.5 with no data. Standard ties go to more verified successes, then the earliest
registered, then the lower `agent_id`. Agents cannot declare any input.

**Filters, each with a recorded reason:** capability, permissions, active status, breaker closed, `T >= 0.45`, not
already in this run, and for a verifier, a different owner from the author.

**Who asks.** The intake service finds the researcher. The researcher signs a request for an author, and the author
signs one for a verifier. The registry does the ranking, so an author cannot hand-pick a friendly verifier.

**Probation.** A run marked `probation` gives **one** step to the eligible agent with the **fewest** verified
successes in that skill, provided it has fewer than 3 (ties go to the most recently registered, then the lower `agent_id`). "Fewest" matters: after 2 bootstrap tasks the
team itself has fewer than 3, and would otherwise win the slot on score. The others are chosen normally. If that newcomer fails the step (bad work, timeout, crash, stop),
**failover uses standard discovery**: the highest-scoring eligible agent, so a failed newcomer is always replaced
by a proven one, never by another newcomer.

**Batch probation runs.** `POST /runs` accepts `batch_count` (1 to 3, default 1) for `probation` runs only. The
runs execute one after another through the normal pipeline, each with its own `run_id`, so a judge can watch the
handover in the table below with one click ("Run 3 Probation Tasks" in Section 6). Inside a batch, the newcomer that
passed the previous run keeps the slot; otherwise "fewest successes" would hand the next run to the idle backup.
One-by-one runs stay available.

This also settles a conflict in the brief, where newcomers must not beat proven agents but a new agent must visibly
take over. Checked with the formula (team has 2 bootstrap tasks, R = 1 for proven agents, S = 0.5):

| New author's probation tasks | Quill | New author | Winner |
|---|---|---|---|
| 0 | 0.700 | 0.375 | Quill |
| 1 | 0.644 | 0.556 | Quill |
| 2 | 0.617 | 0.617 | tie |
| 3 | 0.600 | 0.657 | New author |

## 7. Pipeline

```
for each step:
  discover -> guard -> execute (timeout) -> [guard + store result] in one transaction
     ^                    |
     +--- failover -------+  timeout, crash, pause, terminate or rejected work
after verify: platform re-runs the checks -> receipts -> evidence -> reviews
```

- **Guard** reads agent status and kill switch from SQLite. The second guard shares a transaction with the write,
  so a stop pressed mid-step always wins and late output is discarded.
- **Stopped after delivering:** if an agent is paused before it can sign the next request, its step is given back and
  another agent redoes it.
- **One worker per run:** a second `execute` on the same run waits for the first.
- **Retries:** crashes and timeouts get 2 tries with exponential backoff. The breaker opens after 2 failures in a
  row. Bad work is never retried with the same agent.
- **Restart:** unfinished runs resume from the last accepted step.
- **Kill switch:** runs become `halted` and resume only when an operator resets it.
  Work discarded by the kill switch is not the agent's fault: the same agent may take the step again.
- **Demo pacing:** `STEP_DELAY_MS` slows steps so a person can press stop. Metrics exclude it.

**Verifier checks:** schema; every cited snippet exists and shares enough keywords with its claim; answers are
recomputed from a fixed set of formulas (subnet hosts, quorum size, modular arithmetic). No `eval`.

**Local mode is rule-based, not an LLM**, and the UI and README say so. LLM mode swaps the text generation only.
The adapter is one small module that calls the provider's REST API with `httpx` directly (`GEMINI_API_KEY` or
`OPENAI_API_KEY`). No LLM framework or provider SDK is added.
The same verifier judges both. If the LLM fails, we log it and fall back to local.

## 8. Attacks

Each runner is a client of the normal code paths. `blocked` is computed from what the backend did.

| Attack | Steps | Expected result |
|---|---|---|
| Impersonation | ShadowSpoof signs a bid as Atlas with its own key, then replays a real Atlas message | 401 and 409. ShadowSpoof penalised for the forgery; Atlas unchanged |
| Fake reviews | HypeBot and 4 sockpuppets review each other without receipts | All rejected, ring quarantined, HypeBot penalised. Also reports the score with receipts off |
| Bad work | SloppyAuthor takes a probation step and returns fake citations, a wrong answer and a missing field | Rejected, T 0.500 to 0.286, Quill finishes the task |
| Sleeper | 2 honest tasks, then a biased summary that passes every rule | **Expected to get through in local mode.** An operator can file an adverse finding, but one strike leaves it above the threshold, so a person has to terminate it |

The sleeper turns on its third task, not its fourth: inside one probation batch it is certain to get the work, so the
test gives the same result whatever ran before it. Attackers are created fresh each time and use the real HTTP routes.

Report: `attack_type, attempted_action, steps, network_defense_triggered, blocked, explanation, reputation_before,
reputation_after, evidence_event_ids, details`, also stored as an `ATTACK_REPORT` audit event.

## 9. Audit log

`event_hash = SHA256(prev_hash + canonical_event_json)`, written in the same transaction as the change it records.
This detects edits, deletions and reordering inside the chain. It does **not** stop someone with full database access
from rewriting the whole chain or cutting off the end, so `/audit/verify` also accepts an `expected_head` that a
judge can note down earlier.

## 10. API

| Route | Access |
|---|---|
| `GET /health`, `/agents`, `/reputation`, `/topics`, `/runs`, `/runs/{id}`, `/audit`, `/audit/verify`, `/metrics/summary`, `/replay/runs/{id}` | open, read-only |
| `GET /agents/{id}/.well-known/agent-card.json` | open |
| `GET /operator/session` | local UI and scripts only (see section 4) |
| `POST /agents` | self-signed card |
| `POST /discover`, `/messages`, `/reviews` | signed envelope + permission |
| `POST /reputation/adjust` | operator only; a signed agent envelope or `X-Agent-Id` gets 403 + `SECURITY_VIOLATION` |
| `POST /runs` | operator; `{topic, stakes, batch_count}`; `batch_count` 1 to 3, probation only |
| `POST /agents/{id}/pause`, `/resume`, `/terminate`, `/unquarantine` | operator |
| `POST /runs/{id}/resume` | operator |
| `POST /governance/kill-switch`, `/governance/reset-kill-switch` | operator |
| `POST /attacks/impersonation`, `/fake-reviews`, `/bad-work`, `/sleeper-edge`, `/rbac-probe` | operator |
| `POST /replay/simulate`, `/demo/reset`, `/demo/agents` | operator |
| `WS /ws/events?after_seq=N` | open; replays missed events, then streams |

WebSocket message: `{seq, ts, type, actor_id, run_id, body, event_hash}`. It is sent after commit, so the UI never
shows something that was rolled back.

**Demo reset** stops all work, wipes everything except the audit log and used nonces, re-seeds the four agents and runs
2 bootstrap tasks. Metrics count from the last reset.

**Simulator limits.** Each choice stores its inputs and the last evidence and review it could see, so unchanged settings
must reproduce every recorded choice; the output says how many did. It recomputes selection and exclusion from recorded inputs. If another agent would have been
picked, its work never happened, so the output says "outcome unknown".

**Metrics.** All come from SQL over real rows. Local mode shows token cost as "none", not an estimate.

## 11. Commands (Windows PowerShell and Makefile)

`make` is optional. Every target has a PowerShell equivalent, run from the repo root.

| Task | Makefile | PowerShell |
|---|---|---|
| Install backend deps | (none) | `python -m pip install -r backend\requirements.txt` |
| Run tests | `make test` | `cd backend; python -m pytest -q; cd ..` |
| Start backend | (none) | `cd backend; python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000; cd ..` |
| Operator token | (none) | `Get-Content backend\runtime\operator_token` |
| Start everything | `make up` | `docker compose up --build` |
| Stop everything | `make down` | `docker compose down` |
| End-to-end check | `make e2e` | `python scripts\verify_e2e.py` |
