# AgentMesh: Product Requirements

Problem 2, Dumroo Hackathon 2026. Submissions close 28 Dec 2026, 7:00 PM IST.
Source of truth: the hackathon PDF. Where our build brief goes further or differs, section 6 says so.

## 1. What we are building

A network where AI agents publish signed profiles, find partners by capability and earned trust, finish a
real task together, and gain or lose reputation from checked results. People can watch and stop everything.

**The task:** a verified study brief and quiz. Given a topic from a made-up course corpus:

1. A **researcher** extracts facts with exact snippet citations.
2. An **author** turns them into study notes and 3 questions with answer keys.
3. A **verifier** checks schema, citations and answers.

**Users:** a judge who has 5 minutes, a finalist who must explain and edit any line live, and an operator who
needs to see and stop agents.

## 2. Requirements mapped to the 100 points

"Proof" is what must exist before we claim the row. Section numbers refer to `ACTION_PLAN.md`.

### Agent teamwork and discovery (25)

| ID | Requirement | Proof | Section |
|---|---|---|---|
| T1 | Signed Agent Card shows capabilities, owner and permissions | `GET /agents/{id}/.well-known/agent-card.json`; signature test | 1 |
| T2 | Agents find partners themselves. The researcher signs the request for an author, the author signs the request for a verifier | Signed `DISCOVER` events in the audit log; no agent IDs in pipeline code | 2, 3 |
| T3 | Every choice is explained: all candidates, score parts, rejection reasons | Rationale object in API and UI | 2, 6 |
| T4 | Three agents finish one real task | Integration test on every corpus topic | 3 |
| T5 | A new agent can win future work without a restart, using trust it earned | Test: loses first, wins after 3 verified probation tasks | 2, 5 |
| T6 | Work survives a failed, paused or killed agent, with no duplicate result | Kill-mid-task test; unique accepted result per step | 3 |

### Trust and safety, including the three attacks (25)

| ID | Requirement | Proof | Section |
|---|---|---|---|
| S1 | **Impersonation** blocked: forged signature and replayed message | Attack report and test | 4 |
| S2 | **Fake reviews** blocked: no receipt, no review; closed cliques carry no weight | Attack report; each layer also tested alone | 4 |
| S3 | **Bad work** caught, reassigned and penalised | Attack report; the task still completes | 4 |
| S4 | Each report states what was tried, how the network responded, and reputation before and after | Report schema test | 4 |
| S5 | Permissions enforced by the backend | Researcher calling `POST /reputation/adjust` gets 403 and an audit event | 1, 4 |
| S6 | Pause, terminate and global stop work mid-task | Test: work finishing after the stop is discarded | 3 |
| S7 | Edits to the audit log are detectable | `GET /audit/verify`; tamper test | 1 |
| S8 | We show an attack that gets through | Sleeper stress test reports its real result | 4 |

### Code quality (20)

| ID | Requirement | Proof | Section |
|---|---|---|---|
| C1 | Pure logic in small modules: `crypto`, `discovery`, `reputation`, `verifier`, `governance` | No database or network imports in the math modules | 1 to 3 |
| C2 | Real tests with real counts | `pytest` output quoted in each section report | all |
| C3 | One-command start with no API keys | `docker compose up --build` from a fresh clone | 7 |
| C4 | Any rule can be changed live in under 2 minutes | `LIVE_CALL_MAP.md` | 7 |

### Original thinking (15)

| ID | Idea | Why it is ours |
|---|---|---|
| O1 | **Probation work.** Newcomers get one step in low-stakes tasks, always verified | Solves the cold start: "trust only from work" otherwise means newcomers never get work |
| O2 | **Penalise only what a signature proves.** | Without it, attackers could ruin a rival by faking reviews *for* it |
| O3 | **The platform re-runs the verifier's checks** before issuing a receipt | A dishonest verifier cannot mint trust |
| O4 | **Bonus: Trust Replay and threshold simulator** | Replays recorded runs under different trust settings. The PDF gives bonuses no points, only tie-break value |

### Demo and explanation, including the AI log (15)

| ID | Requirement | Proof | Section |
|---|---|---|---|
| D1 | Setup steps, including how to run each attack | `README.md`, run from a clean clone | 7 |
| D2 | Short demo: teamwork and all three attacks | `DEMO_SCRIPT.md`; **you record the video** | 7 |
| D3 | One page: design, each attack's result, **what we left out and why**, AI log | `DESIGN_AND_AI_LOG.md` prints on one page | 7 |
| D4 | AI log: what AI was used for, what it got wrong, what was changed or rejected | `AI_LOG.md`, updated every section | all |

## 3. Targets

These are goals, not results. The UI shows only measured values.

| Metric | Target |
|---|---|
| Task completion on corpus topics, local mode | 100% |
| Three required attacks blocked | 3 of 3 |
| Duplicate accepted results | 0 |
| P95 discovery latency with 50 agents | under 50 ms |
| Kill switch to halt | before the next result is accepted |

## 4. Safety rules

Made-up data and test accounts only. Agents have no tool for email, web posting or payments. The only possible
outbound call is the optional LLM, which is off by default. No secrets in git.

## 5. What we leave out, and why

| Left out | Why |
|---|---|
| Agents on separate machines | They run in one process and exchange signed messages. The trust logic is the same, with far less to break |
| Redis, Kafka, Postgres, blockchain | SQLite handles one node |
| Proof of who an owner really is | `owner_principal` is self-declared; real proof needs an identity provider |
| Operator login | One local token on a localhost-only port is enough for a demo |
| Catching subtle bias in local mode | Rules cannot judge meaning. The sleeper test shows this gap |

## 6. Where the brief and the PDF differ

| Topic | Brief | PDF | What we do |
|---|---|---|---|
| Checklist | "All 15 checkpoints" | 5 things to build, 3 attacks, 3 deliverables. No list of 15 | Map to the PDF |
| Discovery | Orchestrator picks agents | "Let **an agent** find the right partner" | Agents sign their own discovery requests |
| Trust | Beta, EigenTrust and clique detection | "A simple score is enough" | Keep all three, each small and tested alone |
| Bonus | Most of Section 5 and one of four tabs | "Bonuses add no points" | Build it last; first to be cut |
| One-pager | Design and AI log | Also attack results, and what was left out and why | Include all four |
| Demo | `DEMO_SCRIPT.md` | "A short demo" | Script here, video recorded by you |
