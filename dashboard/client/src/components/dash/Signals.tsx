import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { RichTrade, Signal } from "./lib";
import { etDateTime, themeName } from "./lib";
import { Chip, Tag } from "./ui";

type Market = { id: string; question: string; outcomes: { outcome_name: string; current_price: number }[]; change_pp: number; volume_usd: number };

const MIN_STRENGTH = 1.0; // the bot's MIN_EDGE_SCORE: weaker signals are logged but never acted on

export function Signals({ trades, paused }: { trades: RichTrade[]; paused: string[] }) {
  const [view, setView] = useState<"signals" | "markets">("signals");
  const [cryptoOnly, setCryptoOnly] = useState(true);
  const [bigOnly, setBigOnly] = useState(false);
  const sigQ = useQuery<Signal[]>({ queryKey: ["/api/signals"], refetchInterval: 60_000 });
  const mkQ = useQuery<Market[]>({ queryKey: ["/api/markets"], refetchInterval: 5 * 60_000, enabled: view === "markets" });

  // Each market move is logged once per outcome (Yes and No mirror each other): keep one row.
  const seen = new Set<string>();
  const signals = (sigQ.data || []).filter(s => {
    const k = `${s.timestamp}|${s.market_id}`;
    if (seen.has(k)) return false;
    const yesTwin = (sigQ.data || []).find(o => o !== s && o.timestamp === s.timestamp && o.market_id === s.market_id && o.outcome === "Yes");
    if (s.outcome !== "Yes" && yesTwin) return false;
    seen.add(k);
    return true;
  }).filter(s => (!cryptoOnly || s.theme === "crypto_major") && (!bigOnly || Math.abs(s.change_pp) >= 5));

  function outcomeOf(s: Signal): { text: string; tone: "gain" | "plain" | "faint" | "lock" } {
    const t = trades.find(tr => s.market_id.startsWith(tr.signal_id) && tr.signal_id &&
      Math.abs(new Date(tr.open_date).getTime() - new Date(s.timestamp).getTime()) < 20 * 60_000);
    if (t) return { text: `Traded ${t.symbol}`, tone: "gain" };
    if (s.theme && paused.includes(s.theme)) return { text: "Theme paused", tone: "faint" };
    if (s.trade_eligible === 0) return { text: "Not tradable", tone: "faint" };
    if (s.edge_score < MIN_STRENGTH) return { text: "Too small", tone: "faint" };
    return { text: "Passed over", tone: "plain" };
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Chip active={view === "signals"} onClick={() => setView("signals")}>Odds moves</Chip>
        <Chip active={view === "markets"} onClick={() => setView("markets")}>Markets watched</Chip>
        {view === "signals" && <>
          <span className="mx-2 h-5 w-px bg-rule" />
          <Chip active={cryptoOnly} onClick={() => setCryptoOnly(v => !v)}>Crypto only</Chip>
          <Chip active={bigOnly} onClick={() => setBigOnly(v => !v)}>Moves of 5 points or more</Chip>
          <span className="ml-auto text-sm text-ink-muted">{signals.length} moves</span>
        </>}
      </div>

      {view === "signals" ? (
        <>
          <p className="max-w-[70ch] text-sm text-ink-muted">
            Each row is a Polymarket market whose odds moved 3 points or more over 24 hours. "Passed over" usually means
            the move pointed against the 28-day trend or a crypto trade was already open; the reason is in "What the bot did" on the Overview.
          </p>
          <div className="overflow-x-auto rounded-xl bg-panel">
            <table className="data-table w-full min-w-[820px] text-sm">
              <thead>
                <tr className="text-left text-ink-muted">
                  <th className="px-4 py-3 font-medium">When (ET)</th>
                  <th className="px-4 py-3 font-medium">Market</th>
                  <th className="px-4 py-3 text-right font-medium">Odds</th>
                  <th className="px-4 py-3 text-right font-medium">Move</th>
                  <th className="px-4 py-3 font-medium">Would trade</th>
                  <th className="px-4 py-3 font-medium">Outcome</th>
                </tr>
              </thead>
              <tbody>
                {sigQ.isLoading && <tr><td colSpan={6} className="px-4 py-10 text-center text-ink-muted">Loading…</td></tr>}
                {!sigQ.isLoading && signals.length === 0 && (
                  <tr><td colSpan={6} className="px-4 py-10 text-center text-ink-muted">No odds moves match these filters. Try turning off "Crypto only".</td></tr>
                )}
                {signals.slice(0, 100).map((s, i) => {
                  const o = outcomeOf(s);
                  return (
                    <tr key={i} className="border-t border-rule">
                      <td className="whitespace-nowrap px-4 py-3 text-ink-muted">{etDateTime(s.timestamp)}</td>
                      <td className="px-4 py-3">
                        <div className="max-w-[420px] truncate" title={s.market_name}>{s.market_name}</div>
                        <div className="text-xs text-ink-faint">{themeName(s.theme || "")}{s.outcome !== "Yes" ? `, outcome "${s.outcome}"` : ""}</div>
                      </td>
                      <td className="num whitespace-nowrap px-4 py-3 text-right">
                        <span className="text-ink-faint">{s.old_prob.toFixed(0)}% → </span>{s.new_prob.toFixed(0)}%
                      </td>
                      <td className={`num px-4 py-3 text-right font-medium ${s.change_pp > 0 ? "text-gain" : "text-loss"}`}>
                        {s.change_pp > 0 ? "+" : "−"}{Math.abs(s.change_pp).toFixed(1)}
                      </td>
                      <td className="px-4 py-3 font-medium">{s.correlated_instrument}</td>
                      <td className="px-4 py-3"><Tag tone={o.tone}>{o.text}</Tag></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      ) : (
        <div className="overflow-x-auto rounded-xl bg-panel">
          <table className="data-table w-full min-w-[640px] text-sm">
            <thead>
              <tr className="text-left text-ink-muted">
                <th className="px-4 py-3 font-medium">Market</th>
                <th className="px-4 py-3 text-right font-medium">Yes odds</th>
                <th className="px-4 py-3 text-right font-medium">Last move</th>
                <th className="px-4 py-3 text-right font-medium">Volume</th>
              </tr>
            </thead>
            <tbody>
              {mkQ.isLoading && <tr><td colSpan={4} className="px-4 py-10 text-center text-ink-muted">Loading…</td></tr>}
              {(mkQ.data || []).map(m => {
                const yes = m.outcomes.find(o => o.outcome_name === "Yes");
                return (
                  <tr key={m.id} className="border-t border-rule">
                    <td className="px-4 py-3"><div className="max-w-[560px] truncate" title={m.question}>{m.question}</div></td>
                    <td className="num px-4 py-3 text-right">{yes ? `${(yes.current_price * 100).toFixed(1)}%` : "–"}</td>
                    <td className="num px-4 py-3 text-right text-ink-muted">{m.change_pp ? `${m.change_pp.toFixed(1)} pts` : "–"}</td>
                    <td className="num px-4 py-3 text-right text-ink-muted">${(m.volume_usd / 1e6).toFixed(1)}M</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
