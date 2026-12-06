import type { RichTrade } from "./lib";
import { money, price, rMult, sideName, etDate } from "./lib";

/**
 * The open trade drawn on a track measured in units of risk (R), profit always to the right.
 * Original stop at -1R, entry at 0, the trailed stop, and the current price. The stretch between
 * entry and a stop that has moved into profit is shaded amber: that money is locked in.
 */
export function TradeLadder({ t }: { t: RichTrade }) {
  const s = t.side === "BUY" ? 1 : -1;
  const unit = t.take_profit !== null ? Math.abs(t.take_profit - t.entry_price) / 2 : null;
  if (!unit) return <p className="text-ink-muted text-sm">Not enough data to draw this trade.</p>;

  const toR = (p: number) => ((p - t.entry_price) * s) / unit;
  const origStop = t.entry_price - s * unit;
  const stopR = t.stop_loss !== null ? toR(t.stop_loss) : -1;
  const nowR = toR(t.mark_price);
  const tpR = 2;
  const lo = -1.25;
  const hi = Math.max(nowR, stopR, t.uses_take_profit ? tpR : 1.5) + 0.6;
  const x = (r: number) => `${((r - lo) / (hi - lo)) * 100}%`;
  const ticks: number[] = [];
  for (let k = -1; k <= Math.floor(hi); k++) ticks.push(k);

  const locked = t.locked_pnl ?? 0;
  const daysLeft = t.max_hold_days !== null ? Math.max(0, t.max_hold_days - t.days_held) : null;
  const winning = t.pnl >= 0;

  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2">
        <div className="flex items-baseline gap-3">
          <h2 className="text-2xl font-semibold tracking-tight">{t.symbol}</h2>
          <span className={`text-sm font-medium ${s > 0 ? "text-gain" : "text-loss"}`}>{sideName(t.side)}</span>
          <span className="text-sm text-ink-muted">since {etDate(t.open_date)}</span>
        </div>
        <div className="flex items-baseline gap-3">
          <span className={`num text-3xl font-semibold ${winning ? "text-gain" : "text-loss"}`}>{money(t.pnl, { sign: true })}</span>
          <span className="num text-sm text-ink-muted">{rMult(t.r_multiple)} of risk</span>
        </div>
      </div>

      {/* Track */}
      <div className="relative mt-20 mb-24 h-3" role="img"
        aria-label={`Price ${price(t.mark_price)}, stop ${price(t.stop_loss)}, entry ${price(t.entry_price)}`}>
        <div className="absolute inset-0 rounded-full bg-panel-raised" />
        <div className="absolute inset-y-0 rounded-l-full bg-loss-soft" style={{ left: x(lo), width: `calc(${x(0)} - ${x(lo)})` }} />
        {stopR > 0 && (
          <div className="absolute inset-y-0 bg-lock" style={{ left: x(0), width: `calc(${x(stopR)} - ${x(0)})` }} />
        )}
        {nowR > Math.max(stopR, 0) && (
          <div className="absolute inset-y-0 bg-gain-soft" style={{ left: x(Math.max(stopR, 0)), width: `calc(${x(nowR)} - ${x(Math.max(stopR, 0))})` }} />
        )}
        {ticks.map(k => (
          <div key={k} className="absolute top-full mt-1 -translate-x-1/2 text-[11px] text-ink-faint num" style={{ left: x(k) }}>
            {k === 0 ? "0" : `${k > 0 ? "+" : "−"}${Math.abs(k)}R`}
          </div>
        ))}
        {/* Entry */}
        <Marker left={x(0)} below label="Entry" value={price(t.entry_price)} className="bg-ink" />
        {/* Original stop */}
        {Math.abs(stopR + 1) > 0.05 && (
          <Marker left={x(-1)} below label="First stop" value={price(origStop)} className="bg-ink-faint" />
        )}
        {/* Old take-profit, shown faintly only when this theme still uses it */}
        {t.uses_take_profit && <Marker left={x(tpR)} below label="Take-profit" value={price(t.take_profit)} className="bg-gain" />}
        {/* Current stop */}
        <Marker left={x(stopR)} label="Stop now" value={price(t.stop_loss)} className="bg-lock" />
        {/* Current price */}
        <div className="ladder-marker absolute -top-2 bottom-[-8px] w-[3px] -translate-x-1/2 rounded bg-ink" style={{ left: x(nowR) }}>
          <div className="absolute bottom-full mb-1 left-1/2 -translate-x-1/2 whitespace-nowrap text-center">
            <div className="num text-sm font-semibold">{price(t.mark_price)}</div>
          </div>
        </div>
      </div>

      <dl className="grid grid-cols-2 sm:grid-cols-4 gap-x-6 gap-y-3 text-sm">
        <Fact term="Locked in by the stop" value={money(locked, { sign: true })} cls={locked > 0 ? "text-lock" : locked < 0 ? "text-loss" : ""}
          note={locked > 0 ? "kept even if price turns" : "at risk if the stop is hit"} />
        <Fact term="Risked at entry" value={money(t.initial_risk)} note="1R" />
        <Fact term="Days held" value={`${t.days_held}${t.max_hold_days ? ` of ${t.max_hold_days}` : ""}`}
          note={daysLeft !== null ? `${daysLeft} trading days left` : undefined} />
        <Fact term="Exit plan" value={t.uses_take_profit ? "Stop or take-profit" : "Ride the trend"}
          note={t.uses_take_profit ? "or time limit" : "trailing stop, trend flip or time limit"} />
      </dl>
      {t.market_name && <p className="mt-4 text-sm text-ink-muted">Opened on: {t.market_name}</p>}
    </div>
  );
}

function Marker({ left, label, value, className, below }: { left: string; label: string; value: string; className: string; below?: boolean }) {
  return (
    <div className="absolute inset-y-[-6px] w-[2px] -translate-x-1/2" style={{ left }}>
      <div className={`absolute inset-0 rounded ${className}`} />
      <div className={`absolute left-1/2 -translate-x-1/2 whitespace-nowrap text-center ${below ? "top-full mt-7" : "bottom-full mb-7"}`}>
        <div className="text-[11px] text-ink-muted">{label}</div>
        <div className="num text-xs">{value}</div>
      </div>
    </div>
  );
}

function Fact({ term, value, note, cls = "" }: { term: string; value: string; note?: string; cls?: string }) {
  return (
    <div>
      <dt className="text-ink-muted">{term}</dt>
      <dd className={`num text-base font-medium ${cls}`}>{value}</dd>
      {note && <dd className="text-xs text-ink-faint">{note}</dd>}
    </div>
  );
}
