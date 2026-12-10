import { useMemo, useState } from "react";
import { useOutletContext } from "react-router-dom";

import { useBot } from "../bot";
import { Empty, Mark, ModeBadge } from "../components";
import { botName, coinColor, formatNumber, formatPrice, formatSignedMoney, formatSignedPct, isLive, pnlClass, splitPair, titleCase, todayPnl } from "../format";
import { useMarket } from "../market";
import type { PageControls } from "../shell";
import type { Quote } from "../types";

type Tab = "holding" | "whitelist" | "gainers" | "movers";

function PnlLines({ stake }: { stake: string }) {
  const { snapshot } = useBot();
  const report = snapshot?.pnl;
  if (!report) return null;
  const currency = report.currency || stake;
  return (
    <div className="pnl-block">
      <div className="pnl-lines">
        <div>
          <div className="stat-label">Gross</div>
          <div className={pnlClass(report.gross)}>{formatSignedMoney(report.gross, currency)}</div>
        </div>
        <div>
          <div className="stat-label">{report.fees_label || "Fees"}</div>
          <div>{formatSignedMoney(-Math.abs(report.fees), currency)}</div>
        </div>
        {report.slippage ? (
          <div>
            <div className="stat-label">Slippage</div>
            <div>{formatSignedMoney(-Math.abs(report.slippage), currency)}</div>
          </div>
        ) : null}
        <div>
          <div className="stat-label">Net</div>
          <div className={pnlClass(report.net)}>{formatSignedMoney(report.net, currency)}</div>
        </div>
      </div>
      <p className="tax-note">
        Tax estimate {formatSignedMoney(-Math.abs(report.tax_estimate), currency)}
        {report.tds_estimate ? ` · TDS estimate ${formatSignedMoney(-Math.abs(report.tds_estimate), currency)} (withholding)` : ""}
        . {report.disclaimer || "Estimate, not tax advice."}
      </p>
    </div>
  );
}

function held(pair: string, quotesReady: boolean, positions: { pair: string }[], balances: { currency: string; balance: number }[]): boolean {
  const base = splitPair(pair).base;
  if (positions.some((position) => position.pair === pair)) return true;
  const row = balances.find((item) => item.currency === base);
  return !!row && row.balance > 0 && quotesReady;
}

export function Overview() {
  const { snapshot, quotes, busy, pause } = useBot();
  const { market } = useMarket();
  const { askStop, askKill } = useOutletContext<PageControls>();
  const [tab, setTab] = useState<Tab>("whitelist");
  const config = snapshot?.config ?? null;
  const balance = snapshot?.balance ?? null;
  const stake = balance?.stake || config?.stake_currency || "USDT";
  const total = balance?.total;
  const fiat = balance?.value;
  const showFiat = fiat != null && Number.isFinite(fiat) && fiat > 0 && (total == null || Math.abs(fiat - total) > 0.01 || balance?.symbol);
  const pnl = todayPnl(snapshot?.daily ?? null);
  const live = isLive(config?.dry_run, snapshot?.risk?.dry_run);
  const positions = snapshot?.positions ?? [];
  const balances = balance?.currencies ?? [];

  const rows = useMemo(() => {
    const fallbackPairs =
      market === "stocks" ? (snapshot?.whitelist ?? []) : (snapshot?.whitelist ?? ["BTC/USDT", "ETH/USDT", "SOL/USDT"]);
    const source = quotes.length
      ? quotes
      : fallbackPairs.map((pair) => {
          const parts = splitPair(pair);
          return { pair, base: parts.base, quote: parts.quote, price: null, change: null } satisfies Quote;
        });
    if (tab === "holding") return source.filter((row) => held(row.pair, true, positions, balances));
    if (tab === "gainers") {
      return [...source].sort((a, b) => (b.change ?? -Infinity) - (a.change ?? -Infinity));
    }
    if (tab === "movers") {
      return [...source].sort((a, b) => Math.abs(b.change ?? -1) - Math.abs(a.change ?? -1));
    }
    return source;
  }, [quotes, snapshot?.whitelist, tab, positions, balances, market]);

  return (
    <div className="page">
      <section className="identity">
        <Mark size={64} />
        <div className="identity-name">
          <h1>
            {botName(config)} <ModeBadge live={live} />
          </h1>
          <span className="chip">{market === "stocks" ? "NSE cash · long only" : "Spot · long only"}</span>
          {config?.placeholder_strategy ? <span className="chip">Placeholder strategy</span> : null}
        </div>
        <div className="identity-stats">
          <div className="stat">
            <div className="stat-label">Strategy</div>
            <div className="stat-value">{config?.strategy || "—"}</div>
          </div>
          <div className="stat">
            <div className="stat-label">Exchange</div>
            <div className="stat-value">{titleCase(config?.exchange)}</div>
          </div>
          <div className="stat">
            <div className="stat-label">Stake</div>
            <div className="stat-value">{stake}</div>
          </div>
          <div className="stat">
            <div className="stat-label">Timeframe</div>
            <div className="stat-value">{config?.timeframe || "—"}</div>
          </div>
        </div>
      </section>

      <section className="card value-card">
        <div>
          <div className="value-label">Est. Total Value</div>
          <div className="value-amount">
            {total == null ? "—" : formatNumber(total, 2, stake)}
            <span className="value-ccy">{stake}</span>
          </div>
          {showFiat ? (
            <div className="value-approx">
              ≈ {formatNumber(fiat ?? 0, 2)} {balance?.symbol || "USD"}
            </div>
          ) : (
            <div className="value-approx">{live ? "Live wallet" : "Paper balance"}</div>
          )}
          <div className="value-today">
            Today&apos;s PnL{" "}
            <span className={pnlClass(pnl.abs)}>
              {formatSignedMoney(pnl.abs, stake)} ({formatSignedPct(pnl.rel)})
            </span>
          </div>
          <PnlLines stake={stake} />
        </div>
        <div className="value-actions">
          <button type="button" className="btn-line" disabled={busy} onClick={() => void pause()}>
            Pause entries
          </button>
          <button type="button" className="btn-line" disabled={busy} onClick={askStop}>
            Stop
          </button>
          <button type="button" className="btn-stopall" disabled={busy} onClick={askKill}>
            Stop all
          </button>
        </div>
      </section>

      <section className="card markets-card">
        <h2>Markets</h2>
        <div className="tabs" role="tablist">
          {(
            [
              ["holding", "Holding"],
              ["whitelist", "Whitelist"],
              ["gainers", "Top gainers"],
              ["movers", "24h change"],
            ] as const
          ).map(([id, label]) => (
            <button key={id} type="button" role="tab" className={tab === id ? "tab active" : "tab"} onClick={() => setTab(id)}>
              {label}
            </button>
          ))}
        </div>
        {config?.market_data === "offline" && market === "stocks" ? (
          <p className="hint">
            {config.account_message ||
              "No Upstox prices yet. Paper mode still runs. Add a token with trademate-cli stocks login, UPSTOX_ACCESS_TOKEN, or ~/.trademate/upstox_access_token."}
          </p>
        ) : null}
        {rows.length === 0 ? (
          <Empty
            title={tab === "holding" ? "No holdings yet" : market === "stocks" ? "Stock engine is not running" : "No pairs in the whitelist"}
            body={
              tab === "holding"
                ? market === "stocks"
                  ? "The paper ledger stays in INR until a setup passes the Risk Engine during NSE hours."
                  : "The paper wallet stays in the stake currency until a trade opens."
                : market === "stocks"
                  ? "Start it with trademate-cli stocks paper. The watchlist appears here once the engine is up."
                  : "The bot has not published a whitelist."
            }
          />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Coin</th>
                <th className="num-right">Price</th>
                <th className="num-right">24h change</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.pair}>
                  <td>
                    <div className="coin">
                      <span className="coin-badge" style={{ background: coinColor(row.base) }}>
                        {row.base.slice(0, 1)}
                      </span>
                      <span>
                        <strong>{row.base}</strong>
                        <small>{row.quote || stake}</small>
                      </span>
                    </div>
                  </td>
                  <td className="num-right">{formatPrice(row.price, stake)}</td>
                  <td className={`num-right ${pnlClass(row.change)}`}>{formatSignedPct(row.change)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
