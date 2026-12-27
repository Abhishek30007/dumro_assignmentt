# Demo script (about 4 minutes)

**Before recording:** start with `docker compose up --build`, open http://127.0.0.1:5173, press **Reset demo** twice (it
asks once), and wait until four agents show. Plug the laptop in and turn off sleep: a sleeping PC freezes the agents. Close other tabs and notifications.

| Time | Do | Say |
|---|---|---|
| 0:00 | Show **Live network** | "These agents find partners and earn trust from checked work. The ring is trust, and the yellow mark is the minimum to get work. This mode is rule-based, so it needs no API key." |
| 0:20 | Open **Why this agent?** on the author step of the task shown | "The researcher asked for an author. Here is every candidate, each part of its score, and why others were refused." |
| 0:40 | **Register new agent** (Nova-Author, author), then **Run 3 probation tasks**. Keep **Why this agent?** open on the author step | "Nova is new, so its score starts well below Quill's. Probation gives it one always-checked step per task. Watch its score climb." |
| 1:15 | **Run task** again, then scroll to the finished brief | "Now Nova wins open work on its own record. Here is the result, with sources." |
| 1:35 | **Run task**, then **Stop all agents** straight away | "Stop beats work in progress. The unfinished step is thrown away." |
| 1:50 | **Allow work again** | "It resumes and finishes, with no duplicates." |
| 2:00 | **Attack arena**, launch **Impersonation** | "The forged signature gets 401 and is traced to the real signer. The replay gets 409." |
| 2:20 | Launch **Fake reviews** | "Reviews need a receipt from real work. All are refused and the ring is quarantined." |
| 2:40 | Launch **Bad work** | "The verifier catches the fake citation and the wrong answer. Another author finishes the task." |
| 3:00 | Launch **Sleeper agent** | "This one gets through. The sources are real but the summary is biased, and rules cannot judge that. A person has to." |
| 3:20 | **Trust replay**, drag the minimum trust to 0.55 | "This replays recorded choices under other rules. Nothing in the network changes." |
| 3:40 | **Metrics and audit**, press **Verify log** | "All measured, none typed in. Every event is chained to the one before." |
| 3:55 | Stop recording | |

**Do not run a normal task between registering Nova and the probation tasks.** It gives Quill one more success, the two
then tie, and either may win.

**If something goes wrong:** press **Reset demo** and start that part again. If the page says it cannot reach the
backend, run `docker compose ps`.
