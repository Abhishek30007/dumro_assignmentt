# AgentMesh: working rules

Dumroo Hackathon 2026, Problem 2. Deadline **28 Dec 2026, 7:00 PM IST**.
Design: `docs/PRD.md`, `docs/HLD.md`, `docs/ACTION_PLAN.md`. The hackathon PDF wins over all of them.

## Verify-then-auto-commit gate (set by the user on 27 Dec 2026; replaces the old manual approval)
- Build **one section at a time**, in `docs/ACTION_PLAN.md` order, through Section 7. One commit per section.
- Commit a section without waiting **only if** the full `pytest` suite has 0 failures, every PRD row for the section
  has concrete proof, and the six roles below have run. Section 6 also needs `npm run build` and the UI exercised
  against the live backend. Section 7 also needs `scripts/verify_e2e.py`.
- Before each commit, check `git status`: no `.env`, keys, `.db` files, `backend/runtime/`, `node_modules/` or caches.
- Message: `feat: section <N> <summary>`. Print a short 6-role and PRD summary with test counts and SHA, then go on.
- **Stop and report** if a failure survives 3 focused fix attempts, a requirement conflicts with the HLD in a way it
  does not cover, or Section 7 is committed. Never weaken a test or fake a pass to get a commit.
- Pushing, or changing anything outside this repo, still needs the user's say-so.

## Six roles, every section
1. **Builder:** minimal, readable, strongly typed code for this section only.
2. **Guardrails and Security Auditor:** crypto checks, backend permissions, card sanitising, replay protection, no
   secrets, no outside side effects.
3. **Evaluator and Test Runner:** run real `pytest`; report exact pass/fail counts and measured latency.
4. **Rubric and Reference Judge:** check against `docs/PRD.md` and the PDF rubric.
5. **Hallucination and Fake-Logic Detector:** no hardcoded attack results, no static metrics, no bypassed checks, no
   dead code.
6. **Final Reviewer and AI Log Maintainer:** list changed files, add a candid `AI_LOG.md` entry including mistakes and
   wrong assumptions, then apply the commit gate above.

## Anti-bloat
- "A smaller system that works beats a bigger one that doesn't."
- Modular monolith: Python 3.11+ FastAPI, SQLite (WAL), React + Vite + Tailwind + TypeScript, Docker Compose. No
  Redis, Kafka, Postgres or microservices.
- Core logic stays in small, pure, documented modules: `crypto.py`, `discovery.py`, `reputation.py`, `verifier.py`,
  `governance.py`. The user must be able to explain any line and change it live in under 2 minutes.

## Safety
- Test accounts and made-up data only.
- Agents never contact real people, spend real money or post publicly.
- Never commit API keys or passwords. Use `.env.example`.

## Environment
- Windows PC. Give commands that work in PowerShell/CMD, plus `docker compose`. `make` is optional and not installed.
- Build and test with `LLM_MODE=local` and no keys first. Add live LLM only after local tests pass.
