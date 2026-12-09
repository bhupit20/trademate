import { useBot } from "../bot";
import { Empty } from "../components";
import { formatAmount, formatPrice } from "../format";
import { useMarket } from "../market";
import type { Order } from "../types";

function openOrders(positions: { pair: string; orders?: Order[] }[]): Order[] {
  const rows: Order[] = [];
  for (const trade of positions) {
    for (const order of trade.orders ?? []) {
      const status = (order.status || "").toLowerCase();
      if (order.is_open || status === "open" || status === "open_order") {
        rows.push({ ...order, pair: order.pair || trade.pair });
      }
    }
  }
  return rows;
}

export function Orders() {
  const { snapshot } = useBot();
  const { market } = useMarket();
  const stake = snapshot?.balance?.stake || snapshot?.config?.stake_currency;
  const rows = snapshot?.orders ?? openOrders(snapshot?.positions ?? []);
  return (
    <div className="page">
      <h1 className="page-title">Open orders</h1>
      <section className="card">
        {rows.length === 0 ? (
          <Empty
            title="No open orders"
            body={
              market === "stocks"
                ? "Working MIS and CNC orders show up here. Filled orders move to positions."
                : "Entry, exit, and stop orders show up here while they are working."
            }
          />
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Time</th>
                <th>Pair</th>
                <th>Side</th>
                <th>Type</th>
                <th className="num-right">Price</th>
                <th className="num-right">Amount</th>
                <th className="num-right">Filled</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((order) => (
                <tr key={order.order_id || `${order.pair}-${order.order_date}`}>
                  <td>{order.order_date || "—"}</td>
                  <td>{order.pair}</td>
                  <td className={order.ft_is_entry ? "up" : "down"}>{order.ft_order_side || "—"}</td>
                  <td>{order.order_type || "—"}</td>
                  <td className="num-right">{formatPrice(order.safe_price ?? order.price, stake)}</td>
                  <td className="num-right">{formatAmount(order.amount, stake)}</td>
                  <td className="num-right">{formatAmount(order.filled, stake)}</td>
                  <td>{order.status || "open"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
