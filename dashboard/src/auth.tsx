import { createContext, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";

import { ApiClient } from "./api";

const BASE_KEY = "trademate.apiBase";
const USER_KEY = "trademate.user";

interface AuthValue {
  ready: boolean;
  username: string;
  apiBase: string;
  client: ApiClient;
  login: (username: string, password: string, apiBase: string) => Promise<void>;
  logout: () => void;
}

const AuthContext = createContext<AuthValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [apiBase, setApiBase] = useState(() => sessionStorage.getItem(BASE_KEY) ?? "");
  const [username, setUsername] = useState(() => sessionStorage.getItem(USER_KEY) ?? "");
  const [ready, setReady] = useState(false);
  const [client] = useState(() => new ApiClient(sessionStorage.getItem(BASE_KEY) ?? ""));

  useEffect(() => {
    if (!client.access || !username) {
      setReady(true);
      return;
    }
    client
      .get("/api/v1/show_config")
      .then(() => setReady(true))
      .catch(() => {
        client.clear();
        sessionStorage.removeItem(USER_KEY);
        setUsername("");
        setReady(true);
      });
  }, [client, username]);

  const value = useMemo<AuthValue>(
    () => ({
      ready,
      username,
      apiBase,
      client,
      async login(nextUser, password, nextBase) {
        client.base = nextBase.trim().replace(/\/$/, "");
        await client.login(nextUser, password);
        sessionStorage.setItem(BASE_KEY, client.base);
        sessionStorage.setItem(USER_KEY, nextUser);
        setApiBase(client.base);
        setUsername(nextUser);
      },
      logout() {
        client.clear();
        sessionStorage.removeItem(USER_KEY);
        setUsername("");
      },
    }),
    [ready, username, apiBase, client],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("AuthProvider is missing");
  return value;
}
