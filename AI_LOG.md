# AI Log

What we used AI for, what it got wrong, and what we changed or rejected. One entry per section. Feeds the one-page
`DESIGN_AND_AI_LOG.md`.

Template:

    ## Section N: title
    - Used AI for:
    - Got wrong or assumed wrongly:
    - Changed or rejected:
    - Evidence: tests, commit

---

## Section 0: Design docs

- **Used AI for:** the build brief, requirements, architecture and plan. A throwaway script checked the trust numbers.
- **Problems found in the AI-assisted brief, and how each was resolved:**
  - **Newcomer cold start contradiction.** The brief said newcomers cannot beat proven agents, and also that a new
    agent must take over at once. Both cannot be true unless reputation is typed in. Resolved with *probation
    work*: a `probation` run gives one step to a newcomer, always verified. The handover table in HLD section 6 shows
    the newcomer winning after 3 verified tasks with no hand-set scores.
  - **Penalty decay loophole.** It decayed all history, so a penalised agent could wait its way back to 0.50, above
    the 0.45 threshold. Resolved: only successes decay; penalties stay.
  - **Fake-review framing attack.** It penalised whoever the fake reviews praised, so an attacker could ruin a rival
    by praising it. Resolved: the subject is penalised only if its own signature is inside the ring or it shares
    the ring's owner.
  - An orchestrator chose the agents. The PDF asks for an agent to find its partner. Agents now sign their own
    discovery requests.
  - It said a hash chain proves "zero tampering". It does not stop a full rewrite or a cut-off end. Claim narrowed,
    and `expected_head` added.
- **Review round (user feedback before Section 1):** seeded agents had no stated owners, so the verifier-owner
  independence rule could have removed the only verifier; failover during probation was unspecified and could have
  handed a failed newcomer's step to another newcomer; the operator route rule did not say what happens to a signed
  agent envelope that also has a token. All three now explicit in the HLD, plus `batch_count`, an httpx-only LLM
  adapter, and PowerShell commands next to every Makefile target.
- **Rejected:** simulated token cost in local mode, because it would be a made-up metric.
- **Evidence:** docs only, no code or tests.

## Section 1: Identity, crypto, database, permissions, audit

- **Used AI for:** writing `crypto.py`, `db.py`, `audit.py`, `registry.py`, `seed.py`, `main.py` and 47 tests.
- **Got wrong or assumed wrongly:**
  - The HLD said card control characters are *removed*. That breaks the card signature, because the stored card
    would no longer be what the agent signed. Changed to *reject* (Unicode `Cc` and `Cf`, which also catches
    zero-width and bidi-override characters), and the HLD now says so.
  - The first draft created the app at import time (`app = create_app()`), so importing it in tests would have
    written keys and a database into `backend/runtime/`. Switched to uvicorn's `--factory` mode.
  - The first draft checked the nonce before the route's allowed actions. An attacker could then replay a victim's
    real message at the wrong route and burn its nonce. Action check moved before the nonce insert; the HLD now
    lists the 400.
  - A test helper used the card name as a key filename, and a name holding a control character crashed on Windows.
    The bug was in the test, not the product. Fixed the helper.
  - I added `discover` and `review` to the action-to-permission table before any route used them. Removed as
    dead code; Section 2 adds them with their routes.
- **Deliberately partial:** `POST /reputation/adjust` enforces the full access boundary (403 for agents, 401 for
  a missing or wrong token, all audited), but returns 501 for a real operator until Section 2 adds the maths. Forgery
  attribution is recorded in the audit event (`attributed_signer`); the reputation *penalty* for it lands in Section 2.
- **Evidence:** `cd backend; python -m pytest -q` gives 47 passed. Measured latency of an accepted `POST /messages`
  over 200 requests, two runs: p50 about 11 ms, p95 16.06 ms and 13.24 ms.

## Section 2: Reputation and discovery

- **Used AI for:** `reputation.py` and `discovery.py` (pure), `trust.py`, `reviews.py`, `config.py`, routes
  `POST /discover`, `POST /reviews`, `GET /reputation`, the operator path of `POST /reputation/adjust`, and 52 new
  tests (99 total).
- **Got wrong or assumed wrongly:**
  - **The handover table was not reproducible from the HLD alone.** It came from a throwaway script that no longer
    exists, and the HLD did not say how reviews or R were modelled. Before coding I rebuilt the scenario and found the
    assumptions that give the table exactly: every pair in a verified run reviews each other through receipts;
    R is the plain success rate (0.5 with no attempts), not a Laplace-smoothed one; S is 0.5. The HLD said "smoothed";
    it now says what the code does.
  - **Probation slot went to the wrong agent.** My first rule gave the slot to the highest-scoring agent with fewer
    than 3 successes. After 2 bootstrap tasks the team itself qualifies, so Quill won the "newcomer" slot and a real
    newcomer would never have got work. Found by an API test, not by review. Fixed: the slot goes to the
    least-proven newcomer. HLD updated.
  - **Anchor chosen by name.** My first draft found the anchor with `WHERE name = 'Vera-Verifier'`. Names are not
    unique, so anyone registering that name would have become pre-trusted. Fixed before any test ran: the anchor is
    pinned by `agent_id` in `system_state` at seeding, with a regression test.
  - **Detector input.** A detector over *all* reviews would flag an honest team running without the anchor (Atlas,
    Quill, Juno all signed up in the same second). It now reads only review attempts that had no valid receipt.
  - **Two tests assumed the ring is flagged in one go.** It is flagged once 3 members connect, and the rest are
    caught in the same step by the shared-owner rule. The code was right and the tests were wrong. Also, Juno is
    a "newcomer" author too, which broke a probation test until Juno was paused in it.
  - The HLD's "one honest endorsement raised its leader to 0.08" came from a setup I can't recover. The test setup
    gives 0.171. The HLD now quotes the tested number.
- **Deliberately partial:** `issue_receipts` and `record_attempt` have no caller yet besides tests; the Section 3
  pipeline calls them. Quarantine has no undo route yet (governance, Section 3). The detector cannot see a ring with
  different claimed owners and spread-out sign-ups (tested as a known gap); receipts and EigenTrust still hold there.
- **Evidence:** `cd backend; python -m pytest -q` gives 99 passed. `/discover` with 50 agents, n=60: scoring
  p50 9.1 ms, p95 14.1 ms (target under 50 ms); full HTTP round trip through TestClient p95 46.2 ms. Accepted
  `POST /messages` p95 was 25 to 29 ms this session, against 13 to 16 ms in Section 1. That route is unchanged,
  and I have not found the cause.

## Section 3: Pipeline and self-healing

- **Process change:** the user replaced per-section approval with a verify-then-auto-commit gate (`CLAUDE.md`).
- **Used AI for:** `pipeline.py`, `matchmaker.py`, `agents.py`, `verifier.py`, `governance.py`, `control.py`, `llm.py`,
  `corpus.json`, the run and stop routes, and 74 new tests.
- **Got wrong or assumed wrongly.** The first draft of the pipeline ran the happy path but had these bugs. A read-through
  before testing found most of them:
  - **A hostile output could strand a run.** A list where the verifier expected a string raised `TypeError`, and the run
    stayed `running` for ever. Fixed; a test now puts 11 odd values at every position of a deliverable.
  - **Pausing the researcher after it delivered failed the whole run**, because it could no longer sign the request for
    an author. Its step is now given back and another agent redoes it.
  - **Any agent could burn a newcomer's probation slot** by calling `/discover` with that run's ID. The slot now counts
    as used only when the chosen newcomer has attempted work.
  - **Kill-switch race.** A reset arriving just before the worker marked the run `halted` stranded it. The write now
    re-checks the switch in the same transaction. Two workers on one run could also fail it; there is now a lock per run.
  - **Three probation runs did not hand over.** "Fewest successes first" gave run 2 to the idle backup, not the newcomer.
    Inside a batch the newcomer that passed the previous run now keeps the slot.
  - The stop routes exposed a private `_action` query parameter, so `/pause?_action=terminate` terminated. Removed.
  - The LLM timeout (20 s) was longer than the step timeout (10 s), so a slow provider counted as a crashed agent instead
    of falling back to local. Now 8 s.
  - The default LLM names came from the model's memory and were at or near retirement in the providers' docs. Updated.
    **No live LLM call has been made**; the adapter is tested against a fake transport only.
  - New columns on `runs` broke 7 Section 2 tests that inserted rows by position. Fixed the tests' SQL.
  - **Two of my new tests were wrong, not the code.** One expected a finish when two of four agents cheat, but no
    independent verifier is left, so the run correctly fails. The other added an extra standard run, which made an exact
    tie that latency jitter decided.
- **Known limits:** the handover after 3 probation tasks holds from a fresh reset; if the incumbent has done extra work,
  the newcomer needs more. A crash between completing a run and sending its reviews loses those reviews (E only, not T).
- **Evidence:** 173 passed, 0 failed (`cd backend; python -m pytest -q`; run as parallel groups). `/discover` with 50
  agents, n=60: scoring p95 15.6 ms, full request p95 45.9 ms. `POST /messages`, n=200: p95 25.9 ms.

## Section 4: Attacks

- **Used AI for:** `attacks.py`, the `/attacks/*` and `/operator/session` routes, `scripts/run_attacks.py`, 11 tests, and a
  security pass over every route.
- **Design choice:** attackers are plain HTTP clients of our own app, with no token. `blocked` is computed. One test
  switches each defence off in turn and checks that the report then says the attack got through.
- **Got wrong or assumed wrongly:**
  - **Evidence was incomplete.** The first impersonation report left out the replay, because that event names only the
    victim. All tests passed; reading the live CLI output showed it. Evidence now uses the audit number the backend
    returns with each refusal, and a test pins it.
  - **The planned sleeper test was not repeatable.** Three honest tasks and then a fourth in open competition depends on
    how much work the incumbent has done. It now turns on its third task, inside one probation batch. HLD updated.
  - The sleeper would have stayed in the network and kept winning real work after the test. The operator now
    terminates it at the end, and the report says so.
- **Security pass:** a test lists every POST route from the OpenAPI spec and checks that all but the four agent routes
  refuse anonymous callers (401) and signed agents (403). Added a host-name allow-list against DNS rebinding.
  **Known limit:** any program on the same machine can fetch the operator token; it is not a login.
- **Results:** impersonation, fake reviews and bad work blocked (attacker trust 0.500 to 0.286 each; the review ring
  quarantined). **The sleeper got through**: its biased notes were accepted, and one strike left it at 0.500.
- **Evidence:** 184 passed, 0 failed, plus a live CLI run of all five.

## Section 5: Replay, metrics, event stream, reset

- **Used AI for:** `replay.py` (pure), `metrics.py`, `demo.py`, `WS /ws/events`, the reset, registration, simulator and
  metrics routes, and 21 tests.
- **Got wrong or assumed wrongly:**
  - **Section 2 did not record enough to replay penalties.** It stored each candidate's finished T and E, so a different
    penalty or anchor weight could not be recomputed. Each choice now also stores the last evidence and review it could
    see. With unchanged settings the replay must reproduce every recorded choice, and the API reports how many did.
  - My first percentile code was a one-line trick nobody could explain in a live call. Rewritten as plain nearest-rank.
  - `uvicorn` alone cannot serve WebSockets. The `websockets` package happened to be installed here, so a fresh clone
    would have failed. Added to `requirements.txt`.
  - The event stream first looked like it needed a broadcast queue. Rejected: reading committed rows by sequence number
    is simpler and cannot miss an event or show one that was rolled back. The cost is up to 0.2 s of delay.
- **Choices:** the demo reset never erases the audit log. Metrics with no data show nothing rather than a placeholder.
- **Evidence:** 205 passed, 0 failed. `/discover` with 50 agents, n=60: scoring p95 14.3 ms.

## Section 6: Judge UI

- **Used AI for:** the whole React UI (four tabs, control bar, live event hook). Every number comes from the API.
- **Checked by:** driving Chrome against a live backend: run, probation batch, register, pause, resume, terminate, lift
  quarantine, stop and allow, reset, all five attacks, replay slider, rule sliders, log filter and verify. Also stopped
  the backend mid-session to see the error state and reconnect. Phone width checked in a 390 px frame. There are no
  automated UI tests.
- **Got wrong or assumed wrongly:**
  - **Pressing stop used up agents (backend bug from Section 3).** Work thrown away by the kill switch counted as a failed
    try, so after a resume the same agent was skipped for that step, and a newcomer lost its probation slot. Watching a
    stopped run resume in the UI showed it; 205 tests had not. Fixed, with 2 new tests.
  - That fix made the UI wrong in turn: one agent chosen twice for a step showed its last result on both rows.
  - The first layout overflowed by 16 px at phone width, and the audit badge kept saying "intact" after new events.
  - "The log was changed" was shown for a mistyped hash, which claims too much. It now says the check failed and why.
- **Evidence:** 207 passed, 0 failed; `npm run build` passes. `/discover` with 50 agents, n=60: scoring p95 13.0 ms,
  full request p95 49.4 ms, which is close to the 50 ms goal on this PC.

## Section 7: Docker and submission pack

- **Used AI for:** both Dockerfiles, `docker-compose.yml`, the nginx proxy, `scripts/verify_e2e.py`, `README.md`, the
  one-pager, the demo script and the live call map.
- **Got wrong or assumed wrongly:**
  - The proxy was first planned to send a fixed `localhost` host name to the backend. That would have switched off the
    host allow-list from Section 4, so it passes the browser's own host name instead.
  - **Two of the planned live-call edits did not work when tried on a scratch copy.** One used a field that does not
    exist. The other added a topic with 2 snippets when the verifier needs 3. The map now lists tried edits.
  - The planned "raise the threshold to 0.60" example would have locked out every new agent, since they start at 0.50.
  - **The first end-to-end script and demo script were a coin flip.** Both ran a normal task before the three probation
    tasks. That leaves the two authors with equal records, so tiny timing differences pick the winner. It passed once and
    failed on the next run. We had met this same tie in Section 3 and forgot it. Both now skip that task, and the script
    compares the recorded scores instead.
  - During a batch the UI showed the last task, empty, instead of the one being worked on. Fixed.
  - A browser leaving in the middle of an event printed an error trace in the backend log. Harmless, now handled.
  - One end-to-end run timed out with a task stuck for 17 minutes. It looked like a deadlock. The Windows power log showed
    the PC had gone to sleep at those exact seconds, and the task finished correctly after waking. No code was changed.
- **Not checked:** Docker Desktop was not running on this PC, so the images were never built or started here. Only
  `docker compose config` was checked. The end-to-end script ran against the same production UI build and backend
  without Docker. The live AI model path has never been called with a real key.
- **Evidence:** 207 passed, 0 failed. `verify_e2e.py`: 25 of 25 checks passed twice in a row, from a clean copy with a
  new Python environment and `npm ci`. `/discover` with 50 agents: scoring p95 13 to 17 ms, but the full request p95 was
  44 to 61 ms across runs, so the 50 ms goal is not always met end to end. The one-pager prints on one A4 page. Secret scan of all tracked files and history: clean.

## Final check: Docker, on 28 Dec

- **Used AI for:** checking every PRD row again from a fresh clone, now with Docker running.
- **Closes the Section 7 gap:** both images build and start. `verify_e2e.py` passed 25 of 25 checks against the containers.
  The three attack commands, a backend restart that kept its data, and all four UI tabs also worked.
- **Got wrong or assumed wrongly:** the ports were fixed at 8000 and 5173. Another project on this PC already uses 8000,
  so `docker compose up` would have failed here, and could for a judge too. Checking only the config file had not shown
  it. Both ports can now be changed with `BACKEND_PORT` and `UI_PORT`, and the UI error no longer names a port.
- **Still not checked:** the live AI model path with a real key.
