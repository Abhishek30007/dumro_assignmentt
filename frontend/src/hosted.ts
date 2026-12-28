// Hosted demo transport: plain HTTP, safe to send to any server instance (see backend/vercel_app.py).
// This tab holds the snapshot of its own network, so a server that has never seen it can carry on from there.

export type Reply = { status: number; body: string };
type Saved = { version: string; state: string };
type Answer = Reply & { version: string; state: string | null; need_state?: boolean };

const STORE = "agentmesh";
const RETRY_AFTER_MS = [300, 1000, 2500];

let saved: Saved | null = null;
try { saved = JSON.parse(sessionStorage.getItem(STORE) ?? "null"); } catch { /* start fresh */ }

function keep(next: Saved) {
  saved = next;
  try { sessionStorage.setItem(STORE, JSON.stringify(next)); } catch { sessionStorage.removeItem(STORE); }   // too big: memory only
}

async function post(payload: object): Promise<Answer> {
  for (let attempt = 0; ; attempt++) {
    try {
      const res = await fetch("/api/call", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return await res.json();
    } catch (e) {
      // Safe to repeat, even for a change: it starts from the same snapshot, so it cannot apply twice.
      if (attempt >= RETRY_AFTER_MS.length) throw e;
      await new Promise((r) => window.setTimeout(r, RETRY_AFTER_MS[attempt]));
    }
  }
}

async function send(method: string, path: string, body?: unknown, token?: string): Promise<Reply> {
  const call = { method, path, body, token, version: saved?.version };
  let answer = await post(call);
  if (answer.need_state) answer = await post({ ...call, state: saved?.state });
  if (answer.state) keep({ version: answer.version, state: answer.state });
  return answer;
}

// Reads may overlap. A change, or the very first call, runs alone so that everyone works from one version.
let change: Promise<unknown> = Promise.resolve();
const reads = new Set<Promise<unknown>>();

export async function call(method: string, path: string, body?: unknown, token?: string): Promise<Reply> {
  if (method === "GET" && saved) {
    const read = change.then(() => send(method, path, body, token));
    const done = read.catch(() => undefined);
    reads.add(done);
    void done.then(() => reads.delete(done));
    return read;
  }
  const before = [change, ...reads];
  const mine = Promise.all(before).then(() => send(method, path, body, token));
  change = mine.catch(() => undefined);
  return mine;
}
