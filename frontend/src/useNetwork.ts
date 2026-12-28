import { useCallback, useEffect, useRef, useState } from "react";
import { get, type Agent, type Event, type Health, type Reputation, type RunSummary } from "./api";
import { socketNumber } from "./tunnel";

export type Network = {
  health: Health; agents: Agent[]; reputation: Reputation[]; runs: RunSummary[]; topics: Record<string, string>;
};

const KEEP = 1000;

/** Live network state. New log events say when something changed; the numbers are then re-read from the API. */
export function useNetwork() {
  const [network, setNetwork] = useState<Network | null>(null);
  const [events, setEvents] = useState<Event[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);
  const lastSeq = useRef(0);
  const serverKey = useRef("");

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
    let timer = 0;
    let pending = 0;
    let closed = false;

    const connect = async () => {
      const health = await refresh();
      if (closed) return;
      if (!health) {
        setConnected(false);
        timer = window.setTimeout(connect, 2000);
        return;
      }
      if (serverKey.current !== health.server_public_key) {   // first load, or the host started a fresh network
        serverKey.current = health.server_public_key;
        lastSeq.current = Math.max(0, health.audit_seq - KEEP);
        setEvents([]);
      }
      setConnected(true);
      const current = socketNumber();

      const poll = async () => {
        let fresh: Event[];
        try {
          fresh = await get<Event[]>(`/audit?after_seq=${lastSeq.current}&limit=${KEEP}`);
        } catch {
          if (!closed) timer = window.setTimeout(connect, 500);
          return;
        }
        if (closed) return;
        if (socketNumber() !== current) return void connect();   // reopened, so check whose events these are
        if (fresh.length) {
          lastSeq.current = fresh[fresh.length - 1].seq;
          setEvents((old) => [...old, ...fresh].slice(-KEEP));
          // Many events arrive together; one refresh covers them.
          if (!pending) pending = window.setTimeout(() => { pending = 0; void refresh(); }, 150);
        }
        timer = window.setTimeout(poll, 300);
      };
      void poll();
    };
    void connect();
    return () => {
      closed = true;
      clearTimeout(timer);
      clearTimeout(pending);
    };
  }, [refresh]);

  return { network, events, error, connected, refresh };
}
