import { useBot } from "../bot";
import { Empty, PnlChart } from "../components";
import { cumulativePnl, formatNumber, formatPrice, formatSignedPct, hasClosedPnl, pnlClass } from "../format";

export function History() {
  const { snapshot } = useBot();
  const stake = snapshot?.balance?.stake || snapshot?.config?.stake_currency || "USDT";
  const trades = (snapshot?.trades ?? []).filter((trade) => trade.is_open !== true);
  const points = cumulativePnl(snapshot?.daily ?? null);
  const showChart = hasClosedPnl(snapshot?.daily ?? null);
  return (
    <div className="page">
      <h1 className="page-title">Trade history</h1>
      <section className="card">
        <h2>Closed-trade PnL</h2>
        {showChart ? <PnlChart points={points} /> : <Empty title="No closed trades to chart" body="The line stays empty until a paper trade closes." />}
      </section>
      <section className="card">
        {trades.length === 0 ? (
          <Empty title="No closed trades yet" body="Completed trades show up here with their result." />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Closed</th>
                <th>Pair</th>
                <th className="num-right">Entry</th>
                <th className="num-right">Exit</th>
                <th className="num-right">Stake</th>
                <th className="num-right">PnL</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {trades.map((trade) => (
                <tr key={trade.trade_id}>
                  <td>{trade.close_date || trade.open_date || "—"}</td>
                  <td>{trade.pair}</td>
                  <td className="num-right">{formatPrice(trade.open_rate)}</td>
                  <td className="num-right">{formatPrice(trade.close_rate)}</td>
                  <td className="num-right">
                    {formatNumber(trade.stake_amount ?? 0, 2)} {stake}
                  </td>
                  <td className={`num-right ${pnlClass(trade.profit_abs)}`}>
                    {formatNumber(trade.profit_abs ?? 0, 2)} ({formatSignedPct((trade.profit_pct ?? 0) / 100)})
                  </td>
                  <td>{trade.exit_reason || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
