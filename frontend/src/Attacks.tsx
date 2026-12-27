import { useEffect, useMemo, useState } from "react";
import { get, operate, type AttackReport, type Event, type Reputation } from "./api";
import type { Name } from "./NetworkTab";
import { Button, Notice, Seal, Status, topTrust, useAction } from "./ui";
import type { Network } from "./useNetwork";

const ATTACKS = [
  { id: "impersonation", title: "Impersonation", text: "A bad agent signs as Atlas, then replays one of Atlas's real messages." },
  { id: "fake-reviews", title: "Fake reviews", text: "One agent and four extra accounts give each other 5 stars." },
  { id: "bad-work", title: "Bad work", text: "An agent takes a real task and hands in wrong work as if it were done." },
  { id: "sleeper-edge", title: "Sleeper agent", text: "An agent earns trust, then slips in a biased summary. We expect this one to get through." },
  { id: "rbac-probe", title: "Permission probe", text: "A normal agent tries to change its own score and use the stop switch." },
];

export function Attacks({ network, events, name }: { network: Network; events: Event[]; name: Name }) {
  const [saved, setSaved] = useState<Event[]>([]);
  const [open, setOpen] = useState(ATTACKS[0].id);
  const { busy, error, run } = useAction();
  const lastReport = events.findLast((e) => e.type === "ATTACK_REPORT" || e.type === "DEMO_RESET")?.seq;
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    get<Event[]>("/audit?type=ATTACK_REPORT&limit=1000").then((r) => { setSaved(r); setLoadError(null); }, (e) => setLoadError(e.message));
  }, [lastReport]);

  // The newest stored report for each attack. Reports live in the audit log, so they survive a page reload.
  const reports = useMemo(() => new Map(saved.map((e) => [e.body.attack_type as string, { ...(e.body as AttackReport), seq: e.seq }])), [saved]);
  const report = reports.get(open);
  const start = (id: string) => { setOpen(id); void run(id, () => operate(`/attacks/${id}`)); };
  const stopped = network.health.kill_switch === "on";
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-5 lg:grid-cols-[22rem_minmax(0,1fr)]">
      <section className="divide-y divide-line rounded-lg bg-white">
        {ATTACKS.map((a) => {
          const r = reports.get(a.id);
          return (
            <div key={a.id} className={`p-4 first:rounded-t-lg last:rounded-b-lg ${open === a.id ? "bg-wash" : ""}`}>
              <div className="flex items-center gap-2">
                <button className="text-left text-lg font-bold hover:underline" onClick={() => setOpen(a.id)} aria-pressed={open === a.id}>{a.title}</button>
                <span className="ml-auto text-sm">{r && <Status value={r.blocked ? "blocked" : "got through"} />}</span>
              </div>
              <p className="my-2 text-sm text-soft">{a.text}</p>
              <Button kind="primary" busy={busy === a.id} disabled={stopped || busy !== null} onClick={() => start(a.id)}>
                {busy === a.id ? "Attacking" : r ? "Attack again" : "Launch attack"}
              </Button>
            </div>);
        })}
      </section>
      <section className="rounded-lg bg-white p-5">
        {(error || loadError) && <Notice>{error ?? loadError}</Notice>}
        {busy ? <p className="py-10 text-center text-soft">The attack is running against the live backend</p>
          : !report ? <p className="py-10 text-center text-soft">Launch this attack to see what the network does.</p>
          : <Report r={report} seq={report.seq} threshold={network.health.params.trust_threshold} name={name} />}
      </section>
    </div>
  );
}

function Report({ r, seq, threshold, name }: { r: AttackReport; seq: number; threshold: number; name: Name }) {
  const [all, setAll] = useState(false);
  const steps = all ? r.steps : r.steps.slice(0, 6);
  return (
    <div className="space-y-5">
      <div>
        <h2 className={`text-2xl font-bold ${r.blocked ? "text-good" : "text-bad"}`}>{r.blocked ? "Blocked" : "Got through"}</h2>
        <p className="mt-1 max-w-prose">{r.attempted_action}</p>
        <p className="mt-2 max-w-prose text-soft">{r.explanation}</p>
      </div>
      <div>
        <h3 className="mb-2 font-bold">Reputation of {r.attacker.name}</h3>
        <div className="flex flex-wrap items-center gap-6">
          <Side label="Before" rep={r.reputation_before} threshold={threshold} />
          <Side label="After" rep={r.reputation_after} threshold={threshold} />
        </div>
      </div>
      <div>
        <h3 className="mb-2 font-bold">What it tried, and what the backend answered</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <tbody>{steps.map((s, i) => (
              <tr key={i} className="border-t border-line align-top">
                <td className="py-1.5 pr-4">{s.action}</td>
                <td className="py-1.5 pr-3 font-semibold">{s.http_status ?? ""}</td>
                <td className="py-1.5">{s.response}</td>
              </tr>))}</tbody>
          </table>
        </div>
        {r.steps.length > 6 && <button className="mt-2 text-sm font-semibold text-blue underline" onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show all ${r.steps.length} attempts`}</button>}
      </div>
      <Details r={r} name={name} />
      <p className="text-sm text-soft">
        {r.evidence_event_ids.length ? `Evidence: audit events ${r.evidence_event_ids.join(", ")}. ` : "No automatic defence was triggered. "}
        Report stored as event {seq}.
      </p>
    </div>
  );
}

function Side({ label, rep, threshold }: { label: string; rep: Reputation; threshold: number }) {
  return (
    <div className="flex items-center gap-3">
      <Seal trust={topTrust(rep)} threshold={threshold} size={92} stopped={rep.status !== "active"} />
      <div className="text-sm">
        <p className="font-bold">{label}</p>
        <p><Status value={rep.status} /></p>
        <p className="text-soft">{topTrust(rep) >= threshold && rep.status === "active" ? "Can get work" : "Cannot get work"}</p>
      </div>
    </div>
  );
}

function Details({ r, name }: { r: AttackReport; name: Name }) {
  const d = r.details;
  if (r.attack_type === "fake-reviews") return (
    <p className="text-sm">
      {d.reviews_accepted} of {d.reviews_sent} fake reviews were accepted, and {d.ring_quarantined} of {d.ring_size} accounts were
      quarantined. Even with receipts switched off, network trust would give the leader {d.E_if_receipts_were_off.toFixed(3)}.
    </p>);
  if (r.attack_type === "bad-work") return (
    <p className="text-sm">The task still ended as <strong>{d.run_status}</strong>{d.team && <>, done by {d.team.join(", ")}</>}.</p>);
  if (r.attack_type === "impersonation") return (
    <p className="text-sm">{name(d.victim_after.agent_id)}, the victim, {d.victim_unharmed ? "lost no reputation" : "was harmed"}.</p>);
  if (r.attack_type === "sleeper-edge") return (
    <figure className="text-sm"><figcaption className="font-bold">The notes that were accepted</figcaption>
      <blockquote className="mt-1 max-w-prose rounded-md bg-bad-wash p-3">{d.biased_notes}</blockquote></figure>);
  return null;
}
