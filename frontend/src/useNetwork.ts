import { useCallback, useEffect, useRef, useState } from "react";
import { get, type Agent, type Event, type Health, type Reputation, type RunSummary } from "./api";

export type Network = {
  health: Health; agents: Agent[]; reputation: Reputation[]; runs: RunSummary[]; topics: Record<string, string>;
};

const KEEP = 1000;
const POLL_MS = 1500;

/** Live network state. New log events say when something changed; the numbers are then re-read from the API. */
export function useNetwork() {
  const [network, setNetwork] = useState<Network | null>(null);
  const [events, setEvents] = useState<Event[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);
  const lastSeq = useRef(0);
  const serverKey = useRef("");

  /** Reads the state, then any log events not seen yet. */
  const refresh = useCallback(async () => {
    try {
      const [health, agents, reputation, runs, topics] = await Promise.all([
        get<Health>("/health"), get<Agent[]>("/agents"), get<Reputation[]>("/reputation"),
        get<RunSummary[]>("/runs"), get<Record<string, string>>("/topics"),
      ]);
      if (serverKey.current !== health.server_public_key) {   // first load, or a fresh network
        serverKey.current = health.server_public_key;
        lastSeq.current = Math.max(0, health.audit_seq - KEEP);
        setEvents([]);
      }
      const fresh = await get<Event[]>(`/audit?after_seq=${lastSeq.current}&limit=${KEEP}`);
      const unseen = fresh.filter((e) => e.seq > lastSeq.current);   // two refreshes may overlap
      if (unseen.length) {
        lastSeq.current = unseen[unseen.length - 1].seq;
        setEvents((old) => [...old, ...unseen].slice(-KEEP));
      }
      setNetwork({ health, agents, reputation, runs, topics });
      setError(null);
      setConnected(true);
    } catch (e) {
      setError((e as Error).message);
      setConnected(false);
    }
  }, []);

  useEffect(() => {
    let timer = 0;
    let closed = false;
    const poll = async () => {
      try {
        const health = await get<Health>("/health");
        if (health.server_public_key !== serverKey.current || health.audit_seq !== lastSeq.current) await refresh();
        else { setError(null); setConnected(true); }
      } catch (e) {
        setError((e as Error).message);
        setConnected(false);
      }
      if (!closed) timer = window.setTimeout(poll, POLL_MS);
    };
    void poll();
    return () => { closed = true; clearTimeout(timer); };
  }, [refresh]);

  return { network, events, error, connected, refresh };
}
