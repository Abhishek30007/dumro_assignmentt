// Hosted demo: every API call goes through one WebSocket, so they all reach the server that holds this visitor's
// private network (see backend/vercel_app.py). The socket reopens by itself on the next call.

export type Reply = { status: number; body: string };
type Waiting = { resolve: (r: Reply) => void; reject: (e: Error) => void };
type Tunnel = { ws: WebSocket; waiting: Map<number, Waiting> };

const REPLACE_AFTER_MS = 150_000;   // the server closes a socket at 270 s
const RETRY_MS = 4_000;

let current: Promise<Tunnel> | null = null;
let nextId = 0;
let opened = 0;

/** Goes up each time the socket reopens, which may be on a server with a fresh network. */
export const socketNumber = () => opened;

function open(resume: boolean): Promise<Tunnel> {
  const mine: Promise<Tunnel> = new Promise((resolve, reject) => {
    const waiting: Tunnel["waiting"] = new Map();
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${scheme}://${location.host}/api/tunnel${resume ? "?resume=true" : ""}`);
    ws.onopen = () => {
      if (!resume) opened++;
      window.setTimeout(() => void replace(mine), REPLACE_AFTER_MS);
      resolve({ ws, waiting });
    };
    ws.onmessage = (m) => {
      const { id, ...reply } = JSON.parse(m.data) as Reply & { id: number };
      waiting.get(id)?.resolve(reply);
      waiting.delete(id);
    };
    ws.onclose = () => {
      if (current === mine) current = null;
      const lost = new Error("connection closed");
      reject(lost);
      waiting.forEach((w) => w.reject(lost));
      waiting.clear();
    };
  });
  return mine;
}

/** Moves to a new socket on the same server before the old one runs out. The server refuses if it is a different one,
 *  so keep trying. The old socket finishes its calls and is then closed by the server. */
async function replace(old: Promise<Tunnel>): Promise<void> {
  while (current === old) {
    const next = open(true);
    try {
      await next;
      if (current === old) current = next;
    } catch {
      await new Promise((r) => window.setTimeout(r, RETRY_MS));
    }
  }
}

export async function call(method: string, path: string, body?: unknown, token?: string): Promise<Reply> {
  const { ws, waiting } = await (current ??= open(false));
  return new Promise((resolve, reject) => {
    if (ws.readyState !== WebSocket.OPEN) return reject(new Error("connection closed"));
    const id = nextId++;
    waiting.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, path, body, token }));
  });
}
