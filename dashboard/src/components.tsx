import { useEffect } from "react";
import type { ReactNode } from "react";

import type { Candle } from "./types";
import { formatPrice } from "./format";

export function Mark({ size = 28 }: { size?: number }) {
  return (
    <svg className="mark" width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="8" fill="#FCD535" />
      <path d="M8.2 9.2h15.6v3.3h-6.1V23.2h-3.4V12.5H8.2V9.2z" fill="#181A20" />
    </svg>
  );
}

export function Icon({ name }: { name: string }) {
  const props = {
    width: 20,
    height: 20,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.6,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true,
  };
  if (name === "dashboard") {
    return (
      <svg {...props}>
        <rect x="3.5" y="3.5" width="7" height="7" rx="1.5" />
        <rect x="13.5" y="3.5" width="7" height="7" rx="1.5" />
        <rect x="3.5" y="13.5" width="7" height="7" rx="1.5" />
        <rect x="13.5" y="13.5" width="7" height="7" rx="1.5" />
      </svg>
    );
  }
  if (name === "assets") {
    return (
      <svg {...props}>
        <rect x="3" y="6" width="18" height="13" rx="2" />
        <path d="M3 10h18" />
        <path d="M7 15h4" />
      </svg>
    );
  }
  if (name === "orders") {
    return (
      <svg {...props}>
        <path d="M8 7h11M8 12h11M8 17h11" />
        <path d="M4.5 7h.01M4.5 12h.01M4.5 17h.01" />
      </svg>
    );
  }
  if (name === "positions") {
    return (
      <svg {...props}>
        <path d="M4 17l5-5 3.5 3.5L20 7" />
        <path d="M14 7h6v6" />
      </svg>
    );
  }
  if (name === "signals") {
    return (
      <svg {...props}>
        <path d="M4 6h16M4 12h10M4 18h13" />
        <path d="M16 16l4 2-4 2" />
      </svg>
    );
  }
  if (name === "markets") {
    return (
      <svg {...props}>
        <path d="M4 19V5M4 19h16" />
        <path d="M8 15v-3M12 15V8M16 15v-5" />
      </svg>
    );
  }
  return (
    <svg {...props}>
      <path d="M12 3l7 3v6c0 4.5-2.8 7.4-7 9-4.2-1.6-7-4.5-7-9V6l7-3z" />
      <path d="M9 12l2 2 4-4" />
    </svg>
  );
}

export function ModeBadge({ live }: { live: boolean }) {
  return (
    <span className={live ? "mode mode-live" : "mode mode-paper"} title={live ? "Live trading" : "Paper trading"}>
      {live ? "LIVE" : "PAPER"}
    </span>
  );
}

export function Empty({ title, body }: { title: string; body: string }) {
  return (
    <div className="empty">
      <div className="empty-mark" aria-hidden="true" />
      <h3>{title}</h3>
      <p>{body}</p>
    </div>
  );
}

export function Dialog({
  title,
  children,
  confirmLabel,
  danger,
  busy,
  onConfirm,
  onClose,
}: {
  title: string;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onClose: () => void;
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="overlay" role="presentation" onMouseDown={onClose}>
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="dialog-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <h2 id="dialog-title">{title}</h2>
        <div className="dialog-body">{children}</div>
        <div className="dialog-actions">
          <button type="button" className="btn-line" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="button" className={danger ? "btn-danger" : "btn-yellow"} onClick={onConfirm} disabled={busy}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}

function niceTime(ms: number): string {
  const date = new Date(ms);
  return date.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function CandleChart({ candles, currency }: { candles: Candle[]; currency?: string }) {
  if (candles.length === 0) {
    return (
      <Empty
        title="No candles yet"
        body="The bot publishes candles after it has loaded market data for this pair."
      />
    );
  }
  const view = candles.slice(-120);
  const width = 760;
  const height = 340;
  const padL = 12;
  const padR = 68;
  const padT = 16;
  const padB = 28;
  const volH = 56;
  const plotH = height - padT - padB - volH;
  let min = Math.min(...view.map((candle) => candle.low));
  let max = Math.max(...view.map((candle) => candle.high));
  if (min === max) {
    min -= 1;
    max += 1;
  }
  const span = max - min;
  const y = (price: number) => padT + ((max - price) / span) * plotH;
  const slot = (width - padL - padR) / view.length;
  const bodyW = Math.max(1.5, slot * 0.62);
  const maxVol = Math.max(...view.map((candle) => candle.volume), 1);
  const ticks = [max, (max + min) / 2, min];

  return (
    <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Price chart">
      {ticks.map((tick) => (
        <g key={tick}>
          <line x1={padL} x2={width - padR} y1={y(tick)} y2={y(tick)} className="grid-line" />
          <text x={width - padR + 8} y={y(tick) + 4} className="axis-text">
            {formatPrice(tick, currency)}
          </text>
        </g>
      ))}
      {view.map((candle, index) => {
        const x = padL + index * slot + slot / 2;
        const up = candle.close >= candle.open;
        const color = up ? "#0ECB81" : "#F6465D";
        const top = y(Math.max(candle.open, candle.close));
        const bottom = y(Math.min(candle.open, candle.close));
        const volY = padT + plotH + 10;
        const volBar = (candle.volume / maxVol) * (volH - 16);
        return (
          <g key={candle.time}>
            <line x1={x} x2={x} y1={y(candle.high)} y2={y(candle.low)} stroke={color} strokeWidth="1" />
            <rect x={x - bodyW / 2} y={top} width={bodyW} height={Math.max(1, bottom - top)} fill={color} />
            <rect
              x={x - bodyW / 2}
              y={volY + (volH - 16 - volBar)}
              width={bodyW}
              height={volBar}
              fill={color}
              opacity="0.35"
            />
          </g>
        );
      })}
      <text x={padL} y={height - 8} className="axis-text">
        {niceTime(view[0].time)}
      </text>
      <text x={width / 2} y={height - 8} className="axis-text" textAnchor="middle">
        {niceTime(view[Math.floor(view.length / 2)].time)}
      </text>
      <text x={width - padR} y={height - 8} className="axis-text" textAnchor="end">
        {niceTime(view[view.length - 1].time)}
      </text>
    </svg>
  );
}

export function PnlChart({ points }: { points: { date: string; value: number }[] }) {
  if (points.length < 2) {
    return <Empty title="No closed trades to chart" body="The line appears after the first trade closes." />;
  }
  const width = 760;
  const height = 240;
  const padL = 12;
  const padR = 68;
  const padT = 16;
  const padB = 28;
  let min = Math.min(...points.map((point) => point.value), 0);
  let max = Math.max(...points.map((point) => point.value), 0);
  if (min === max) {
    min -= 1;
    max += 1;
  }
  const span = max - min;
  const x = (index: number) => padL + (index / (points.length - 1)) * (width - padL - padR);
  const y = (value: number) => padT + ((max - value) / span) * (height - padT - padB);
  const line = points.map((point, index) => `${index === 0 ? "M" : "L"}${x(index).toFixed(1)},${y(point.value).toFixed(1)}`).join(" ");
  const area = `${line} L${x(points.length - 1).toFixed(1)},${y(min).toFixed(1)} L${x(0).toFixed(1)},${y(min).toFixed(1)} Z`;
  return (
    <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Profit chart">
      <defs>
        <linearGradient id="pnlFill" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#FCD535" stopOpacity="0.35" />
          <stop offset="100%" stopColor="#FCD535" stopOpacity="0" />
        </linearGradient>
      </defs>
      <line x1={padL} x2={width - padR} y1={y(0)} y2={y(0)} className="grid-line" />
      <path d={area} fill="url(#pnlFill)" />
      <path d={line} fill="none" stroke="#FCD535" strokeWidth="2" />
      <text x={width - padR + 8} y={y(max) + 4} className="axis-text">
        {formatPrice(max)}
      </text>
      <text x={width - padR + 8} y={y(min) + 4} className="axis-text">
        {formatPrice(min)}
      </text>
      <text x={padL} y={height - 8} className="axis-text">
        {points[0].date}
      </text>
      <text x={width - padR} y={height - 8} className="axis-text" textAnchor="end">
        {points[points.length - 1].date}
      </text>
    </svg>
  );
}
