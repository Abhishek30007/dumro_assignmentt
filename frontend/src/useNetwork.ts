import { useCallback, useEffect, useRef, useState } from "react";
import { get, type Agent, type Event, type Health, type Reputation, type RunSummary } from "./api";

export type Network = {
  health: Health; agents: Agent[]; reputation: Reputation[]; runs: RunSummary[]; topics: Record<string, string>;
};

const KEEP = 1000;

/** Live network state. The event stream says when something changed; the numbers are then re-read from the API. */
export function useNetwork() {
  const [network, setNetwork] = useState<Network | null>(null);
  const [events, setEvents] = useState<Event[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);
  const lastSeq = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [health, agents, reputation, runs, topics] = await Promise.all([
        get<Health>("/health"), get<Agent[]>("/agents"), get<Reputation[]>("/reputation"),
        get<RunSummary[]>("/runs"), get<Record<string, string>>("/topics"),
      ]);
      setNetwork({ health, agents, reputation, runs, topics });
      setError(null);
      return health;
    } catch (e) {
      setError((e as Error).message);
      return null;
    }
  }, []);

  useEffect(() => {
    let socket: WebSocket | null = null;
    let timer = 0;
    let pending = 0;
    let closed = false;

    const connect = async () => {
      const health = await refresh();
      if (closed) return;
      if (!health) {
        timer = window.setTimeout(connect, 2000);
        return;
      }
      // Reconnects continue from the last event seen, so none are missed.
      // A shorter log means the hosted demo started a fresh network, so the old position no longer applies.
      if (lastSeq.current !== null && health.audit_seq < lastSeq.current) {
        lastSeq.current = null;
        setEvents([]);
      }
      lastSeq.current ??= Math.max(0, health.audit_seq - KEEP);
      const scheme = location.protocol === "https:" ? "wss" : "ws";
      socket = new WebSocket(`${scheme}://${location.host}/api/ws/events?after_seq=${lastSeq.current}`);
      socket.onopen = () => setConnected(true);
      socket.onmessage = (m) => {
        const event = JSON.parse(m.data) as Event;
        if (event.seq <= lastSeq.current!) return;
        lastSeq.current = event.seq;
        setEvents((old) => [...old, event].slice(-KEEP));
        // Many events arrive together; one refresh covers them.
        if (!pending) pending = window.setTimeout(() => { pending = 0; void refresh(); }, 150);
      };
      socket.onclose = () => {
        setConnected(false);
        if (!closed) timer = window.setTimeout(connect, 1000);
      };
    };
    void connect();
    return () => {
      closed = true;
      clearTimeout(timer);
      clearTimeout(pending);
      socket?.close();
    };
  }, [refresh]);

  return { network, events, error, connected, refresh };
}
