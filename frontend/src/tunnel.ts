// Hosted demo: every API call goes through one WebSocket, so they all reach the server that holds this visitor's
// private network (see backend/vercel_app.py). The socket reopens by itself on the next call.

export type Reply = { status: number; body: string };
type Waiting = { resolve: (r: Reply) => void; reject: (e: Error) => void };

let socket: Promise<WebSocket> | null = null;
let nextId = 0;
let opened = 0;

/** Goes up each time the socket reopens, which may be on a server with a fresh network. */
export const socketNumber = () => opened;

const waiting = new Map<number, Waiting>();

function open(): Promise<WebSocket> {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/tunnel`);
    ws.onopen = () => { opened++; resolve(ws); };
    ws.onmessage = (m) => {
      const { id, ...reply } = JSON.parse(m.data) as Reply & { id: number };
      waiting.get(id)?.resolve(reply);
      waiting.delete(id);
    };
    ws.onclose = () => {
      socket = null;
      const lost = new Error("connection closed");
      reject(lost);
      waiting.forEach((w) => w.reject(lost));
      waiting.clear();
    };
  });
}

export async function call(method: string, path: string, body?: unknown, token?: string): Promise<Reply> {
  const ws = await (socket ??= open());
  return new Promise((resolve, reject) => {
    if (ws.readyState !== WebSocket.OPEN) return reject(new Error("connection closed"));
    const id = nextId++;
    waiting.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, path, body, token }));
  });
}
