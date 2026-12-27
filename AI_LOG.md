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
- **Evidence:** docs only, no code or tests. Commit: pending approval.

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
  over 200 requests, two runs: p50 about 11 ms, p95 16.06 ms and 13.24 ms. Commit: pending approval.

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
  and I have not found the cause. Commit: pending approval.
