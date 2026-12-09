import { createContext, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { ApiClient } from "./api";
import { baseStorageKey, defaultApiBase, storagePrefix, useMarket, userStorageKey } from "./market";
import type { MarketId } from "./market";

interface AuthValue {
  ready: boolean;
  username: string;
  apiBase: string;
  sessionKey: number;
  client: ApiClient;
  login: (username: string, password: string, apiBase: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthValue | null>(null);

function resolveBase(market: MarketId, entered: string): string {
  const trimmed = entered.trim().replace(/\/$/, "");
  if (market === "stocks") return trimmed || "/stocks-api";
  return trimmed;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const { market } = useMarket();
  const [apiBase, setApiBase] = useState(() => defaultApiBase(market));
  const [username, setUsername] = useState(() => sessionStorage.getItem(userStorageKey(market)) ?? "");
  const [ready, setReady] = useState(false);
  const [sessionKey, setSessionKey] = useState(0);
  const [trackedMarket, setTrackedMarket] = useState(market);
  const [client] = useState(() => new ApiClient(defaultApiBase(market), storagePrefix(market)));

  if (trackedMarket !== market) {
    client.rebind(defaultApiBase(market), storagePrefix(market));
    setTrackedMarket(market);
    setApiBase(defaultApiBase(market));
    setUsername(sessionStorage.getItem(userStorageKey(market)) ?? "");
    setSessionKey((value) => value + 1);
    setReady(false);
  }

  useEffect(() => {
    const storedUser = sessionStorage.getItem(userStorageKey(market)) ?? "";
    if (!client.access || !storedUser) {
      setReady(true);
      return;
    }
    let cancel = false;
    client
      .get("/api/v1/show_config")
      .then(() => {
        if (!cancel) setReady(true);
      })
      .catch(() => {
        if (cancel) return;
        client.clear();
        sessionStorage.removeItem(userStorageKey(market));
        setUsername("");
        setReady(true);
      });
    return () => {
      cancel = true;
    };
  }, [client, market, sessionKey]);

  const value = useMemo<AuthValue>(
    () => ({
      ready,
      username,
      apiBase,
      sessionKey,
      client,
      async login(nextUser, password, nextBase) {
        const resolved = resolveBase(market, nextBase);
        client.rebind(resolved, storagePrefix(market));
        await client.login(nextUser, password);
        sessionStorage.setItem(baseStorageKey(market), client.base);
        sessionStorage.setItem(userStorageKey(market), nextUser);
        setApiBase(client.base);
        setUsername(nextUser);
        setSessionKey((value) => value + 1);
      },
      logout() {
        client.clear();
        sessionStorage.removeItem(userStorageKey(market));
        setUsername("");
      },
    }),
    [ready, username, apiBase, sessionKey, client, market],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("AuthProvider is missing");
  return value;
}
