import { useOutletContext } from "react-router-dom";

import { useBot } from "../bot";
import { Empty } from "../components";
import { formatNumber, formatPrice, formatSignedPct, pnlClass } from "../format";
import type { PageControls } from "../shell";

export function Positions() {
  const { snapshot, busy } = useBot();
  const { askExit } = useOutletContext<PageControls>();
  const rows = snapshot?.positions ?? [];
  const stake = snapshot?.balance?.stake || snapshot?.config?.stake_currency || "USDT";
  return (
    <div className="page">
      <h1 className="page-title">Positions</h1>
      <section className="card">
        {rows.length === 0 ? (
          <Empty
            title="No open positions"
            body="In paper mode the book stays empty until a setup passes the Risk Engine."
          />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Pair</th>
                <th className="num-right">Stake</th>
                <th className="num-right">Entry</th>
                <th className="num-right">Mark</th>
                <th className="num-right">PnL</th>
                <th className="num-right">Stop</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((trade) => (
                <tr key={trade.trade_id}>
                  <td>{trade.pair}</td>
                  <td className="num-right">
                    {formatNumber(trade.stake_amount ?? 0, 2)} {stake}
                  </td>
                  <td className="num-right">{formatPrice(trade.open_rate)}</td>
                  <td className="num-right">{formatPrice(trade.current_rate)}</td>
                  <td className={`num-right ${pnlClass(trade.profit_abs)}`}>
                    {formatNumber(trade.profit_abs ?? 0, 2)} ({formatSignedPct((trade.profit_pct ?? 0) / 100)})
                  </td>
                  <td className="num-right">{formatPrice(trade.stop_loss_abs)}</td>
                  <td className="num-right">
                    <button type="button" className="btn-line" disabled={busy} onClick={() => askExit(trade)}>
                      Exit
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
