import { useQuery } from "@tanstack/react-query";
import { Area, AreaChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Overview } from "./lib";
import { etDate, etDateTime, exitName, money, pct, themeName } from "./lib";
import { ChartTip, Panel, Tag } from "./ui";

export function Performance({ ov }: { ov?: Overview }) {
  const logQ = useQuery<{ log: string }>({ queryKey: ["/api/log"], refetchInterval: 60_000 });
  if (!ov) return <p className="text-ink-muted">Loading…</p>;
  const s = ov.stats;
  const axis = { tick: { fill: "#5C6880", fontSize: 11 }, axisLine: false, tickLine: false } as const;

  return (
    <div className="flex flex-col gap-5">
      <dl className="grid grid-cols-2 gap-x-8 gap-y-5 rounded-xl bg-panel p-5 sm:grid-cols-3 lg:grid-cols-6">
        <Fig term="Total return" value={pct(ov.return_pct)} cls={ov.return_pct >= 0 ? "text-gain" : "text-loss"} note={`${money(ov.realized + ov.unrealized, { sign: true })} incl. open trade`} />
        <Fig term="Win rate" value={s.win_rate !== null ? `${Math.round(s.win_rate)}%` : "–"} note={`${s.wins} won, ${s.losses} lost`} />
        <Fig term="Average win" value={money(s.avg_win)} cls="text-gain" note={`average loss ${money(s.avg_loss)}`} />
        <Fig term="Profit factor" value={s.profit_factor !== null ? s.profit_factor.toFixed(2) : "–"} note="won ÷ lost, above 1 is profitable" />
        <Fig term="Worst drop" value={money(ov.max_drawdown)} cls="text-loss" note={`${pct(ov.max_drawdown_pct)} from a high`} />
        <Fig term="Best / worst trade" value={`${money(s.best, { sign: true })}`} cls="text-gain" note={`worst ${money(s.worst)}`} />
      </dl>

      <Panel title="Account value" aside="closed trades plus the open one">
        <ResponsiveContainer width="100%" height={240}>
          <AreaChart data={ov.curve} syncId="perf" margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
            <defs>
              <linearGradient id="perfFill" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#4CC38A" stopOpacity={0.25} />
                <stop offset="100%" stopColor="#4CC38A" stopOpacity={0} />
              </linearGradient>
            </defs>
            <XAxis dataKey="date" tickFormatter={etDate} minTickGap={50} {...axis} />
            <YAxis domain={["auto", "auto"]} tickFormatter={v => `$${Math.round(v)}`} width={56} {...axis} />
            <ReferenceLine y={ov.account_base} stroke="#2B3547" strokeDasharray="4 4" />
            <Tooltip content={<ChartTip fmt={(v: number) => money(v)} labelFn={etDateTime} name="Account value" />} />
            <Area type="stepAfter" dataKey="equity" stroke="#4CC38A" strokeWidth={2} fill="url(#perfFill)" />
          </AreaChart>
        </ResponsiveContainer>
        <p className="mt-4 mb-1 text-sm text-ink-muted">Below the previous high</p>
        <ResponsiveContainer width="100%" height={110}>
          <AreaChart data={ov.curve} syncId="perf" margin={{ top: 0, right: 4, bottom: 0, left: 0 }}>
            <XAxis dataKey="date" hide />
            <YAxis tickFormatter={v => `$${Math.round(v)}`} width={56} {...axis} />
            <Tooltip content={<ChartTip fmt={(v: number) => money(v)} labelFn={etDateTime} name="Below the high" />} />
            <Area type="stepAfter" dataKey="drawdown" stroke="#F2706B" strokeWidth={1.5} fill="#F2706B" fillOpacity={0.15} />
          </AreaChart>
        </ResponsiveContainer>
      </Panel>

      <div className="grid gap-5 lg:grid-cols-2">
        <Panel title="By theme" aside="only crypto takes new trades">
          <Table
            head={["Theme", "Trades", "Won", "Result"]}
            rows={ov.by_theme.map(g => [
              <span key="t">{themeName(g.key)} {g.paused ? <Tag tone="faint">paused</Tag> : <Tag tone="gain">active</Tag>}{g.open ? <span className="ml-1.5 text-xs text-lock">{g.open} open</span> : null}</span>,
              g.trades, g.trades ? `${Math.round(g.wins / g.trades * 100)}%` : "–",
              <span key="p" className={g.pnl >= 0 ? "text-gain" : "text-loss"}>{money(g.pnl, { sign: true })}</span>,
            ])}
          />
        </Panel>
        <Panel title="By how trades ended">
          <Table
            head={["Ending", "Trades", "Won", "Result"]}
            rows={ov.by_exit.map(g => [
              <span key="l">{exitName(g.key)}</span>, g.trades,
              g.trades ? `${Math.round(g.wins / g.trades * 100)}%` : "–",
              <span key="p" className={g.pnl >= 0 ? "text-gain" : "text-loss"}>{money(g.pnl, { sign: true })}</span>,
            ])}
          />
        </Panel>
      </div>

      <details className="rounded-xl bg-panel p-5">
        <summary className="cursor-pointer text-[15px] font-semibold">Bot log <span className="font-normal text-ink-faint text-sm">(last 60 lines)</span></summary>
        <pre className="mt-4 max-h-80 overflow-auto whitespace-pre-wrap break-all font-mono text-xs leading-relaxed text-ink-muted">
          {logQ.data?.log || "Loading…"}
        </pre>
      </details>
    </div>
  );
}

function Fig({ term, value, note, cls = "" }: { term: string; value: string; note?: string; cls?: string }) {
  return (
    <div>
      <dt className="text-sm text-ink-muted">{term}</dt>
      <dd className={`num mt-0.5 text-2xl font-semibold ${cls}`}>{value}</dd>
      {note && <dd className="mt-0.5 text-xs text-ink-faint">{note}</dd>}
    </div>
  );
}

function Table({ head, rows }: { head: string[]; rows: React.ReactNode[][] }) {
  return (
    <table className="w-full text-sm">
      <thead>
        <tr className="text-ink-muted">
          {head.map((h, i) => <th key={h} className={`pb-2 font-medium ${i ? "text-right" : "text-left"}`}>{h}</th>)}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} className="border-t border-rule">
            {r.map((c, j) => <td key={j} className={`py-2.5 ${j ? "num text-right" : ""}`}>{c}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
