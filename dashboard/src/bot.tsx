import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { ApiError } from "./api";
import { useAuth } from "./auth";
import { changeOver, parseCandles, splitPair } from "./format";
import { useMarket } from "./market";
import type { Balance, BotSnapshot, Daily, Order, PnlReport, Quote, RiskSnapshot, ShowConfig, Trade, Whitelist } from "./types";

interface BotValue {
  snapshot: BotSnapshot | null;
  quotes: Quote[];
  loading: boolean;
  busy: boolean;
  actionError: string | null;
  refresh: () => Promise<void>;
  start: () => Promise<void>;
  pause: () => Promise<void>;
  resume: () => Promise<void>;
  stop: () => Promise<void>;
  kill: (exitAll: boolean) => Promise<void>;
  forceExit: (tradeId: number) => Promise<void>;
  clearActionError: () => void;
}

const BotContext = createContext<BotValue | null>(null);

const EMPTY: BotSnapshot = {
  config: null,
  balance: null,
  positions: [],
  trades: [],
  daily: null,
  whitelist: null,
  risk: null,
  riskMissing: false,
  errors: [],
  pnl: null,
};

function asTrades(value: unknown): Trade[] {
  if (Array.isArray(value)) return value as Trade[];
  if (value && typeof value === "object" && Array.isArray((value as { trades?: unknown }).trades)) {
    return (value as { trades: Trade[] }).trades;
  }
  return [];
}

async function settle<T>(promise: Promise<T>): Promise<{ ok: true; value: T } | { ok: false; error: ApiError }> {
  try {
    return { ok: true, value: await promise };
  } catch (error) {
    return { ok: false, error: error instanceof ApiError ? error : new ApiError(0, "Request failed") };
  }
}

export function BotProvider({ children }: { children: ReactNode }) {
  const { client } = useAuth();
  const { market } = useMarket();
  const [snapshot, setSnapshot] = useState<BotSnapshot | null>(null);
  const [quotes, setQuotes] = useState<Quote[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const ordersCall =
      market === "stocks"
        ? settle(client.get<{ orders?: Order[] }>("/api/v1/orders"))
        : Promise.resolve({ ok: false as const, error: new ApiError(0, "") });
    const [config, balance, status, trades, daily, whitelist, risk, orders, pnl] = await Promise.all([
      settle(client.get<ShowConfig>("/api/v1/show_config")),
      settle(client.get<Balance>("/api/v1/balance")),
      settle(client.get<unknown>("/api/v1/status")),
      settle(client.get<unknown>("/api/v1/trades?limit=100")),
      settle(client.get<Daily>("/api/v1/daily?timescale=30")),
      settle(client.get<Whitelist>("/api/v1/whitelist")),
      settle(client.get<RiskSnapshot>("/api/v1/trademate/risk")),
      ordersCall,
      settle(client.get<PnlReport>("/api/v1/trademate/pnl")),
    ]);
    const errors: string[] = [];
    if (!config.ok) errors.push(config.error.message);
    if (!balance.ok && balance.error.status !== 502) errors.push(balance.error.message);
    const riskMissing = !risk.ok && risk.error.status === 404;
    setSnapshot({
      config: config.ok ? config.value : null,
      balance: balance.ok ? balance.value : null,
      positions: status.ok ? asTrades(status.value) : [],
      trades: trades.ok ? asTrades(trades.value) : [],
      daily: daily.ok ? daily.value : null,
      whitelist: whitelist.ok ? whitelist.value.whitelist ?? [] : null,
      risk: risk.ok ? risk.value : null,
      riskMissing,
      errors,
      orders: orders.ok ? orders.value.orders ?? [] : undefined,
      pnl: pnl.ok ? pnl.value : null,
    });
  }, [client, market]);

  const loadQuotes = useCallback(
    async (pairs: string[], timeframe: string) => {
      const next: Quote[] = [];
      await Promise.all(
        pairs.map(async (pair) => {
          const parts = splitPair(pair);
          try {
            const payload = await client.get<{ columns?: string[]; data?: unknown[][] }>(
              `/api/v1/pair_candles?pair=${encodeURIComponent(pair)}&timeframe=${encodeURIComponent(timeframe)}&limit=40`,
            );
            const candles = parseCandles(payload);
            const last = candles[candles.length - 1];
            next.push({
              pair,
              base: parts.base,
              quote: parts.quote,
              price: last ? last.close : null,
              change: changeOver(candles, 24),
            });
          } catch {
            next.push({ pair, base: parts.base, quote: parts.quote, price: null, change: null });
          }
        }),
      );
      next.sort((a, b) => pairs.indexOf(a.pair) - pairs.indexOf(b.pair));
      setQuotes(next);
    },
    [client],
  );

  useEffect(() => {
    setQuotes([]);
  }, [market]);

  useEffect(() => {
    let stop = false;
    const tick = async () => {
      try {
        await refresh();
      } catch {
        if (!stop) {
          setSnapshot({
            ...EMPTY,
            errors: [
              market === "stocks"
                ? "Cannot reach the stock engine. Start it with trademate-cli stocks paper."
                : "Cannot reach the bot.",
            ],
          });
        }
      } finally {
        if (!stop) setLoading(false);
      }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), 5000);
    return () => {
      stop = true;
      window.clearInterval(timer);
    };
  }, [refresh, market]);

  useEffect(() => {
    const pairs = snapshot?.whitelist?.length
      ? snapshot.whitelist
      : snapshot?.whitelist === null
        ? market === "stocks"
          ? []
          : ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
        : [];
    if (!pairs.length) {
      setQuotes([]);
      return;
    }
    const timeframe = snapshot?.config?.timeframe || "4h";
    let stop = false;
    const tick = () => {
      if (!stop) void loadQuotes(pairs, timeframe);
    };
    tick();
    const timer = window.setInterval(tick, 15000);
    return () => {
      stop = true;
      window.clearInterval(timer);
    };
  }, [snapshot?.whitelist, snapshot?.config?.timeframe, loadQuotes, market]);

  const run = useCallback(
    async (action: () => Promise<void>) => {
      setBusy(true);
      setActionError(null);
      try {
        await action();
        await refresh();
      } catch (error) {
        setActionError(error instanceof Error ? error.message : "The bot refused that action.");
      } finally {
        setBusy(false);
      }
    },
    [refresh],
  );

  const value = useMemo<BotValue>(
    () => ({
      snapshot,
      quotes,
      loading,
      busy,
      actionError,
      refresh,
      start: () => run(() => client.post("/api/v1/start").then(() => undefined)),
      pause: () => run(() => client.post("/api/v1/stopbuy").then(() => undefined)),
      resume: () => run(() => client.post("/api/v1/start").then(() => undefined)),
      stop: () => run(() => client.post("/api/v1/stop").then(() => undefined)),
      kill: (exitAll) =>
        run(async () => {
          const state = (snapshot?.config?.state || "").toLowerCase();
          if (exitAll) {
            if (state.includes("stopped") || state === "") await client.post("/api/v1/start");
            await client.post("/api/v1/forceexit", { tradeid: "all", ordertype: "market" });
          }
          await client.post("/api/v1/stop");
        }),
      forceExit: (tradeId) =>
        run(() => client.post("/api/v1/forceexit", { tradeid: String(tradeId), ordertype: "market" }).then(() => undefined)),
      clearActionError: () => setActionError(null),
    }),
    [snapshot, quotes, loading, busy, actionError, refresh, run, client],
  );

  return <BotContext.Provider value={value}>{children}</BotContext.Provider>;
}

export function useBot(): BotValue {
  const value = useContext(BotContext);
  if (!value) throw new Error("BotProvider is missing");
  return value;
}
