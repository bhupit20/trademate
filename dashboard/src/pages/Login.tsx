import { useState } from "react";
import type { FormEvent } from "react";
import { Navigate } from "react-router-dom";

import { useAuth } from "../auth";
import { Mark } from "../components";

export function Login() {
  const auth = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [apiBase, setApiBase] = useState(auth.apiBase);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  if (!auth.ready) return <div className="boot" />;
  if (auth.username) return <Navigate to="/" replace />;

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await auth.login(username.trim(), password, apiBase);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login-screen">
      <form className="login-card" onSubmit={onSubmit}>
        <div className="login-brand">
          <Mark size={40} />
          <div>
            <strong>TradeMate</strong>
            <span>Account dashboard</span>
          </div>
        </div>
        <h1>Sign in</h1>
        <p className="login-lead">Connect to the bot running on this machine.</p>
        <label className="field">
          <span>Username</span>
          <input
            autoComplete="username"
            value={username}
            onChange={(event) => setUsername(event.target.value)}
            required
          />
        </label>
        <label className="field">
          <span>Password</span>
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            required
          />
        </label>
        {error ? <p className="form-error">{error}</p> : null}
        <button className="btn-yellow login-submit" type="submit" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
        <details className="advanced">
          <summary>Bot address</summary>
          <label className="field">
            <span>API base URL</span>
            <input
              placeholder="Leave blank to use this page"
              value={apiBase}
              onChange={(event) => setApiBase(event.target.value)}
            />
          </label>
          <p>
            Leave this blank when you start the dashboard with <code>./scripts/run-dashboard.sh</code>. Set{" "}
            <code>http://127.0.0.1:8080</code> only if <code>api_server.CORS_origins</code> includes this page.
          </p>
        </details>
        <p className="login-foot">
          The next screen shows PAPER or LIVE. This login is the local bot, not an exchange account.
        </p>
      </form>
    </div>
  );
}
