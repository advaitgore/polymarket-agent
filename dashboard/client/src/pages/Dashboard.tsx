import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import type { Overview as OverviewT, RichTrade } from "@/components/dash/lib";
import { ago, etDateTime, etTime } from "@/components/dash/lib";
import { Overview } from "@/components/dash/Overview";
import { Trades } from "@/components/dash/Trades";
import { Performance } from "@/components/dash/Performance";
import { Signals } from "@/components/dash/Signals";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "trades", label: "Trades" },
  { id: "performance", label: "Performance" },
  { id: "signals", label: "Signals" },
] as const;
type TabId = typeof TABS[number]["id"];

export default function Dashboard() {
  const [tab, setTab] = useState<TabId>("overview");
  const ovQ = useQuery<OverviewT>({ queryKey: ["/api/overview"], refetchInterval: 60_000 });
  const trQ = useQuery<RichTrade[]>({ queryKey: ["/api/rich-trades"], refetchInterval: 60_000 });
  const ov = ovQ.data;
  const trades = trQ.data || [];
  const paused = ov?.config.paused_themes || [];
  const openCount = trades.filter(t => t.status === "OPEN").length;

  return (
    <div className="min-h-full">
      <header className="sticky top-0 z-20 border-b border-rule bg-night/95 backdrop-blur">
        <div className="mx-auto flex max-w-[1240px] flex-wrap items-center justify-between gap-x-6 gap-y-2 px-5 pt-5">
          <div className="flex items-center gap-3">
            <Mark />
            <div>
              <h1 className="text-lg font-semibold leading-tight">Trend bot</h1>
              <p className="text-xs text-ink-faint">Paper trading with a simulated $1,000. No real money.</p>
            </div>
          </div>
          <BotStatus ov={ov} />
        </div>
        <nav className="no-scrollbar mx-auto mt-4 flex max-w-[1240px] gap-1 overflow-x-auto px-3" aria-label="Sections">
          {TABS.map(t => (
            <button
              key={t.id}
              onClick={() => setTab(t.id)}
              aria-current={tab === t.id ? "page" : undefined}
              className={`relative whitespace-nowrap px-3 pb-3 pt-1 text-sm transition-colors ${tab === t.id ? "text-ink font-semibold" : "text-ink-muted hover:text-ink"}`}
            >
              {t.label}
              {t.id === "trades" && openCount > 0 && <span className="num ml-1.5 text-lock">{openCount} open</span>}
              {tab === t.id && <span className="absolute inset-x-3 bottom-0 h-[2px] rounded bg-lock" />}
            </button>
          ))}
        </nav>
      </header>

      <main className="mx-auto max-w-[1240px] px-5 py-6">
        {ovQ.isError && (
          <p className="mb-4 rounded-lg bg-loss-soft px-4 py-3 text-sm text-loss">
            Couldn't reach the dashboard server. The page will retry on its own.
          </p>
        )}
        {tab === "overview" && <Overview ov={ov} trades={trades} />}
        {tab === "trades" && <Trades trades={trades} paused={paused} />}
        {tab === "performance" && <Performance ov={ov} />}
        {tab === "signals" && <Signals trades={trades} paused={paused} />}
      </main>
    </div>
  );
}

function BotStatus({ ov }: { ov?: OverviewT }) {
  if (!ov) return <span className="text-sm text-ink-muted">Checking the bot…</span>;
  const { running_window, last_run, next_run } = ov.bot;
  const stale = running_window && last_run && Date.now() - new Date(last_run).getTime() > 40 * 60_000;
  const dot = stale ? "bg-loss" : running_window ? "bg-gain" : "bg-ink-faint";
  const text = stale
    ? `No check since ${etTime(last_run!)} ET. The bot may be stuck.`
    : running_window
      ? `Running, checks every 15 min. Last check ${ago(last_run)}.`
      : `Markets closed. Next check ${next_run ? etDateTime(next_run) : "on the next weekday"} ET.`;
  return (
    <p className="flex items-center gap-2 text-sm text-ink-muted">
      <span className={`h-2 w-2 rounded-full ${dot}`} aria-hidden />
      {text}
    </p>
  );
}

function Mark() {
  // A rising-then-falling trend line inside a rounded square: the bot rides the trend either way.
  return (
    <svg width="32" height="32" viewBox="0 0 32 32" aria-hidden>
      <rect width="32" height="32" rx="8" fill="#1B2333" />
      <path d="M6 22 L12 14 L17 17 L26 8" stroke="#E9B949" strokeWidth="2.2" fill="none" strokeLinecap="round" strokeLinejoin="round" />
      <circle cx="26" cy="8" r="2.2" fill="#E8ECF3" />
    </svg>
  );
}
