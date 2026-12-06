import { useQuery } from "@tanstack/react-query";
import { Area, AreaChart, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { ActivityEvent, Overview as OverviewT, RichTrade, Trend } from "./lib";
import { ago, etDate, etDateTime, money, pct, price } from "./lib";
import { TradeLadder } from "./TradeLadder";
import { Panel, ChartTip } from "./ui";

export function Overview({ ov, trades }: { ov?: OverviewT; trades: RichTrade[] }) {
  const trendQ = useQuery<Trend[]>({ queryKey: ["/api/trend"], refetchInterval: 15 * 60_000 });
  const actQ = useQuery<{ events: ActivityEvent[] }>({ queryKey: ["/api/activity"], refetchInterval: 60_000 });
  const open = trades.filter(t => t.status === "OPEN");

  return (
    <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">
      <div className="flex flex-col gap-5 min-w-0">
        {/* Account */}
        <section className="flex flex-wrap items-end justify-between gap-x-10 gap-y-4 px-1">
          <div>
            <p className="text-sm text-ink-muted">Account value</p>
            <p className="num text-5xl font-semibold tracking-tight">{ov ? money(ov.equity) : "–"}</p>
            <p className="mt-1 text-sm text-ink-muted">
              <span className={ov && ov.return_pct >= 0 ? "text-gain" : "text-loss"}>{ov ? pct(ov.return_pct) : "–"}</span>
              {ov && <> since {etDate(ov.started)}, starting from {money(ov.account_base, { whole: true })}</>}
            </p>
          </div>
          <dl className="flex flex-wrap gap-x-8 gap-y-3 text-sm">
            <Stat term="Closed trades" value={ov ? money(ov.realized, { sign: true }) : "–"} cls={ov && ov.realized < 0 ? "text-loss" : "text-gain"} />
            <Stat term="Open trade" value={ov ? money(ov.unrealized, { sign: true }) : "–"} cls={ov && ov.unrealized < 0 ? "text-loss" : ov?.unrealized ? "text-gain" : ""} />
            <Stat term="Worst drop" value={ov ? money(ov.max_drawdown) : "–"} cls="text-ink" note={ov ? pct(ov.max_drawdown_pct) : undefined} />
          </dl>
        </section>

        {/* Open trade */}
        <Panel title={open.length > 1 ? `Open trades (${open.length})` : "Open trade"}>
          {open.length === 0 ? (
            <p className="text-sm text-ink-muted">
              No open trade. The bot waits for a crypto signal that points the same way as the 28-day trend.
            </p>
          ) : (
            <div className="flex flex-col gap-10">{open.map(t => <TradeLadder key={t.trade_id} t={t} />)}</div>
          )}
        </Panel>

        {/* Equity */}
        <Panel title="Account value over time" aside={ov ? `${ov.stats.closed} closed trades` : undefined}>
          {ov && ov.curve.length > 1 ? (
            <ResponsiveContainer width="100%" height={180}>
              <AreaChart data={ov.curve} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
                <defs>
                  <linearGradient id="eqFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#4CC38A" stopOpacity={0.25} />
                    <stop offset="100%" stopColor="#4CC38A" stopOpacity={0} />
                  </linearGradient>
                </defs>
                <XAxis dataKey="date" tickFormatter={etDate} tick={{ fill: "#5C6880", fontSize: 11 }} axisLine={false} tickLine={false} minTickGap={40} />
                <YAxis domain={["auto", "auto"]} tickFormatter={v => `$${Math.round(v)}`} tick={{ fill: "#5C6880", fontSize: 11 }} axisLine={false} tickLine={false} width={52} />
                <ReferenceLine y={ov.account_base} stroke="#2B3547" strokeDasharray="4 4" />
                <Tooltip content={<ChartTip fmt={(v: number) => money(v)} labelFn={(l: string) => etDateTime(l)} name="Account value" />} />
                <Area type="stepAfter" dataKey="equity" stroke="#4CC38A" strokeWidth={2} fill="url(#eqFill)" />
              </AreaChart>
            </ResponsiveContainer>
          ) : <p className="text-sm text-ink-muted">The chart appears after the first closed trade.</p>}
        </Panel>
      </div>

      <div className="flex flex-col gap-5 min-w-0">
        <Panel title="28-day trend" aside="decides long or short">
          {trendQ.isLoading ? <p className="text-sm text-ink-muted">Loading prices…</p> :
            trendQ.isError || !trendQ.data ? <p className="text-sm text-ink-muted">Couldn't load prices from Yahoo. It retries every 15 minutes.</p> :
              <div className="flex flex-col divide-y divide-rule">{trendQ.data.map(tr => <TrendRow key={tr.symbol} tr={tr} />)}</div>}
        </Panel>

        <Panel title="What the bot did" aside="recent">
          {!actQ.data ? <p className="text-sm text-ink-muted">Loading…</p> :
            actQ.data.events.length === 0 ? <p className="text-sm text-ink-muted">Nothing yet.</p> :
              <ol className="flex flex-col gap-3">
                {actQ.data.events.filter(e => !(e.kind === "skip" && /theme paused|cooling down/.test(e.detail || ""))).slice(0, 10).map((e, i) => <ActivityRow key={i} e={e} />)}
              </ol>}
        </Panel>
      </div>
    </div>
  );
}

function Stat({ term, value, cls = "", note }: { term: string; value: string; cls?: string; note?: string }) {
  return (
    <div>
      <dt className="text-ink-muted">{term}</dt>
      <dd className={`num whitespace-nowrap text-lg font-medium ${cls}`}>{value}{note && <span className="ml-1.5 text-xs text-ink-faint">{note}</span>}</dd>
    </div>
  );
}

const COIN: Record<string, string> = { "BTC-USD": "Bitcoin", "ETH-USD": "Ethereum" };

function TrendRow({ tr }: { tr: Trend }) {
  const name = COIN[tr.underlying] || tr.underlying;
  const up = tr.direction === "up";
  const flipAt = tr.next_reference;
  const weekOut = tr.week_references.length ? tr.week_references[tr.week_references.length - 1] : null;
  const gap = flipAt && tr.price ? (flipAt / tr.price - 1) * 100 : null;
  const data = tr.history.slice(-60);
  return (
    <div className="py-3 first:pt-0 last:pb-0">
      <div className="flex items-baseline justify-between gap-3">
        <p className="font-medium">{name} <span className="text-ink-faint text-sm">trades {tr.symbol}</span></p>
        <p className={`text-sm font-medium ${tr.direction === "unknown" ? "text-ink-muted" : up ? "text-gain" : "text-loss"}`}>
          {tr.direction === "unknown" ? "No data" : up ? "Uptrend: longs only" : "Downtrend: shorts only"}
        </p>
      </div>
      <div className="mt-2 h-20">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 2, right: 2, bottom: 2, left: 2 }}>
            <YAxis hide domain={["dataMin", "dataMax"]} />
            {tr.reference && <ReferenceLine y={tr.reference} stroke="#5C6880" strokeDasharray="3 3" ifOverflow="extendDomain" />}
            <Line type="monotone" dataKey="close" dot={false} strokeWidth={1.75} stroke={up ? "#4CC38A" : "#F2706B"} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <p className="mt-2 text-sm text-ink-muted">
        <span className="num text-ink">{price(tr.price)}</span>, {" "}
        <span className={up ? "text-gain" : "text-loss"}>{pct(tr.change_pct)}</span> vs. 28 days ago
      </p>
      {flipAt && (
        <p className="mt-1 text-sm text-ink-muted">
          Turns {up ? "down" : "up"} if it closes {up ? "below" : "above"} <span className="num text-ink">{price(flipAt)}</span>
          {gap !== null && <> ({pct(gap)} from here)</>}
          {weekOut && <>. In a week that level is about <span className="num text-ink">{price(weekOut)}</span>.</>}
        </p>
      )}
    </div>
  );
}

const DOT: Record<ActivityEvent["kind"], string> = {
  opened: "bg-ink", closed: "bg-ink-muted", stop: "bg-lock", skip: "bg-rule",
};

function ActivityRow({ e }: { e: ActivityEvent }) {
  return (
    <li className="grid grid-cols-[10px_minmax(0,1fr)] gap-3">
      <span className={`mt-1.5 h-2 w-2 rounded-full ${DOT[e.kind]}`} />
      <div>
        <p className="text-sm">
          {e.text}
          {e.pnl !== undefined && <span className={`num ml-1.5 ${e.pnl >= 0 ? "text-gain" : "text-loss"}`}>{money(e.pnl, { sign: true })}</span>}
          {e.count && e.count > 1 ? <span className="ml-1.5 text-ink-faint">({e.count}{e.kind === "stop" ? " moves" : " signals"})</span> : null}
        </p>
        <p className="text-xs text-ink-faint">
          {e.detail ? `${e.detail}. ` : ""}{etDateTime(e.time)} ET, {ago(e.time)}
        </p>
      </div>
    </li>
  );
}
