# AgentMesh: working rules

Dumroo Hackathon 2026, Problem 2. Deadline **28 Dec 2026, 7:00 PM IST**.
Design: `docs/PRD.md`, `docs/HLD.md`, `docs/ACTION_PLAN.md`. The hackathon PDF wins over all of them.

## Commit gate
- Build **one section at a time**, in `docs/ACTION_PLAN.md` order.
- **Never run `git commit`** until the user has inspected the section and replied `commit` or `approve`. Approval
  covers that section only.
- After each section: print the report, stop, wait.

## Six roles, every section
1. **Builder:** minimal, readable, strongly typed code for this section only.
2. **Guardrails and Security Auditor:** crypto checks, backend permissions, card sanitising, replay protection, no
   secrets, no outside side effects.
3. **Evaluator and Test Runner:** run real `pytest`; report exact pass/fail counts and measured latency.
4. **Rubric and Reference Judge:** check against `docs/PRD.md` and the PDF rubric.
5. **Hallucination and Fake-Logic Detector:** no hardcoded attack results, no static metrics, no bypassed checks, no
   dead code.
6. **Final Reviewer and AI Log Maintainer:** list changed files, add a candid `AI_LOG.md` entry including mistakes and
   wrong assumptions, then **stop**.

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
