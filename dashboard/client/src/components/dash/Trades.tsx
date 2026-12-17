import { useState } from "react";
import type { RichTrade } from "./lib";
import { etDate, exitName, money, price, rMult, sideName, themeName } from "./lib";
import { Chip, Tag } from "./ui";

export function Trades({ trades, paused }: { trades: RichTrade[]; paused: string[] }) {
  const [status, setStatus] = useState<"all" | "OPEN" | "CLOSED">("all");
  const [theme, setTheme] = useState<string>("all");
  const [showAll, setShowAll] = useState(false);
  const themes = Array.from(new Set(trades.map(t => t.theme)));
  const rows = trades.filter(t => (status === "all" || t.status === status) && (theme === "all" || t.theme === theme));
  const shown = showAll ? rows : rows.slice(0, 25);
  const total = rows.filter(t => t.status === "CLOSED").reduce((s, t) => s + t.pnl, 0);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Chip active={status === "all"} onClick={() => setStatus("all")}>All</Chip>
        <Chip active={status === "OPEN"} onClick={() => setStatus("OPEN")}>Open</Chip>
        <Chip active={status === "CLOSED"} onClick={() => setStatus("CLOSED")}>Closed</Chip>
        <span className="mx-2 h-5 w-px bg-rule" />
        <Chip active={theme === "all"} onClick={() => setTheme("all")}>Every theme</Chip>
        {themes.map(th => (
          <Chip key={th} active={theme === th} onClick={() => setTheme(th)}>{themeName(th)}</Chip>
        ))}
        <span className="ml-auto text-sm text-ink-muted">
          {rows.length} trades, closed result <span className={`num ${total >= 0 ? "text-gain" : "text-loss"}`}>{money(total, { sign: true })}</span>
        </span>
      </div>

      <div className="overflow-x-auto rounded-xl bg-panel">
        <table className="data-table w-full min-w-[860px] text-sm">
          <thead>
            <tr className="text-left text-ink-muted">
              <Th>Opened</Th><Th>Trade</Th><Th>Theme</Th><Th right>Days</Th><Th right>Entry</Th>
              <Th right>Exit / now</Th><Th right>Result</Th><Th right>Of risk</Th><Th>How it ended</Th>
            </tr>
          </thead>
          <tbody>
            {shown.length === 0 && (
              <tr><td colSpan={9} className="px-4 py-10 text-center text-ink-muted">No trades match these filters.</td></tr>
            )}
            {shown.map(t => (
              <tr key={t.trade_id || t.open_date} className="border-t border-rule">
                <Td className="whitespace-nowrap text-ink-muted">{etDate(t.open_date)}</Td>
                <Td>
                  <span className="font-semibold">{t.symbol}</span>{" "}
                  <span className={t.side === "BUY" ? "text-gain" : "text-loss"}>{sideName(t.side)}</span>
                  <div className="max-w-[280px] truncate text-xs text-ink-faint" title={t.market_name}>{t.market_name}</div>
                </Td>
                <Td className="whitespace-nowrap">
                  {themeName(t.theme)}{paused.includes(t.theme) && <span className="ml-1.5 text-xs text-ink-faint">paused</span>}
                </Td>
                <Td right className="num">{t.days_held}</Td>
                <Td right className="num">{price(t.entry_price)}</Td>
                <Td right className="num">{price(t.mark_price)}</Td>
                <Td right className={`num font-medium ${t.pnl > 0 ? "text-gain" : t.pnl < 0 ? "text-loss" : "text-ink-muted"}`}>{money(t.pnl, { sign: true })}</Td>
                <Td right className="num text-ink-muted">{rMult(t.r_multiple)}</Td>
                <Td className="whitespace-nowrap">
                  {t.status === "OPEN" ? <Tag tone="lock">Open</Tag> : <Tag tone={t.close_reason === "SL_HIT" ? "loss" : (t.close_reason === "TP_HIT" || t.close_reason === "TRAIL_STOP") ? "gain" : "plain"}>{exitName(t.close_reason)}</Tag>}
                  {t.status === "CLOSED" && <span className="ml-2 text-xs text-ink-faint">{etDate(t.close_date)}</span>}
                </Td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length > 25 && (
        <button onClick={() => setShowAll(v => !v)} className="self-start text-sm text-ink-muted underline-offset-4 hover:text-ink hover:underline">
          {showAll ? "Show the latest 25" : `Show all ${rows.length} trades`}
        </button>
      )}
    </div>
  );
}

function Th({ children, right }: { children: React.ReactNode; right?: boolean }) {
  return <th className={`px-4 py-3 font-medium ${right ? "text-right" : ""}`}>{children}</th>;
}
function Td({ children, right, className = "" }: { children: React.ReactNode; right?: boolean; className?: string }) {
  return <td className={`px-4 py-3 align-top ${right ? "text-right" : ""} ${className}`}>{children}</td>;
}
