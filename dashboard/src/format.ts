import type { Candle, Daily, ShowConfig } from "./types";

export function formatNumber(value: number, digits = 2, currency?: string): string {
  return new Intl.NumberFormat(currency === "INR" ? "en-IN" : "en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

export function formatPrice(value: number | null | undefined, currency?: string): string {
  if (value == null || !Number.isFinite(value)) return "—";
  if (currency === "INR") return formatNumber(value, 2, "INR");
  const abs = Math.abs(value);
  const digits = abs >= 1000 ? 2 : abs >= 1 ? 4 : abs >= 0.01 ? 4 : 6;
  return formatNumber(value, digits);
}

export function formatAmount(value: number | null | undefined, currency?: string): string {
  if (value == null || !Number.isFinite(value)) return "—";
  if (currency === "INR") return formatNumber(value, Number.isInteger(value) ? 0 : 2, "INR");
  const abs = Math.abs(value);
  const digits = abs >= 1000 ? 2 : abs >= 1 ? 4 : 6;
  return formatNumber(value, digits);
}

export function formatSignedPct(ratio: number | null | undefined, digits = 2): string {
  if (ratio == null || !Number.isFinite(ratio)) return "—";
  const pct = ratio * 100;
  const sign = pct > 0 ? "+" : "";
  return `${sign}${pct.toFixed(digits)}%`;
}

export function formatSignedMoney(value: number, currency: string, digits = 2): string {
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${formatNumber(Math.abs(value), digits, currency)} ${currency}`;
}

export function pnlClass(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value) || value === 0) return "flat";
  return value > 0 ? "up" : "down";
}

export function titleCase(value?: string | null): string {
  if (!value) return "—";
  if (value.toLowerCase() === "binanceus") return "Binance US";
  return value.charAt(0).toUpperCase() + value.slice(1);
}

export function botName(config: ShowConfig | null): string {
  const name = config?.bot_name?.trim();
  if (!name || name.toLowerCase() === "freqtrade") return "TradeMate";
  return name;
}

export function normalizeState(raw?: string | null): "running" | "paused" | "stopped" | "unknown" {
  const value = (raw || "").toLowerCase();
  if (value.includes("paused")) return "paused";
  if (value.includes("running")) return "running";
  if (value.includes("stopped")) return "stopped";
  return "unknown";
}

export function isLive(dryRun: boolean | undefined, riskDryRun: boolean | undefined): boolean {
  if (typeof dryRun === "boolean") return dryRun === false;
  if (typeof riskDryRun === "boolean") return riskDryRun === false;
  return false;
}

export function todayPnl(daily: Daily | null): { abs: number; rel: number } {
  if (!daily?.data?.length) return { abs: 0, rel: 0 };
  const today = new Date().toISOString().slice(0, 10);
  const row = daily.data.find((item) => String(item.date).slice(0, 10) === today);
  return { abs: row?.abs_profit ?? 0, rel: row?.rel_profit ?? 0 };
}

export function cumulativePnl(daily: Daily | null): { date: string; value: number }[] {
  const rows = [...(daily?.data ?? [])].reverse();
  let sum = 0;
  return rows.map((row) => {
    sum += row.abs_profit || 0;
    return { date: String(row.date).slice(0, 10), value: sum };
  });
}

export function hasClosedPnl(daily: Daily | null): boolean {
  return (daily?.data ?? []).some((row) => (row.trade_count || 0) > 0 || Math.abs(row.abs_profit || 0) > 1e-9);
}

function asMs(value: number): number {
  if (!Number.isFinite(value)) return Number.NaN;
  return value < 1e12 ? value * 1000 : value;
}

export function parseCandles(payload: { columns?: string[]; data?: unknown[][] } | null): Candle[] {
  if (!payload?.columns || !payload.data) return [];
  const columns = payload.columns;
  const at = (name: string) => columns.indexOf(name);
  const openI = at("open");
  const highI = at("high");
  const lowI = at("low");
  const closeI = at("close");
  const volI = at("volume");
  const tsI = at("__date_ts");
  const dateI = at("date");
  if (openI < 0 || highI < 0 || lowI < 0 || closeI < 0) return [];
  const candles: Candle[] = [];
  for (const row of payload.data) {
    if (!Array.isArray(row)) continue;
    const rawTime = tsI >= 0 ? Number(row[tsI]) : Date.parse(String(row[dateI]));
    const time = asMs(rawTime);
    const open = Number(row[openI]);
    const high = Number(row[highI]);
    const low = Number(row[lowI]);
    const close = Number(row[closeI]);
    const volume = volI >= 0 ? Number(row[volI]) : 0;
    if (!Number.isFinite(time) || !Number.isFinite(close)) continue;
    candles.push({
      time,
      open,
      high,
      low,
      close,
      volume: Number.isFinite(volume) ? volume : 0,
    });
  }
  return candles;
}

export function changeOver(candles: Candle[], hours: number): number | null {
  if (candles.length < 2) return null;
  const last = candles[candles.length - 1];
  const target = last.time - hours * 60 * 60 * 1000;
  if (candles[0].time > target + 60 * 60 * 1000) return null;
  let ref = candles[0];
  for (const candle of candles) {
    if (candle.time <= target) ref = candle;
    else break;
  }
  if (ref.close === 0 || ref.time >= last.time) return null;
  return (last.close - ref.close) / ref.close;
}

export function splitPair(pair: string): { base: string; quote: string } {
  const [base, quote] = pair.split("/");
  return { base: base || pair, quote: quote || "" };
}

export function coinColor(symbol: string): string {
  const known: Record<string, string> = {
    BTC: "#F7931A",
    ETH: "#8A92B2",
    SOL: "#9945FF",
    USDT: "#26A17B",
    BNB: "#F0B90B",
  };
  if (known[symbol]) return known[symbol];
  let hash = 0;
  for (const char of symbol) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  const hue = hash % 360;
  return `hsl(${hue} 42% 48%)`;
}
