import { useEffect, useState } from "react";
import { get, operate, type Event, type Simulation } from "./api";
import type { Name } from "./NetworkTab";
import { Button, describe, Notice, plural, useAction } from "./ui";
import type { Network } from "./useNetwork";

export function Replay({ network, name }: { network: Network; name: Name }) {
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-5 lg:grid-cols-2">
      <Scrubber network={network} name={name} />
      <Simulator network={network} name={name} />
    </div>
  );
}

function Scrubber({ network, name }: { network: Network; name: Name }) {
  const [picked, setPicked] = useState<string | null>(null);
  const runId = picked && network.runs.some((r) => r.run_id === picked) ? picked : network.runs[0]?.run_id;
  const status = network.runs.find((r) => r.run_id === runId)?.status;
  const [events, setEvents] = useState<Event[] | null>(null);
  const [at, setAt] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!runId) return;
    let stale = false;
    get<{ events: Event[] }>(`/replay/runs/${runId}`).then(
      (r) => { if (!stale) { setEvents(r.events); setAt(0); setError(null); } },
      (e) => { if (!stale) setError(e.message); });
    return () => { stale = true; };
  }, [runId, status]);

  const now = events?.[at];
  return (
    <section className="space-y-3 rounded-lg bg-white p-4">
      <h2 className="text-lg font-bold">Step through a past task</h2>
      {error && <Notice>{error}</Notice>}
      {!runId ? <p className="text-soft">No tasks yet. Run one in the live network.</p> : (
        <>
          <select aria-label="Past task" value={runId} onChange={(e) => setPicked(e.target.value)}
            className="w-full rounded-md border border-line bg-white px-2 py-1.5 text-sm">
            {network.runs.map((r) => <option key={r.run_id} value={r.run_id}>
              {network.topics[r.topic] ?? r.topic}, {r.stakes}, {r.status}, {new Date(r.created_at).toLocaleTimeString()}</option>)}
          </select>
          {!events || !now ? <p className="text-soft">Loading the task</p> : (
            <>
              <div className="flex items-center gap-3">
                <Button onClick={() => setAt(at - 1)} disabled={at === 0}>Back</Button>
                <input type="range" aria-label="Position in the task" className="grow accent-blue" min={0} max={events.length - 1}
                  value={at} onChange={(e) => setAt(Number(e.target.value))} />
                <Button onClick={() => setAt(at + 1)} disabled={at === events.length - 1}>Next</Button>
              </div>
              <p className="text-sm text-soft">Event {at + 1} of {events.length}, at {new Date(now.ts).toLocaleTimeString()}</p>
              <ol className="max-h-96 space-y-1 overflow-y-auto text-sm">
                {events.slice(0, at + 1).toReversed().map((e, i) => (
                  <li key={e.seq} className={i === 0 ? "rounded-md bg-wash p-2 font-semibold" : "px-2 text-soft"}>{describe(e, name)}</li>))}
              </ol>
            </>)}
        </>)}
    </section>
  );
}

const SLIDERS = [
  { key: "threshold", label: "Minimum trust to get work", min: 0, max: 1, step: 0.01 },
  { key: "anchor", label: "Weight on the trusted verifier", min: 0.05, max: 1, step: 0.05 },
  { key: "penalty", label: "Penalty for bad work", min: 0, max: 10, step: 0.5 },
] as const;

function Simulator({ network, name }: { network: Network; name: Name }) {
  const p = network.health.params;
  const real = { threshold: p.trust_threshold, anchor: p.eigentrust_anchor, penalty: p.bad_work_penalty };
  const [settings, setSettings] = useState(real);
  const [result, setResult] = useState<Simulation | null>(null);
  const { busy, error, run } = useAction();

  // Re-run shortly after the sliders stop moving.
  useEffect(() => {
    const t = setTimeout(() => run("sim", async () => setResult(await operate<Simulation>("/replay/simulate", settings))), 250);
    return () => clearTimeout(t);
  }, [settings, network.health.audit_seq]);

  const changed = result?.rows.filter((r) => r.changed) ?? [];
  return (
    <section className="space-y-3 rounded-lg bg-white p-4">
      <div className="flex items-center">
        <h2 className="text-lg font-bold">What if the rules were different?</h2>
        <div className="ml-auto"><Button onClick={() => setSettings(real)}>Use real settings</Button></div>
      </div>
      <p className="max-w-prose text-sm text-soft">
        Re-scores every recorded choice with your settings. It changes nothing in the network.
      </p>
      {SLIDERS.map((s) => (
        <label key={s.key} className="grid grid-cols-[1fr_3rem] items-center gap-x-3 text-sm">
          <span>{s.label} <span className="text-soft">(real: {real[s.key]})</span></span>
          <strong className="text-right">{settings[s.key]}</strong>
          <input type="range" className="col-span-2 accent-blue" min={s.min} max={s.max} step={s.step} value={settings[s.key]}
            onChange={(e) => setSettings({ ...settings, [s.key]: Number(e.target.value) })} />
        </label>))}
      {error && <Notice>{error}</Notice>}
      {!result ? !error && <p className="text-soft">Replaying</p> : result.decisions === 0 ? <p className="text-soft">No choices recorded yet.</p> : (
        <div aria-busy={busy !== null}>
          <p className="text-lg"><strong>{result.changed} of {result.decisions}</strong> choices would change</p>
          <p className="text-sm text-soft">
            Check: with the settings of the time, the replay reproduces {result.baseline_matches} of {result.decisions} recorded choices.
          </p>
          {changed.length > 0 && (
            <>
              <div className="mt-3 max-h-80 overflow-auto">
                <table className="w-full text-left text-sm">
                  <thead className="text-soft"><tr><th className="font-medium">Job</th><th className="font-medium">Really chosen</th><th className="font-medium">Would choose</th></tr></thead>
                  <tbody>{changed.map((r) => (
                    <tr key={r.discovery_id} className="border-t border-line">
                      <td className="py-1.5">{r.capability}</td><td>{name(r.recorded)}</td><td className="font-semibold">{name(r.simulated)}</td>
                    </tr>))}</tbody>
                </table>
              </div>
              <p className="mt-2 text-sm text-soft">
                How those {plural(changed.length, "other choice")} would have turned out is unknown, because that work never happened.
              </p>
            </>)}
        </div>)}
    </section>
  );
}
