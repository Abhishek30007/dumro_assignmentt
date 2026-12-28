# AgentMesh: design and AI log

**What it does.** Agents publish signed profiles, find each other, and make a study brief with a quiz. The researcher
signs a request for an author, and the author signs one for a verifier. The network ranks candidates and records why each
was chosen or refused. No code names a partner. The default agents are rule-based, not an AI model.

**How trust works.** Every agent has an Ed25519 key, and every message is signed and usable once. Skill trust is
(2 + successes) / (4 + successes + 3 × failures), so a newcomer has 0.50. Below 0.45 it gets no work. Successes fade with
time; failures do not. Only checked work changes skill trust. The platform repeats the verifier's checks, so a lying
verifier cannot hand out trust. Reviews need a receipt from a finished task and count only as a smaller, separate score.

**Our own idea: probation work.** If trust comes only from work, newcomers never get any. A probation task gives one
always-checked step to a newcomer. In our demo, three are enough to beat an incumbent with two; a longer record takes longer to pass.

**Stopping agents.** People can pause or terminate one agent or stop all. The check shares a database transaction with
saving the result, so late work is thrown away. Agents calling operator routes get 403 and an audit entry.

| Attack | Result | How the network responded | Attacker's trust |
|---|---|---|---|
| Impersonation | Blocked | Forged signature refused (401) and traced to the real signer; replay refused (409) | 0.500 to 0.286 |
| Fake reviews | Blocked | No receipts, so all refused; the ring of 5 accounts found and quarantined | 0.500 to 0.286 |
| Bad work | Blocked | Fake citation and wrong answer caught; another author finished the task | 0.500 to 0.286 |
| Sleeper (our extra) | **Got through** | Biased notes with real citations passed every rule. A person had to step in | 0.500 at registration → 0.714 after 3 accepted tasks (the third biased) → 0.500 after 1 operator finding |

**Left out, and why**

- **Agents on separate machines:** they share one process and exchange signed messages. Same trust logic, less to break.
- **Proof of who an owner is, and operator login:** both need an identity provider. Ports are open to this computer only.
- **Judging bias:** rules cannot do it. Using a second AI model as judge is the next step we would try.
- **Redis, Postgres, blockchain:** SQLite with a hash-chained log is enough for one computer. The chain shows edits, but
  not a full rewrite by someone who controls the database.

**AI log.** We used Claude Code for the design, code, tests and documents. The full log, by section, is in `AI_LOG.md`.

| What AI got wrong | How it was found | What changed |
|---|---|---|
| Newcomers could never win work, yet had to take over | Checking the brief's rules against each other | Probation work |
| Praising a rival with fake reviews would get the rival punished | Design review | Only accounts proven to be in the ring are punished |
| A replay sent to the wrong route used up the victim's real message | Security review | The route is checked before the message is marked used |
| The impersonation report left out the replay | Reading live output; tests had passed | Evidence uses the log number of each refusal |
| Pressing stop counted as the agent's failure | Watching a stopped task in the UI; 205 tests had passed | Stopped work no longer counts, with 2 new tests |

**Rejected from AI:** an orchestrator that picks agents, invented token costs, and a claim that the log proves "zero tampering".

**Checked:** 207 tests pass. With 50 agents, 95% of rankings took under 20 ms. The full signed request took
44 to 61 ms at that level across runs, so our 50 ms goal is not always met. We tested the optional AI model
path with a fake provider only, never a live key.
