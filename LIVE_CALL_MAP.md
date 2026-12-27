# Live call map: change any rule in under 2 minutes

Files are in `backend/app/`. Each edit marked "tried" was made on a scratch copy and the named tests were run.
After an edit, restart the backend: `docker compose up -d --build backend`, or Ctrl+C and start uvicorn again.
Run the quick tests with `cd backend; python -m pytest -q tests/test_discovery_math.py tests/test_reputation_math.py tests/test_verifier.py tests/test_governance.py`.

A failing test after a rule change is expected when that test pins the old rule. Say so, then update the number.

| "Can you change..." | Where | Edit | What fails, or what to know |
|---|---|---|---|
| Minimum trust to get work | no code | `$env:TRUST_THRESHOLD = "0.40"`, then restart | Keep it at or below 0.50. New agents start there, so a higher value locks everyone out |
| Penalty for bad work | no code | `$env:BAD_WORK_PENALTY = "5"`, then restart | Affects new penalties only |
| How the score is weighted | `discovery.py`, `WEIGHTS` | Change the four numbers; keep the sum at 1 | Tried: 5 tests that pin the scores |
| Every partner needs a different owner | `discovery.py`, `exclusion_reasons` | Delete `req.capability == "verify" and` | Tried: 1 test. Works because all seeded owners differ |
| Failures fade with time too | `reputation.py`, `skill_trust` | `beta += ev.weight * math.exp(-delta * max(ev.age_days, 0.0))` | Tried: 1 test. Explain the danger: a bad agent can wait its way back |
| Stop using an agent after 1 crash | `config.py`, `breaker_failures` | `2` to `1` | Tried: none fail |
| Paused agents may finish their step | `governance.py`, `may_work` | `if agent_status not in ("active", "paused"):` | Tried: 1 test |
| How old a message may be | `crypto.py`, `FRESHNESS_WINDOW_S` | `60` to `10` | Tried: 1 test |
| How many fake accounts make a ring | `reputation.py`, `MIN_CLIQUE_SIZE` | `3` to another number | Smaller finds more, with more false alarms |

## Add a topic with a new kind of question (tried, all pass)

1. `verifier.py`, in `FORMULAS`: `"crash_replicas": (lambda f: 2 * f + 1, {"f": (0, 100)}),`
2. `agents.py`, in `QUESTION_TEXT`: `"crash_replicas": "How many replicas survive {f} crash faults?",`
3. `corpus.json`: copy a topic and change it. It needs 3 to 8 snippets and exactly 3 questions.

It appears in the UI after a restart, and the tests pick it up by themselves.

## Questions to expect

| Question | Short answer | Show |
|---|---|---|
| Who picks the partner? | An agent signs the request and the registry ranks. The agent cannot hand-pick a friend | `matchmaker.py`, `discover` |
| What stops a replay? | Each message carries a one-time number, saved when first used | `registry.py`, near `keep_nonce` |
| What if the verifier lies? | The platform repeats the checks and penalises the verifier | `pipeline.py`, `PLATFORM_RECHECK` |
| Why not only EigenTrust? | It scores who vouches for whom, not whether work was right. It is 25% of the score | `reputation.py`, `eigentrust` |
| How do you know stop always wins? | The check and the save share one database transaction | `pipeline.py`, second `may_work` check |
| What can you still not stop? | Subtle bias, a banned agent with a new key, and someone who controls the database | The sleeper report |
