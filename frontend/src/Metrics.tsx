import { useEffect, useMemo, useState } from "react";
import { get, type ChainReport, type Event, type Metrics as M } from "./api";
import type { Name } from "./NetworkTab";
import { Button, describe, Notice, Status, useAction } from "./ui";
import type { Network } from "./useNetwork";

const ms = (v: number | null) => (v == null ? "no data yet" : `${v.toFixed(1)} ms`);
const show = (name: string, v: number | string | null) =>
  v == null ? "no data yet" : name === "Task completion" ? `${(Number(v) * 100).toFixed(1)}%` : String(v);
const counts = (c: Record<string, number>) => Object.entries(c).map(([k, v]) => `${v} ${k}`).join(", ") || "none yet";

export function Metrics({ network, events, name }: { network: Network; events: Event[]; name: Name }) {
  const [m, setM] = useState<M | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    get<M>("/metrics/summary").then((r) => { setM(r); setError(null); }, (e) => setError(e.message));
  }, [network.health.audit_seq]);
  return (
    <div className="space-y-5">
      <section className="rounded-lg bg-white p-4">
        <h2 className="text-lg font-bold">Measured against our targets</h2>
        <p className="text-sm text-soft">Counted from real activity since the last demo reset.</p>
        {error && <Notice>{error}</Notice>}
        {!m ? !error && <p className="py-4 text-soft">Counting</p> : (
          <div className="mt-3 grid gap-6 lg:grid-cols-2">
            <table className="self-start text-left text-sm">
              <thead className="text-soft"><tr><th className="font-medium">Target</th><th className="font-medium">Goal</th><th className="font-medium">Measured</th><th /></tr></thead>
              <tbody>{m.targets.map((t) => (
                <tr key={t.name} className="border-t border-line">
                  <td className="py-2 pr-3">{t.name}</td><td className="pr-3 text-soft">{t.goal}</td>
                  <td className="pr-3 font-semibold">{show(t.name, t.value)}</td>
                  <td>{t.met == null ? <span className="text-soft">not yet known</span> : <Status value={t.met ? "met" : "missed"} />}</td>
                </tr>))}</tbody>
            </table>
            <dl className="grid grid-cols-[auto_1fr] content-start gap-x-4 gap-y-2 text-sm">
              <dt className="text-soft">Tasks</dt><dd>{counts(m.runs)}</dd>
              <dt className="text-soft">Work handed in</dt><dd>{counts(m.attempts)}</dd>
              <dt className="text-soft">Reviews</dt><dd>{counts(m.reviews)}</dd>
              <dt className="text-soft">Requests refused</dt><dd>{m.security_violations}</dd>
              <dt className="text-soft">Finding a partner</dt>
              <dd>median {ms(m.discovery_latency_ms.p50)}, P95 {ms(m.discovery_latency_ms.p95)} ({m.discovery_latency_ms.n} choices, {m.discovery_latency_ms.agents} agents)</dd>
              {Object.entries(m.step_latency_ms).map(([k, v]) => (
                <div key={k} className="contents"><dt className="text-soft">Time to {k}</dt><dd>median {ms(v.p50)}, P95 {ms(v.p95)} ({v.n} steps)</dd></div>))}
              <dt className="text-soft">Token cost</dt><dd>{m.llm.enabled ? `not measured (${m.llm.fallbacks} fallbacks to local)` : "none, no AI model in use"}</dd>
            </dl>
          </div>)}
      </section>
      <AuditLog network={network} events={events} name={name} />
    </div>
  );
}

function AuditLog({ network, events, name }: { network: Network; events: Event[]; name: Name }) {
  const [type, setType] = useState("");
  const [text, setText] = useState("");
  const [noted, setNoted] = useState("");
  const [chain, setChain] = useState<ChainReport | null>(null);
  const { busy, error, run } = useAction();
  const types = useMemo(() => [...new Set(events.map((e) => e.type))].sort(), [events]);
  const shown = events.filter((e) => (!type || e.type === type) && (!text || describe(e, name).toLowerCase().includes(text.toLowerCase()))).toReversed();
  const field = "rounded-md border border-line bg-white px-2 py-1.5 text-sm";
  const validHead = noted === "" || /^[0-9a-f]{64}$/.test(noted);
  return (
    <section className="space-y-3 rounded-lg bg-white p-4">
      <h2 className="text-lg font-bold">Audit log</h2>
      <p className="max-w-prose text-sm text-soft">
        Every event is hashed together with the one before it, so an edit, deletion or swap breaks the chain. To also catch
        a cut-off end, note the latest hash now and paste it here later.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <input aria-label="A hash you noted earlier" placeholder="Hash you noted earlier (optional)" className={`${field} min-w-0 grow`}
          value={noted} onChange={(e) => setNoted(e.target.value.trim())} aria-invalid={!validHead} />
        <Button onClick={() => setNoted(network.health.audit_head)}>Use latest hash</Button>
        <Button kind="primary" busy={busy === "verify"} disabled={!validHead}
          onClick={() => run("verify", async () => setChain(await get<ChainReport>(`/audit/verify${noted ? `?expected_head=${noted}` : ""}`)))}>
          Verify log
        </Button>
      </div>
      {!validHead && <Notice>A hash has 64 characters, using 0-9 and a-f.</Notice>}
      {error && <Notice>{error}</Notice>}
      {chain && <Notice tone={chain.ok ? "info" : "bad"}>
        {chain.ok ? `All ${chain.checked} events are intact.` : `Check failed${chain.broken_at_seq ? ` at event ${chain.broken_at_seq}` : ""}: ${chain.reason}.`}
      </Notice>}
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="Event type" className={field} value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">All events</option>{types.map((t) => <option key={t} value={t}>{t.toLowerCase().replaceAll("_", " ")}</option>)}
        </select>
        <input aria-label="Search events" placeholder="Search" className={field} value={text} onChange={(e) => setText(e.target.value)} />
        <span className="text-sm text-soft">{shown.length} of the latest {events.length} events</span>
      </div>
      <div className="max-h-[28rem] overflow-auto">
        <table className="w-full text-left text-sm">
          <tbody>{shown.slice(0, 300).map((e) => (
            <tr key={e.seq} className="border-t border-line align-top">
              <td className="py-1.5 pr-3 text-soft">{e.seq}</td>
              <td className="whitespace-nowrap py-1.5 pr-3 text-soft">{new Date(e.ts).toLocaleTimeString()}</td>
              <td className="py-1.5 pr-3">{describe(e, name)}</td>
              <td className="py-1.5 font-mono text-xs text-soft" title={e.event_hash}>{e.event_hash.slice(0, 10)}</td>
            </tr>))}</tbody>
        </table>
        {shown.length === 0 && <p className="py-4 text-soft">No events match.</p>}
      </div>
    </section>
  );
}
