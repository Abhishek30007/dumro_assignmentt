import { useEffect, useState } from "react";
import { get, operate, type Attempt, type Discovery, type Event, type Reputation, type Run } from "./api";
import type { Network } from "./useNetwork";
import { Button, ConfirmButton, describe, Notice, pct, plural, Seal, Status, topTrust, useAction } from "./ui";

export type Name = (id: string | null) => string;
const STEP_NAMES = ["Research", "Author", "Verify"];
const PARTS = [
  { key: "T", label: "Skill trust", color: "#257de0" }, { key: "E", label: "Network trust", color: "#f47230" },
  { key: "R", label: "Reliability", color: "#00b894" }, { key: "S", label: "Speed", color: "#f2a600" },
] as const;

export function NetworkTab({ network, events, name, refresh }: {
  network: Network; events: Event[]; name: Name; refresh: () => Promise<unknown>;
}) {
  const [picked, setPicked] = useState<string | null>(null);
  const [runId, setRunId] = useState<string | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [runError, setRunError] = useState<string | null>(null);
  const known = (id: string | null) => network.runs.some((r) => r.run_id === id);
  // Unless a task was picked, follow the one that is working now. In a batch that is not the newest one.
  const active = events.findLast((e) => e.run_id && known(e.run_id))?.run_id;
  const shownId = (known(runId) ? runId : active ?? network.runs[0]?.run_id) ?? null;
  const progress = events.findLast((e) => e.run_id === shownId)?.seq;

  useEffect(() => {
    if (!shownId) { setRun(null); return; }
    let stale = false;
    get<Run>(`/runs/${shownId}`).then(
      (r) => { if (!stale) { setRun(r); setRunError(null); } },
      (e) => { if (!stale) setRunError(e.message); });
    return () => { stale = true; };
  }, [shownId, progress]);

  const agent = network.reputation.find((a) => a.agent_id === picked) ?? network.reputation[0];
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-5 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)]">
      <div className="space-y-5">
        <Graph network={network} run={run} picked={agent?.agent_id} onPick={setPicked} name={name} />
        {agent && <AgentDetails rep={agent} network={network} refresh={refresh} />}
      </div>
      <div className="space-y-5">
        <Controls network={network} onRun={setRunId} refresh={refresh} />
        <section className="rounded-lg bg-white p-4">
          <div className="mb-3 flex flex-wrap items-center gap-3">
            <h2 className="text-lg font-bold">What happened</h2>
            {network.runs.length > 0 && (
              <select aria-label="Task to show" value={shownId ?? ""} onChange={(e) => setRunId(e.target.value)}
                className="ml-auto max-w-full rounded-md border border-line bg-white px-2 py-1 text-sm">
                {network.runs.map((r, i) => (
                  <option key={r.run_id} value={r.run_id}>
                    {i === 0 ? "Latest: " : ""}{network.topics[r.topic] ?? r.topic}, {r.stakes}, {r.status}
                  </option>))}
              </select>)}
          </div>
          {runError && <Notice>{runError}</Notice>}
          {!shownId ? <p className="text-soft">No tasks yet. Run one above.</p>
            : !run ? <p className="text-soft">Loading the task</p>
            : <RunView run={run} events={events} name={name} />}
        </section>
      </div>
    </div>
  );
}

function Graph({ network, run, picked, onPick, name }: {
  network: Network; run: Run | null; picked?: string; onPick: (id: string) => void; name: Name;
}) {
  const out = (r: Reputation) => r.status === "quarantined" || r.status === "terminated";
  const inside = network.reputation.filter((r) => !out(r));
  const outside = network.reputation.filter(out);
  const threshold = network.health.params.trust_threshold;
  const W = 560, H = 400;
  const size = inside.length > 9 ? 56 : 76;
  const at = new Map(inside.map((r, i) => {
    const a = (i / inside.length) * 2 * Math.PI - Math.PI / 2;
    return [r.agent_id, [W / 2 + 200 * Math.cos(a), H / 2 - 12 + 135 * Math.sin(a)] as const];
  }));
  // Real signed partner requests in the run being shown: who asked, and whom the network chose.
  const links = (run?.discoveries ?? []).filter((d) => at.has(d.requester_id) && d.selected_id && at.has(d.selected_id));
  return (
    <section className="rounded-lg bg-white p-4">
      <h2 className="text-lg font-bold">Agents</h2>
      <p className="max-w-prose text-sm text-soft">
        Each ring fills with earned trust. The yellow notch is the minimum needed to get work. Lines show who asked for
        whom in the task on the right.
      </p>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full">
        <defs>
          <marker id="tip" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0 0L10 5L0 10z" fill="var(--color-blue)" />
          </marker>
        </defs>
        {links.map((d, i) => {
          const [x1, y1] = at.get(d.requester_id)!, [x2, y2] = at.get(d.selected_id!)!;
          const len = Math.hypot(x2 - x1, y2 - y1) || 1, gap = size / 2 + 5;
          const dx = ((x2 - x1) / len) * gap, dy = ((y2 - y1) / len) * gap;
          return <line key={i} x1={x1 + dx} y1={y1 + dy} x2={x2 - dx} y2={y2 - dy} stroke="var(--color-blue)"
            strokeWidth={2.5} strokeDasharray={d.mode === "probation" ? "7 5" : undefined} markerEnd="url(#tip)" />;
        })}
        {inside.map((r) => {
          const [x, y] = at.get(r.agent_id)!;
          const pick = () => onPick(r.agent_id);
          return (
            <g key={r.agent_id} transform={`translate(${x - size / 2} ${y - size / 2})`} role="button" tabIndex={0}
              aria-label={`${r.name}, ${r.status}`} aria-pressed={picked === r.agent_id} onClick={pick}
              onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } }}
              className="cursor-pointer">
              {picked === r.agent_id && <circle cx={size / 2} cy={size / 2} r={size / 2 + 3} fill="var(--color-wash)" />}
              <Seal trust={topTrust(r)} threshold={threshold} size={size} stopped={r.status !== "active"} />
              <text x={size / 2} y={size + 15} textAnchor="middle" fontSize={13} fontWeight={600} fill="var(--color-ink)"
                stroke="#fff" strokeWidth={4} paintOrder="stroke">
                {r.name}{r.status === "paused" ? " (paused)" : ""}
              </text>
            </g>);
        })}
      </svg>
      {outside.length > 0 && (
        <p className="text-sm text-soft">Removed from the network:{" "}
          {outside.map((r) => (
            <button key={r.agent_id} onClick={() => onPick(r.agent_id)} className="mr-2 text-ink underline decoration-line">
              {name(r.agent_id)} ({r.status})
            </button>))}
        </p>)}
    </section>
  );
}

function AgentDetails({ rep, network, refresh }: { rep: Reputation; network: Network; refresh: () => Promise<unknown> }) {
  const agent = network.agents.find((a) => a.agent_id === rep.agent_id);
  const { busy, error, run } = useAction();
  const act = (what: string) => run(what, async () => { await operate(`/agents/${rep.agent_id}/${what}`); await refresh(); });
  if (!agent) return null;
  return (
    <section className="rounded-lg bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-2 text-lg font-bold">{agent.name}</h2>
        <Status value={agent.status} />
        <div className="ml-auto flex gap-2">
          {agent.status === "active" && <Button onClick={() => act("pause")} busy={busy === "pause"}>Pause</Button>}
          {agent.status === "paused" && <Button onClick={() => act("resume")} busy={busy === "resume"}>Resume</Button>}
          {agent.status === "quarantined" &&
            <Button onClick={() => act("unquarantine")} busy={busy === "unquarantine"}>Lift quarantine</Button>}
          {agent.status !== "terminated" &&
            <ConfirmButton label="Terminate" confirm="Terminate for good?" onConfirm={() => act("terminate")} busy={busy === "terminate"} />}
        </div>
      </div>
      {error && <div className="mt-2"><Notice>{error}</Notice></div>}
      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
        <dt className="text-soft">Can do</dt><dd>{agent.capabilities.join(", ")}</dd>
        <dt className="text-soft">Owner</dt><dd>{agent.owner_principal} (self-declared)</dd>
        <dt className="text-soft">Allowed to</dt><dd>{agent.granted_permissions.join(", ") || "nothing"}</dd>
        <dt className="text-soft">Signed card</dt>
        <dd className="min-w-0 truncate"><a className="text-blue underline" target="_blank" rel="noreferrer"
          href={`/api/agents/${agent.agent_id}/.well-known/agent-card.json`}>{agent.agent_id}</a></dd>
        {Object.entries(rep.skills).map(([skill, s]) => (
          <div key={skill} className="contents">
            <dt className="text-soft">Trust in {skill}</dt>
            <dd><strong>{s.T.toFixed(3)}</strong> from {plural(s.successes, "verified task")} and {plural(s.penalties, "penalty").replace("penaltys", "penalties")}</dd>
          </div>))}
        <dt className="text-soft">Network trust</dt><dd>{rep.E.toFixed(3)}</dd>
      </dl>
    </section>
  );
}

function Controls({ network, onRun, refresh }: {
  network: Network; onRun: (id: string | null) => void; refresh: () => Promise<unknown>;
}) {
  const [topic, setTopic] = useState(Object.keys(network.topics)[0]);
  const [newName, setNewName] = useState("Nova-Author");
  const [skill, setSkill] = useState("author");
  const { busy, error, run } = useAction();
  const stopped = network.health.kill_switch === "on";
  const start = (label: string, body: object) => run(label, async () => {
    const r = await operate<{ run_ids: string[] }>("/runs", { topic, ...body });
    await refresh();
    onRun(r.run_ids.length === 1 ? r.run_ids[0] : null);   // a batch follows the latest run
  });
  const field = "rounded-md border border-line bg-white px-2 py-1.5 text-sm";
  return (
    <section className="space-y-3 rounded-lg bg-white p-4">
      <h2 className="text-lg font-bold">Give the network a task</h2>
      <p className="max-w-prose text-sm text-soft">
        Three agents make a cited study brief and quiz. You choose the topic; the agents find their own partners.
      </p>
      <div className="flex flex-wrap gap-2">
        <select aria-label="Topic" className={field} value={topic} onChange={(e) => setTopic(e.target.value)}>
          {Object.entries(network.topics).map(([k, t]) => <option key={k} value={k}>{t}</option>)}
        </select>
        <Button kind="primary" busy={busy === "run"} disabled={stopped} onClick={() => start("run", {})}>Run task</Button>
        <Button busy={busy === "batch"} disabled={stopped}
          onClick={() => start("batch", { stakes: "probation", batch_count: 3, probation_skill: skill })}>
          Run 3 probation tasks
        </Button>
      </div>
      <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => {
        e.preventDefault();
        void run("add", async () => { await operate("/demo/agents", { name: newName, capabilities: [skill] }); await refresh(); });
      }}>
        <input aria-label="New agent name" className={`${field} w-40`} value={newName} maxLength={64} required
          onChange={(e) => setNewName(e.target.value)} />
        <select aria-label="New agent skill" className={field} value={skill} onChange={(e) => setSkill(e.target.value)}>
          {["research", "author", "verify"].map((s) => <option key={s}>{s}</option>)}
        </select>
        <Button type="submit" busy={busy === "add"}>Register new agent</Button>
      </form>
      <p className="max-w-prose text-sm text-soft">
        A new agent starts at 0.50 and loses to proven ones. Probation tasks give a newcomer in the chosen skill one
        checked step each, so it can earn its place.
      </p>
      {error && <Notice>{error}</Notice>}
    </section>
  );
}

/** The attempt that ended choice number `index`. After a stop the same agent can be chosen for the same step again, so
 *  its attempts are split at each discarded one. */
function lastTry(run: Run, index: number): Attempt | undefined {
  const d = run.discoveries[index];
  const same = (o: Discovery) => o.step_index === d.step_index && o.selected_id === d.selected_id;
  const turn = run.discoveries.slice(0, index).filter(same).length;
  const turns: Attempt[][] = [[]];
  for (const a of run.attempts) {
    if (a.idempotency_key !== `${run.run_id}:${d.step_index}` || a.agent_id !== d.selected_id) continue;
    turns.at(-1)!.push(a);
    if (a.status === "discarded") turns.push([]);
  }
  return turns[turn]?.at(-1);
}

function RunView({ run, events, name }: { run: Run; events: Event[]; name: Name }) {
  const problems = events.filter((e) => e.run_id === run.run_id && ["STEP_DISCARDED", "WORK_REJECTED", "VERIFIER_OVERRULED", "BREAKER_OPENED"].includes(e.type));
  return (
    <div>
      <p className="mb-3 text-sm"><Status value={run.status} />{run.error && run.status !== "completed" && ` (${run.error})`}</p>
      <ol className="space-y-4">
        {run.discoveries.map((d, i) => {
          const last = lastTry(run, i);
          return (
            <li key={i} className="border-l-4 border-wash pl-3">
              <p>
                <strong>{STEP_NAMES[d.step_index]}:</strong> {d.requester_id === "intake" ? "the intake service" : name(d.requester_id)} asked,{" "}
                {d.selected_id ? <>the network chose <strong>{name(d.selected_id)}</strong></> : "nobody was eligible"}
                {d.mode === "probation" && " as a newcomer on probation"}
              </p>
              <p className="text-sm">
                {last ? <><Status value={last.status} />{last.latency_ms != null && <span className="text-soft"> in {last.latency_ms.toFixed(1)} ms</span>}
                  {last.error && <span className="text-soft"> ({last.error})</span>}</>
                  : d.selected_id && run.status === "running" ? <span className="text-soft">Working</span> : null}
              </p>
              <Why d={d} />
            </li>);
        })}
      </ol>
      {problems.length > 0 && (
        <div className="mt-4 rounded-md bg-bad-wash p-3 text-sm">
          <h3 className="font-bold">What the network caught</h3>
          <ul className="mt-1 list-disc space-y-1 pl-4">{problems.map((e) => <li key={e.seq}>{describe(e, name)}</li>)}</ul>
        </div>)}
      {run.result && (
        <details className="mt-4 rounded-md bg-page p-3" open>
          <summary className="cursor-pointer font-bold">The finished study brief</summary>
          <p className="mt-2 max-w-prose text-sm leading-relaxed">{run.result.deliverable.brief.notes}</p>
          <ol className="mt-3 list-decimal space-y-1 pl-5 text-sm">
            {run.result.deliverable.brief.questions.map((q, i) => (
              <li key={i}>{q.question} <strong>{q.answer}</strong> <span className="text-soft">(sources {q.citations.join(", ")})</span></li>))}
          </ol>
        </details>)}
    </div>
  );
}

/** The recorded rationale: every candidate, its score split into parts, and why it was ruled out. */
function Why({ d }: { d: Discovery }) {
  return (
    <details className="mt-1 text-sm">
      <summary className="cursor-pointer font-semibold text-blue">Why this agent?</summary>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-soft">
        {PARTS.map((p) => (
          <span key={p.key} className="inline-flex items-center gap-1.5">
            <span className="size-2.5 rounded-sm" style={{ background: p.color }} />{p.label}
          </span>))}
      </div>
      <div className="overflow-x-auto">
        <table className="mt-1 w-full min-w-[30rem] text-left">
          <thead className="text-soft"><tr><th className="py-1 pr-3 font-medium">Agent</th><th className="w-44 pr-3 font-medium">Score</th><th className="font-medium">Result</th></tr></thead>
          <tbody>
            {d.rationale.candidates.map((c) => (
              <tr key={c.agent_id} className="border-t border-line align-top">
                <td className={`py-1.5 pr-3 ${c.agent_id === d.selected_id ? "font-bold" : ""}`}>{c.name}</td>
                <td className="py-1.5 pr-3">
                  <div className="flex items-center gap-2">
                    <div className="flex h-3 w-28 gap-0.5" aria-hidden>
                      {PARTS.map((p) => (
                        <span key={p.key} title={`${p.label}: ${c.weighted[p.key].toFixed(3)}`} className="h-full rounded-[2px]"
                          style={{ width: `${c.weighted[p.key] * 100}%`, background: p.color, opacity: c.eligible ? 1 : 0.35 }} />))}
                    </div>
                    {c.score.toFixed(3)}
                  </div>
                  <span className="text-xs text-soft">{PARTS.map((p) => c.weighted[p.key].toFixed(2)).join(" + ")}</span>
                </td>
                <td className="py-1.5">
                  {c.agent_id === d.selected_id ? <strong className="text-good">Chosen{d.mode === "probation" ? ": newcomer with the fewest checked tasks" : ": best eligible score"}</strong>
                    : c.eligible ? `Eligible, ${plural(c.verified_successes, "checked task")}` : c.reasons.join("; ")}
                </td>
              </tr>))}
          </tbody>
        </table>
      </div>
      <p className="mt-1 text-soft">Minimum skill trust was {pct(d.rationale.threshold)}.</p>
    </details>
  );
}
