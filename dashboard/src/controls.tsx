import { useCallback, useEffect, useState } from "react";

import { ApiClient } from "./api";
import { normalizeState } from "./format";
import { defaultApiBase, storagePrefix } from "./market";
import type { MarketId } from "./market";
import type { ShowConfig } from "./types";

export interface EngineView {
  state: string;
  signedIn: boolean;
}

function clientFor(market: MarketId): ApiClient {
  return new ApiClient(defaultApiBase(market), storagePrefix(market));
}

async function readEngine(market: MarketId): Promise<EngineView> {
  const client = clientFor(market);
  if (!client.access) return { state: "unknown", signedIn: false };
  try {
    const config = await client.get<ShowConfig>("/api/v1/show_config");
    return { state: normalizeState(config.state), signedIn: true };
  } catch {
    return { state: "unknown", signedIn: true };
  }
}

export async function pauseEngine(market: MarketId): Promise<void> {
  await clientFor(market).post("/api/v1/stopbuy");
}

export async function resumeEngine(market: MarketId): Promise<void> {
  await clientFor(market).post("/api/v1/start");
}

export async function stopAll(): Promise<string> {
  const notes: string[] = [];
  for (const market of ["crypto", "stocks"] as const) {
    const label = market === "crypto" ? "Crypto" : "Stocks";
    const client = clientFor(market);
    if (!client.access) {
      notes.push(`${label}: not signed in`);
      continue;
    }
    try {
      const config = await client.get<ShowConfig>("/api/v1/show_config");
      const state = (config.state || "").toLowerCase();
      if (state.includes("stopped") || state === "") {
        try {
          await client.post("/api/v1/start");
        } catch {
          /* flatten is still attempted */
        }
      }
      let flatten = "flattened";
      try {
        await client.post("/api/v1/forceexit", { tradeid: "all" });
      } catch (error) {
        const message = error instanceof Error ? error.message : "flatten failed";
        const lower = message.toLowerCase();
        flatten = lower.includes("not open") || lower.includes("no open") ? "no open position" : message;
      }
      await client.post("/api/v1/stop");
      notes.push(`${label}: stopped (${flatten})`);
    } catch (error) {
      notes.push(`${label}: ${error instanceof Error ? error.message : "refused"}`);
    }
  }
  return notes.join(" ");
}

export function useEnginePanel() {
  const [crypto, setCrypto] = useState<EngineView>({ state: "unknown", signedIn: false });
  const [stocks, setStocks] = useState<EngineView>({ state: "unknown", signedIn: false });
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const [nextCrypto, nextStocks] = await Promise.all([readEngine("crypto"), readEngine("stocks")]);
    setCrypto(nextCrypto);
    setStocks(nextStocks);
  }, []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  const run = useCallback(
    async (action: () => Promise<string | void>) => {
      setBusy(true);
      setNotice(null);
      try {
        const note = await action();
        if (note) setNotice(note);
        await refresh();
      } catch (error) {
        setNotice(error instanceof Error ? error.message : "The engine refused that.");
      } finally {
        setBusy(false);
      }
    },
    [refresh],
  );

  return { crypto, stocks, busy, notice, setNotice, run };
}
