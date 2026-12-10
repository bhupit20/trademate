import { useEffect, useState } from "react";

import { Empty } from "../components";

interface SignalRow {
  id?: string;
  time?: string;
  engine?: string;
  symbol?: string;
  side?: string;
  status?: string;
  reason?: string;
  dry_run?: boolean;
}

export function Signals() {
  const [rows, setRows] = useState<SignalRow[]>([]);
  const [offline, setOffline] = useState(false);

  useEffect(() => {
    let stop = false;
    const tick = async () => {
      try {
        const response = await fetch("/signals-api/api/v1/trademate/signals");
        if (!response.ok) throw new Error("offline");
        const body = (await response.json()) as { signals?: SignalRow[] };
        if (!stop) {
          setRows(body.signals ?? []);
          setOffline(false);
        }
      } catch {
        if (!stop) setOffline(true);
      }
    };
    void tick();
    const timer = window.setInterval(() => void tick(), 5000);
    return () => {
      stop = true;
      window.clearInterval(timer);
    };
  }, []);

  return (
    <div className="page">
      <h1 className="page-title">Signals</h1>
      <p className="hint">
        Webhook buys are accepted only after the Risk Engine sizes them. Rejected signals stay in this list with the reason.
        Paper is the default.
      </p>
      {offline ? (
        <div className="banner warn" role="status">
          The signal service is not running. Start it with trademate-cli alerts.
        </div>
      ) : null}
      <section className="card">
        {rows.length === 0 ? (
          <Empty
            title="No signals yet"
            body="TradingView and Chartink post to the webhook. Accepted, rejected, and pending signals show up here."
          />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Time</th>
                <th>Engine</th>
                <th>Symbol</th>
                <th>Side</th>
                <th>Status</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.id || `${row.time}-${row.symbol}`}>
                  <td>{row.time ? row.time.replace("T", " ").slice(0, 16) : "—"}</td>
                  <td>{row.engine || "—"}</td>
                  <td>{row.symbol || "—"}</td>
                  <td>{row.side || "—"}</td>
                  <td>
                    <span className={`tag tag-${row.status || "rejected"}`}>{row.status || "—"}</span>
                  </td>
                  <td>{row.reason || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
