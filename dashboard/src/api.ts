const ACCESS_SUFFIX = ".access";
const REFRESH_SUFFIX = ".refresh";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

// Caddy on the VPS uses Authorization for the browser password. Engine
// credentials use this header. The dashboard server copies it back to
// Authorization for the process on localhost.
const ENGINE_AUTH = "X-TradeMate-Authorization";

function basic(username: string, password: string): string {
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  let binary = "";
  bytes.forEach((byte) => {
    binary += String.fromCharCode(byte);
  });
  return btoa(binary);
}

async function readError(response: Response): Promise<string> {
  const text = await response.text();
  try {
    const body = JSON.parse(text) as { detail?: unknown; error?: unknown };
    if (typeof body.detail === "string") return body.detail;
    if (typeof body.error === "string") return body.error;
  } catch {
    /* plain text */
  }
  return text.slice(0, 240) || `Request failed (${response.status}).`;
}

export class ApiClient {
  base: string;
  storagePrefix: string;
  access: string | null;
  refreshToken: string | null;

  constructor(base: string, storagePrefix = "trademate") {
    this.base = base.replace(/\/$/, "");
    this.storagePrefix = storagePrefix;
    this.access = sessionStorage.getItem(this.accessKey);
    this.refreshToken = sessionStorage.getItem(this.refreshKey);
  }

  private get accessKey(): string {
    return `${this.storagePrefix}${ACCESS_SUFFIX}`;
  }

  private get refreshKey(): string {
    return `${this.storagePrefix}${REFRESH_SUFFIX}`;
  }

  rebind(base: string, storagePrefix: string): void {
    this.base = base.replace(/\/$/, "");
    this.storagePrefix = storagePrefix;
    this.access = sessionStorage.getItem(this.accessKey);
    this.refreshToken = sessionStorage.getItem(this.refreshKey);
  }

  url(path: string): string {
    return `${this.base}${path}`;
  }

  clear(): void {
    this.access = null;
    this.refreshToken = null;
    sessionStorage.removeItem(this.accessKey);
    sessionStorage.removeItem(this.refreshKey);
  }

  store(access: string, refresh?: string): void {
    this.access = access;
    sessionStorage.setItem(this.accessKey, access);
    if (refresh) {
      this.refreshToken = refresh;
      sessionStorage.setItem(this.refreshKey, refresh);
    }
  }

  async login(username: string, password: string): Promise<void> {
    let response: Response;
    try {
      response = await fetch(this.url("/api/v1/token/login"), {
        method: "POST",
        headers: { [ENGINE_AUTH]: `Basic ${basic(username, password)}` },
      });
    } catch {
      throw new ApiError(0, unreachable(this.base, true));
    }
    if (response.status === 401) throw new ApiError(401, "Incorrect username or password.");
    if (!response.ok) throw new ApiError(response.status, "The bot refused the sign-in.");
    const body = (await response.json()) as { access_token: string; refresh_token?: string };
    this.store(body.access_token, body.refresh_token);
  }

  private async refresh(): Promise<boolean> {
    if (!this.refreshToken) return false;
    try {
      const response = await fetch(this.url("/api/v1/token/refresh"), {
        method: "POST",
        headers: { [ENGINE_AUTH]: `Bearer ${this.refreshToken}` },
      });
      if (!response.ok) return false;
      const body = (await response.json()) as { access_token: string };
      this.store(body.access_token);
      return true;
    } catch {
      return false;
    }
  }

  private async authorized(path: string, init: RequestInit = {}, retry = true): Promise<Response> {
    const headers = new Headers(init.headers);
    if (this.access) headers.set(ENGINE_AUTH, `Bearer ${this.access}`);
    if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    let response: Response;
    try {
      response = await fetch(this.url(path), { ...init, headers });
    } catch {
      throw new ApiError(0, unreachable(this.base, false));
    }
    if (response.status === 401 && retry && this.refreshToken && !path.includes("/token/")) {
      const refreshed = await this.refresh();
      if (refreshed) return this.authorized(path, init, false);
      this.clear();
    }
    return response;
  }

  async get<T>(path: string): Promise<T> {
    const response = await this.authorized(path);
    if (!response.ok) throw new ApiError(response.status, await readError(response));
    return (await response.json()) as T;
  }

  async post<T>(path: string, body?: unknown): Promise<T> {
    const response = await this.authorized(path, {
      method: "POST",
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) throw new ApiError(response.status, await readError(response));
    const text = await response.text();
    return (text ? JSON.parse(text) : {}) as T;
  }
}

function unreachable(base: string, signingIn: boolean): string {
  if (base.includes("stocks-api") || base.includes(":8081")) {
    return "Cannot reach the stock engine. Start it with trademate-cli stocks paper. This page proxies /stocks-api to 127.0.0.1:8081.";
  }
  if (signingIn) {
    return "Cannot reach the bot. Start it on this machine, or set the bot address. If this page and the bot are on different ports, proxy /api or add this origin to api_server.CORS_origins.";
  }
  return "Cannot reach the bot. Start it on this machine and refresh.";
}
