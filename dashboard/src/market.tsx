import { createContext, useContext, useMemo, useState } from "react";
import type { ReactNode } from "react";

export type MarketId = "crypto" | "stocks";

const KEY = "trademate.market";

interface MarketValue {
  market: MarketId;
  setMarket: (market: MarketId) => void;
}

const MarketContext = createContext<MarketValue | null>(null);

export function MarketProvider({ children }: { children: ReactNode }) {
  const [market, setMarketState] = useState<MarketId>(() => (localStorage.getItem(KEY) === "stocks" ? "stocks" : "crypto"));
  const value = useMemo<MarketValue>(
    () => ({
      market,
      setMarket(next) {
        localStorage.setItem(KEY, next);
        setMarketState(next);
      },
    }),
    [market],
  );
  return <MarketContext.Provider value={value}>{children}</MarketContext.Provider>;
}

export function useMarket(): MarketValue {
  const value = useContext(MarketContext);
  if (!value) throw new Error("MarketProvider is missing");
  return value;
}

export function storagePrefix(market: MarketId): string {
  return market === "stocks" ? "trademate.stocks" : "trademate";
}

export function userStorageKey(market: MarketId): string {
  return market === "stocks" ? "trademate.stocks.user" : "trademate.user";
}

export function baseStorageKey(market: MarketId): string {
  return market === "stocks" ? "trademate.stocks.apiBase" : "trademate.apiBase";
}

export function defaultApiBase(market: MarketId): string {
  const saved = sessionStorage.getItem(baseStorageKey(market));
  if (saved) return saved;
  return market === "stocks" ? "/stocks-api" : "";
}

export function MarketSwitch() {
  const { market, setMarket } = useMarket();
  return (
    <div className="market-switch" role="group" aria-label="Market">
      <button type="button" className={market === "crypto" ? "on" : ""} aria-pressed={market === "crypto"} onClick={() => setMarket("crypto")}>
        Crypto
      </button>
      <button type="button" className={market === "stocks" ? "on" : ""} aria-pressed={market === "stocks"} onClick={() => setMarket("stocks")}>
        Stocks
      </button>
    </div>
  );
}
