// Types mirror the backend's JSON. Every number on screen comes from one of these calls.

export type Skill = { T: number; successes: number; penalties: number };
export type Reputation = {
  agent_id: string; name: string; status: string; skills: Record<string, Skill>;
  E: number; E_if_receipts_off: number; R: number; S: number; breaker_open: boolean;
};
export type Agent = {
  agent_id: string; name: string; owner_principal: string; capabilities: string[]; status: string;
  granted_permissions: string[]; created_at: string;
};
export type Health = {
  audit_seq: number; audit_head: string; kill_switch: "on" | "off"; llm_mode: string; llm_enabled: boolean;
  params: { trust_threshold: number; eigentrust_anchor: number; bad_work_penalty: number };
};
export type Event = {
  seq: number; ts: string; type: string; actor_id: string | null; run_id: string | null;
  body: Record<string, any>; event_hash: string;
};
export type Candidate = {
  agent_id: string; name: string; score: number; eligible: boolean; reasons: string[]; newcomer: boolean;
  verified_successes: number; weighted: Record<"T" | "E" | "R" | "S", number>;
};
export type Discovery = {
  step_index: number; requester_id: string; mode: string; selected_id: string | null;
  rationale: { threshold: number; candidates: Candidate[] };
};
export type RunSummary = { run_id: string; topic: string; stakes: string; status: string; error: string | null; created_at: string };
export type Attempt = { attempt_id: string; idempotency_key: string; agent_id: string; status: string; error: string | null; latency_ms: number | null };
export type Run = RunSummary & {
  discoveries: Discovery[]; attempts: Attempt[];
  result: null | { team: string[]; deliverable: {
    research: { facts: { claim: string; snippet_id: string }[] };
    brief: { notes: string; questions: { question: string; answer: number; citations: string[] }[] };
  } };
};
export type AttackReport = {
  attack_type: string; attempted_action: string; blocked: boolean; explanation: string;
  steps: { action: string; http_status: number | null; response: string }[];
  network_defense_triggered: { seq: number; type: string; reason: string }[];
  attacker: { agent_id: string; name: string };
  reputation_before: Reputation; reputation_after: Reputation; evidence_event_ids: number[];
  details: Record<string, any>;
};
export type Simulation = {
  decisions: number; changed: number; baseline_matches: number;
  rows: { discovery_id: number; run_id: string | null; capability: string; recorded: string | null; simulated: string | null;
    changed: boolean; outcome: string; newly_excluded: string[]; newly_eligible: string[] }[];
};
export type Latency = { n: number; p50: number | null; p95: number | null };
export type Metrics = {
  since_seq: number;
  targets: { name: string; goal: string; value: number | string | null; met: boolean | null }[];
  runs: Record<string, number>; attempts: Record<string, number>; reviews: Record<string, number>;
  discovery_latency_ms: Latency & { agents: number }; step_latency_ms: Record<string, Latency>;
  security_violations: number; llm: { enabled: boolean; fallbacks: number };
};
export type ChainReport = { ok: boolean; checked: number; head: string; broken_at_seq: number | null; reason: string | null };

export class ApiError extends Error {}

async function request<T>(method: string, path: string, body?: unknown, token?: string): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...(token ? { "X-Operator-Token": token } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError("Cannot reach the backend. Check that it is running on port 8000.");
  }
  if (res.ok) return res.json();
  const detail = await res.json().then((j) => j.detail, () => null);
  const text = typeof detail === "string" ? detail : detail?.reason ?? detail?.[0]?.msg;
  throw new ApiError(text ? `${text} (${res.status})` : `The backend answered ${res.status}. Check that it is running on port 8000.`);
}

export const get = <T,>(path: string) => request<T>("GET", path);

/** Operator call. The token changes when the backend restarts, so it is fetched for each action. */
export async function operate<T>(path: string, body?: unknown): Promise<T> {
  const { token } = await get<{ token: string }>("/operator/session");
  return request<T>("POST", path, body, token);
}
