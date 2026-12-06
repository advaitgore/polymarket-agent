import type { ReactNode } from "react";

export function Panel({ title, aside, children, className = "" }: { title: string; aside?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`rounded-xl bg-panel p-5 ${className}`}>
      <header className="mb-4 flex items-baseline justify-between gap-3">
        <h2 className="text-[15px] font-semibold">{title}</h2>
        {aside && <span className="text-xs text-ink-faint">{aside}</span>}
      </header>
      {children}
    </section>
  );
}

export function Chip({ active, onClick, children }: { active: boolean; onClick: () => void; children: ReactNode }) {
  return (
    <button
      onClick={onClick}
      aria-pressed={active}
      className={`rounded-full px-3 py-1 text-sm transition-colors ${active ? "bg-ink text-night font-medium" : "bg-panel text-ink-muted hover:text-ink"}`}
    >
      {children}
    </button>
  );
}

export function Tag({ children, tone = "plain" }: { children: ReactNode; tone?: "plain" | "gain" | "loss" | "lock" | "faint" }) {
  const cls = {
    plain: "bg-panel-raised text-ink",
    gain: "bg-gain-soft text-gain",
    loss: "bg-loss-soft text-loss",
    lock: "bg-lock-soft text-lock",
    faint: "bg-transparent text-ink-faint ring-1 ring-rule",
  }[tone];
  return <span className={`inline-block whitespace-nowrap rounded-md px-1.5 py-0.5 text-xs font-medium ${cls}`}>{children}</span>;
}

export function ChartTip({ active, payload, label, fmt, name, labelFn }: any) {
  if (!active || !payload?.length) return null;
  return (
    <div className="rounded-lg bg-panel-raised px-3 py-2 text-xs shadow-lg ring-1 ring-rule">
      <div className="text-ink-muted">{typeof labelFn === "function" ? labelFn(label) : label}</div>
      <div className="num mt-0.5 text-sm font-medium">{fmt ? fmt(payload[0].value) : payload[0].value}</div>
      {name && <div className="text-ink-faint">{name}</div>}
    </div>
  );
}
