const ACCESS = "trademate.access";
const REFRESH = "trademate.refresh";

export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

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
  access: string | null;
  refreshToken: string | null;

  constructor(base: string) {
    this.base = base.replace(/\/$/, "");
    this.access = sessionStorage.getItem(ACCESS);
    this.refreshToken = sessionStorage.getItem(REFRESH);
  }

  url(path: string): string {
    return `${this.base}${path}`;
  }

  clear(): void {
    this.access = null;
    this.refreshToken = null;
    sessionStorage.removeItem(ACCESS);
    sessionStorage.removeItem(REFRESH);
  }

  store(access: string, refresh?: string): void {
    this.access = access;
    sessionStorage.setItem(ACCESS, access);
    if (refresh) {
      this.refreshToken = refresh;
      sessionStorage.setItem(REFRESH, refresh);
    }
  }

  async login(username: string, password: string): Promise<void> {
    let response: Response;
    try {
      response = await fetch(this.url("/api/v1/token/login"), {
        method: "POST",
        headers: { Authorization: `Basic ${basic(username, password)}` },
      });
    } catch {
      throw new ApiError(
        0,
        "Cannot reach the bot. Start it on this machine, or set the bot address. If this page and the bot are on different ports, proxy /api or add this origin to api_server.CORS_origins.",
      );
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
        headers: { Authorization: `Bearer ${this.refreshToken}` },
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
    if (this.access) headers.set("Authorization", `Bearer ${this.access}`);
    if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    let response: Response;
    try {
      response = await fetch(this.url(path), { ...init, headers });
    } catch {
      throw new ApiError(0, "Cannot reach the bot. Start it on this machine and refresh.");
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
