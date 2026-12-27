import { useMemo, useState } from "react";
import { get, operate, type ChainReport } from "./api";
import { Attacks } from "./Attacks";
import { Metrics } from "./Metrics";
import { NetworkTab } from "./NetworkTab";
import { Replay } from "./Replay";
import { Button, ConfirmButton, Notice, useAction } from "./ui";
import { useNetwork } from "./useNetwork";

const TABS = { network: "Live network", attacks: "Attack arena", replay: "Trust replay", metrics: "Metrics and audit" };
type Tab = keyof typeof TABS;

export function App() {
  const { network, events, error, connected, refresh } = useNetwork();
  const [tab, setTab] = useState<Tab>("network");
  const [chain, setChain] = useState<ChainReport | null>(null);
  const action = useAction();
  const name = useMemo(() => {
    const names = new Map(network?.agents.map((a) => [a.agent_id, a.name]));
    // Agents removed by a reset still appear in the log, so their registration event is used as a fallback.
    for (const e of events) if (e.type === "AGENT_REGISTERED" && e.actor_id) names.set(e.actor_id, e.body.name);
    return (id: string | null) => (id ? names.get(id) ?? id.replace("did:agent:", "agent ") : "nobody");
  }, [network?.agents, events]);

  const stopped = network?.health.kill_switch === "on";
  const checkChain = () => action.run("chain", async () => setChain(await get<ChainReport>("/audit/verify")));

  return (
    <div className="min-h-screen">
      <header className="z-10 sm:sticky sm:top-0 border-b border-line bg-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
          <h1 className="text-xl font-bold">AgentMesh</h1>
          {network && (
            <p className="text-sm text-soft">
              {network.health.llm_enabled ? `Notes written by ${network.health.llm_mode}` : "Local mode: rule-based agents, no AI model"}
              {!connected && <span className="ml-2 font-semibold text-bad">Live updates paused, reconnecting</span>}
            </p>
          )}
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <Button onClick={checkChain} busy={action.busy === "chain"} title="Recompute every hash in the audit log">
              {!chain || (chain.ok && chain.head !== network?.health.audit_head) ? "Check audit chain" : chain.ok ? `✓ ${chain.checked} events intact` : `✕ Broken at event ${chain.broken_at_seq}`}
            </Button>
            <ConfirmButton label={action.busy === "reset" ? "Resetting" : "Reset demo"} confirm="Wipe and restart?"
              busy={action.busy === "reset"} disabled={!network}
              onConfirm={() => action.run("reset", async () => { await operate("/demo/reset"); await refresh(); })} />
            <Button kind={stopped ? "primary" : "danger"} busy={action.busy === "kill"} disabled={!network}
              onClick={() => action.run("kill", async () => {
                await operate(stopped ? "/governance/reset-kill-switch" : "/governance/kill-switch");
                await refresh();
              })}>
              {stopped ? "Allow work again" : "Stop all agents"}
            </Button>
          </div>
        </div>
        <nav className="mx-auto flex max-w-7xl gap-1 overflow-x-auto px-3" role="tablist" aria-label="Sections">
          {(Object.keys(TABS) as Tab[]).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}
              className={`whitespace-nowrap border-b-4 px-3 py-2 text-sm font-semibold ${
                tab === t ? "border-blue text-ink" : "border-transparent text-soft hover:text-ink"}`}>
              {TABS[t]}
            </button>
          ))}
        </nav>
      </header>
      <main className="mx-auto max-w-7xl space-y-4 px-4 py-5">
        {stopped && <Notice>All agents are stopped. Work in progress was discarded. Press “Allow work again” to resume it.</Notice>}
        {action.error && <Notice>{action.error}</Notice>}
        {error && <Notice>{error}</Notice>}
        {!network ? (
          !error && <p className="py-20 text-center text-soft">Loading the network</p>
        ) : tab === "network" ? <NetworkTab network={network} events={events} name={name} refresh={refresh} />
          : tab === "attacks" ? <Attacks network={network} events={events} name={name} />
          : tab === "replay" ? <Replay network={network} name={name} />
          : <Metrics network={network} events={events} name={name} />}
      </main>
    </div>
  );
}
