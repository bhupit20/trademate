# TradeMate

**A risk-first crypto trading bot.** TradeMate adds an independent Risk Engine that every order must pass, so a strategy can lose a trade but cannot blow up the account.

> **Status: v0, research stage.** Spot, long-only, dry-run by default. No strategy in this repo is a proven edge, and nothing here promises profit. Most retail trading bots lose money. Use it to test ideas safely first.

## Why TradeMate

The trading engine handles market data, backtesting and execution well. What it leaves to you is a strict, strategy-proof risk layer. TradeMate puts one in front of every entry:

| Rule | Default | What it does |
| --- | --- | --- |
| Capital at work | 50% of equity | The other 50% is a reserve that is never used for new trades or for adding to losing positions |
| Daily loss limit | 2% of start-of-day equity (UTC) | Closes positions and stops trading until the next UTC day |
| Weekly loss limit | 4% | Stops trading until the next UTC week |
| Position sizing | 0.5% of equity at risk per trade | `quantity = risk amount / (stop distance + fees + slippage)`, never more than the daily budget left |
| Reward to risk | at least 1:3 after costs | Entries below this are rejected |
| Exposure caps | 20% per asset, 3 open positions | Applied on top of the 50% total |

Extra guards: no adding to an open pair, stops wider than 10% are rejected, an order larger than the approved size is blocked (the engine can round a stake up to the exchange minimum), and halts survive a restart.

All values are set in `config/config.dry-run.json` under `trademate_risk`.

## How it fits together

```
Exchange (CCXT) -> Strategy engine -> Risk Guard -> Order execution -> Exchange
                                         |
                              Risk state saved to disk
```

- `trademate/risk_engine.py` holds the rules, halts, sizing and state save/load. It has no dependency on the trading engine and is tested on its own.
- `trademate/strategy_base.py` is the base strategy class. It sizes every stake through the Risk Engine, gates entries, stores the stop and target on each trade, and forces an exit when a halt is active.
- `user_data/strategies/trademate_trend.py` is a **placeholder** trend strategy that exercises the whole pipeline. It is not an edge.

## Quick start

```bash
git clone https://github.com/bhupit20/trademate.git
cd trademate
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

python -m pytest                       # 49 tests should pass
trademate-cli list-strategies --config config/config.dry-run.json --userdir user_data
```

### Backtest and dry-run with real data

The exchange in the config (`binance`) is a placeholder. Pick one you can legally use first.

```bash
trademate-cli download-data   --config config/config.dry-run.json --userdir user_data -t 4h --days 1100
trademate-cli backtesting     --config config/config.dry-run.json --userdir user_data --strategy TradeMateTrend
trademate-cli trade           --config config/config.dry-run.json --userdir user_data --strategy TradeMateTrend
```

`trade` runs in dry-run mode (simulated money, real prices). The config contains no API keys. Do not trade live until a strategy passes backtest and at least four weeks of paper trading.

## Writing a strategy

Subclass `TradeMateBase`, provide indicators and signals, and return the stop and target for each entry:

```python
from trademate.strategy_base import TradeMateBase

class MyStrategy(TradeMateBase):
    timeframe = "4h"

    def populate_indicators(self, dataframe, metadata): ...
    def populate_entry_trend(self, dataframe, metadata): ...
    def populate_exit_trend(self, dataframe, metadata): ...

    def entry_levels(self, pair, rate, dataframe):
        return stop_price, target_price   # or None to skip the entry
```

Sizing, exposure, halts and the reward-to-risk filter are applied for you.

## Gates before real money

| Stage | Pass criteria (starting values) |
| --- | --- |
| Backtest | 2+ years across rising and falling markets, 100+ trades, profit factor 1.3+, max drawdown 15% or less, win rate 35%+ at 1:3, positive in 70%+ of walk-forward windows, works on 3 liquid pairs |
| Paper trading | 4+ weeks and 30+ trades, close to backtest results, zero rule breaches or duplicate orders |
| Live, small | 10% of the allowed capital first, scale only after 4 clean weeks |

## Known limits

- **Not built yet:** an independent Watchdog process that halts and flattens even if the strategy crashes, a 24-hour delay before raised limits take effect, Telegram setup, a custom dashboard.
- Risk limits are read from the config at start-up, so editing the file and restarting changes them at once.
- Equity is free stake currency plus open positions at market value. Exposure limits use cost basis for open positions.
- In backtests, unrealized losses are valued at the last candle close.
- A fresh install has no history, so the first day's loss baseline is the equity at first start.
- `stoploss_on_exchange` is enabled; confirm your exchange supports stop-market orders before live use.

## Roadmap

1. Real-data backtests and walk-forward testing of the first strategies.
2. Watchdog process and limit cooling-off.
3. Paper trading for four weeks or more, then a small live trial.
4. Dashboard and alerts, then performance monitoring per strategy.

## License

No license has been chosen yet. TradeMate builds on a GPL-3.0 licensed open-source trading framework, so check the obligations before sharing or selling a modified version.

## Disclaimer

This software is for research and education. Trading crypto carries a high risk of loss, and stops do not guarantee a maximum loss. You are responsible for your own decisions, taxes and local regulations.
