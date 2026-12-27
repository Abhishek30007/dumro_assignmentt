import { useEffect, useRef, useState, type ReactNode } from "react";
import type { Event, Reputation } from "./api";

export const pct = (v: number) => v.toFixed(2);
export const topTrust = (r: Reputation) => Math.max(...Object.values(r.skills).map((s) => s.T));
export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** Point on a circle; 0 is the top, 1 is a full turn clockwise. */
function onRing(cx: number, cy: number, r: number, turn: number) {
  const a = (turn - 0.25) * 2 * Math.PI;
  return [cx + r * Math.cos(a), cy + r * Math.sin(a)] as const;
}

/** The trust seal: the ring fills to the trust value, and the yellow notch marks the minimum needed to get work. */
export function Seal({ trust, threshold, size = 72, stopped = false, children }: {
  trust: number; threshold: number; size?: number; stopped?: boolean; children?: ReactNode;
}) {
  const w = size / 9;
  const r = (size - w) / 2 - 5;
  const c = size / 2;
  const round = 2 * Math.PI * r;
  const [x1, y1] = onRing(c, c, r - w / 2 - 2, threshold);
  const [x2, y2] = onRing(c, c, r + w / 2 + 4, threshold);
  const color = stopped ? "#8a94aa" : trust < threshold ? "var(--color-bad)" : "var(--color-blue)";
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img"
      aria-label={`Trust ${pct(trust)}, minimum ${pct(threshold)}`}>
      <circle cx={c} cy={c} r={r} fill="#fff" stroke="var(--color-line)" strokeWidth={w} />
      <circle cx={c} cy={c} r={r} fill="none" stroke={color} strokeWidth={w} strokeDasharray={`${trust * round} ${round}`}
        transform={`rotate(-90 ${c} ${c})`} style={{ transition: "stroke-dasharray 600ms ease, stroke 600ms" }} />
      <line x1={x1} y1={y1} x2={x2} y2={y2} stroke="#fff" strokeWidth={w / 2 + 4} />
      <line x1={x1} y1={y1} x2={x2} y2={y2} stroke="var(--color-sun)" strokeWidth={w / 2} />
      {children ?? (
        <text x={c} y={c} textAnchor="middle" dominantBaseline="central" fontSize={size / 4} fontWeight={650}
          fill="var(--color-ink)">{pct(trust)}</text>
      )}
    </svg>
  );
}

const BUTTON = {
  primary: "bg-blue text-white hover:bg-ink",
  quiet: "bg-white text-ink border border-line hover:border-blue",
  danger: "bg-bad text-white hover:bg-[#8c1c16]",
};

export function Button({ kind = "quiet", busy, children, ...rest }: {
  kind?: keyof typeof BUTTON; busy?: boolean; children: ReactNode;
  onClick?: () => void; disabled?: boolean; type?: "button" | "submit"; title?: string;
}) {
  return (
    <button type="button" {...rest} disabled={rest.disabled || busy} aria-busy={busy}
      className={`rounded-md px-3 py-1.5 text-sm font-semibold disabled:opacity-50 ${BUTTON[kind]}`}>
      {children}
    </button>
  );
}

/** For actions that cannot be undone: the first click asks, the second acts. */
export function ConfirmButton({ label, confirm, onConfirm, busy, disabled }: {
  label: string; confirm: string; onConfirm: () => void; busy?: boolean; disabled?: boolean;
}) {
  const [asking, setAsking] = useState(false);
  useEffect(() => {
    if (!asking) return;
    const t = setTimeout(() => setAsking(false), 4000);
    return () => clearTimeout(t);
  }, [asking]);
  return (
    <Button kind={asking ? "danger" : "quiet"} busy={busy} disabled={disabled}
      onClick={() => { if (asking) onConfirm(); setAsking(!asking); }}>
      {asking ? confirm : label}
    </Button>
  );
}

export function Notice({ tone = "bad", children }: { tone?: "bad" | "info"; children: ReactNode }) {
  return (
    <p role={tone === "bad" ? "alert" : "status"}
      className={`rounded-md px-3 py-2 text-sm ${tone === "bad" ? "bg-bad-wash text-bad" : "bg-wash text-ink"}`}>
      {children}
    </p>
  );
}

const STATUS_STYLE: Record<string, string> = {
  good: "text-good", bad: "text-bad", neutral: "text-soft",
};
const MARK: Record<string, string> = { good: "✓", bad: "✕", neutral: "•" };
const GOOD = new Set(["active", "completed", "accepted", "blocked", "met"]);
const BAD = new Set(["failed", "halted", "quarantined", "terminated", "rejected", "crashed", "timeout", "got through", "missed"]);

export function Status({ value }: { value: string }) {
  const tone = GOOD.has(value) ? "good" : BAD.has(value) ? "bad" : "neutral";
  return <span className={`whitespace-nowrap font-semibold ${STATUS_STYLE[tone]}`}>{MARK[tone]} {value}</span>;
}

/** Runs an async action with busy and error state. */
export function useAction() {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const run = async (name: string, fn: () => Promise<unknown>) => {
    setBusy(name);
    setError(null);
    try {
      await fn();
    } catch (e) {
      if (alive.current) setError((e as Error).message);
    } finally {
      if (alive.current) setBusy(null);
    }
  };
  return { busy, error, run };
}

/** One audit event in plain words. `name` turns an agent ID into its name. */
export function describe(e: Event, name: (id: string | null) => string): string {
  const b = e.body;
  switch (e.type) {
    case "RUN_CREATED": return `New ${b.stakes} task: ${b.topic}`;
    case "DISCOVERY": return `${b.requester === "intake" ? "The intake service" : name(b.requester)} asked for ${b.capability} help; ` +
      (b.selected ? `the network chose ${name(b.selected)}${b.mode === "probation" ? " for a probation task" : ""}` : "nobody was eligible");
    case "STEP_ACCEPTED": return `${name(b.agent_id)} finished the ${b.capability} step`;
    case "STEP_FAILED": return `${name(b.agent_id)} ${b.status === "timeout" ? "timed out" : "crashed"} on try ${b.try}`;
    case "STEP_DISCARDED": return `Work by ${name(b.agent_id)} was discarded: ${b.reason}`;
    case "PLATFORM_RECHECK": return `The platform re-ran the checks: ${b.platform.ok ? "pass" : "fail"}; ${name(b.verifier)} said ${b.verifier_verdict}`;
    case "WORK_REJECTED": return `Work by ${name(b.agent_id)} was rejected: ${b.problems.join("; ")}`;
    case "VERIFIER_OVERRULED": return `${name(b.agent_id)} gave a wrong verdict and was overruled`;
    case "EVIDENCE_ADDED": return `${name(b.agent_id)} ${b.skill} trust ${b.T_before.toFixed(3)} to ${b.T_after.toFixed(3)} (${b.reason})`;
    case "RUN_COMPLETED": return `Task finished by ${b.team.map(name).join(", ")}`;
    case "RECEIPTS_ISSUED": return `${b.count} review receipts issued`;
    case "REVIEW_ACCEPTED": return `${name(e.actor_id)} rated ${name(b.subject_id)} ${b.rating}/5 with a valid receipt`;
    case "REVIEW_REJECTED": return `Review of ${name(b.subject_id)} by ${name(e.actor_id)} refused: ${b.reason}`;
    case "SECURITY_VIOLATION": return `Refused (${b.http_status}): ${b.reason}` +
      (b.attributed_signer ? `; really signed by ${name(b.attributed_signer)}` : "");
    case "CLIQUE_FLAGGED": return `Review ring found: ${b.members.map(name).join(", ")}`;
    case "AGENT_QUARANTINED": return `${name(b.agent_id)} was quarantined`;
    case "AGENT_REGISTERED": return `${b.name} joined the network`;
    case "ATTACK_REPORT": return `Attack test ${b.attack_type}: ${b.blocked ? "blocked" : "got through"}`;
    case "KILL_SWITCH_ON": return "An operator stopped everything";
    case "KILL_SWITCH_RESET": return `An operator allowed work again; ${plural(b.resumed_runs.length, "task")} resumed`;
    case "DEMO_RESET": return "The demo was reset";
    default:
      if (b.agent_id && b.from) return `${name(b.agent_id)}: ${b.from} to ${b.to}`;
      return b.reason ?? e.type.toLowerCase().replaceAll("_", " ");
  }
}
