import { useBot } from "../bot";
import { Empty } from "../components";
import { coinColor, formatAmount, formatNumber } from "../format";
import { useMarket } from "../market";

export function Assets() {
  const { snapshot } = useBot();
  const { market } = useMarket();
  const rows = snapshot?.balance?.currencies ?? [];
  const stake = snapshot?.balance?.stake || snapshot?.config?.stake_currency || "USDT";
  return (
    <div className="page">
      <h1 className="page-title">Assets</h1>
      <section className="card">
        {rows.length === 0 ? (
          <Empty
            title="No balances reported yet"
            body={
              market === "stocks"
                ? "INR from the paper ledger shows up here once the stock engine is running."
                : "The stake balance shows up here once the bot has loaded the wallet."
            }
          />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>{stake === "INR" ? "Asset" : "Coin"}</th>
                <th className="num-right">Total</th>
                <th className="num-right">Available</th>
                <th className="num-right">In orders</th>
                <th className="num-right">Est. value</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.currency}>
                  <td>
                    <div className="coin">
                      <span className="coin-badge" style={{ background: coinColor(row.currency) }}>
                        {row.currency.slice(0, 1)}
                      </span>
                      <span>
                        <strong>{row.currency}</strong>
                        <small>{row.currency === stake ? "Stake" : stake}</small>
                      </span>
                    </div>
                  </td>
                  <td className="num-right">{formatAmount(row.balance, stake)}</td>
                  <td className="num-right">{formatAmount(row.free, stake)}</td>
                  <td className="num-right">{formatAmount(row.used, stake)}</td>
                  <td className="num-right">
                    {formatNumber(row.est_stake ?? 0, 2, stake)} {stake}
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
