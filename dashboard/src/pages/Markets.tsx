import { useEffect, useState } from "react";

import { useAuth } from "../auth";
import { useBot } from "../bot";
import { CandleChart, Empty } from "../components";
import { coinColor, formatPrice, formatSignedPct, parseCandles, pnlClass, splitPair } from "../format";
import { useMarket } from "../market";
import type { Candle } from "../types";

const FRAMES = ["15m", "1h", "4h", "1d"];

export function Markets() {
  const { client } = useAuth();
  const { market } = useMarket();
  const { snapshot, quotes } = useBot();
  const stake = snapshot?.balance?.stake || snapshot?.config?.stake_currency || (market === "stocks" ? "INR" : "USDT");
  const pairs = snapshot?.whitelist?.length ? snapshot.whitelist : quotes.map((quote) => quote.pair);
  const [pair, setPair] = useState(pairs[0] || "");
  const [timeframe, setTimeframe] = useState(snapshot?.config?.timeframe || "4h");
  const [candles, setCandles] = useState<Candle[]>([]);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (pairs.length && !pairs.includes(pair)) setPair(pairs[0]);
  }, [pairs, pair]);

  useEffect(() => {
    if (!pair || !pairs.length) return;
    let stop = false;
    const load = async () => {
      try {
        const payload = await client.get<{ columns?: string[]; data?: unknown[][] }>(
          `/api/v1/pair_candles?pair=${encodeURIComponent(pair)}&timeframe=${encodeURIComponent(timeframe)}&limit=200`,
        );
        if (!stop) {
          setCandles(parseCandles(payload));
          setFailed(false);
        }
      } catch {
        if (!stop) {
          setCandles([]);
          setFailed(true);
        }
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 30000);
    return () => {
      stop = true;
      window.clearInterval(timer);
    };
  }, [client, pair, timeframe, pairs.length]);

  const selected = quotes.find((quote) => quote.pair === pair);

  if (!pairs.length) {
    return (
      <div className="page">
        <h1 className="page-title">Markets</h1>
        <section className="card">
          <Empty
            title={market === "stocks" ? "No stocks to chart" : "No markets yet"}
            body={
              market === "stocks"
                ? "Start the stock engine with trademate-cli stocks paper. Candles load after an Upstox token is available."
                : "The bot has not published a whitelist."
            }
          />
        </section>
      </div>
    );
  }

  return (
    <div className="page">
      <h1 className="page-title">Markets</h1>
      <section className="card">
        <div className="chart-head">
          <div className="coin">
            <span className="coin-badge" style={{ background: coinColor(splitPair(pair).base) }}>
              {splitPair(pair).base.slice(0, 1)}
            </span>
            <span>
              <strong>{pair}</strong>
              <small className={pnlClass(selected?.change)}>{formatSignedPct(selected?.change ?? null)} 24h</small>
            </span>
          </div>
          <div className="chart-price">{formatPrice(selected?.price ?? candles[candles.length - 1]?.close, stake)}</div>
        </div>
        <div className="chip-row">
          {pairs.map((item) => (
            <button key={item} type="button" className={item === pair ? "chip-btn active" : "chip-btn"} onClick={() => setPair(item)}>
              {item}
            </button>
          ))}
        </div>
        <div className="chip-row">
          {FRAMES.map((frame) => (
            <button
              key={frame}
              type="button"
              className={frame === timeframe ? "chip-btn active" : "chip-btn"}
              onClick={() => setTimeframe(frame)}
            >
              {frame}
            </button>
          ))}
        </div>
        {failed && candles.length === 0 ? (
          <Empty title="No candles for this timeframe" body="The bot only publishes candles it has loaded. Try the strategy timeframe." />
        ) : (
          <CandleChart candles={candles} currency={stake} />
        )}
      </section>
    </div>
  );
}
