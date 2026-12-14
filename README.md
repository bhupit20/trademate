# TradeMate

**A risk-first trading bot.** Crypto goes through Freqtrade. Indian equities (NSE/BSE cash) go through a separate stock engine that uses the same Risk Engine. A strategy can lose a trade, but it cannot blow up the account.

> **Status: v0, research stage.** Crypto is spot, long-only, dry-run by default. Stocks are NSE/BSE cash, long-only, paper by default. A local dashboard covers both. No strategy in this repo is a proven edge, and nothing here promises profit. Most retail trading bots lose money. Use it to test ideas safely first.

A laptop copy stops when the lid closes. [Run on a VPS](#run-on-a-vps) keeps the paper engines on a static IP in India.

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

python -m pytest
trademate-cli list-strategies --config config/config.dry-run.json --userdir user_data
```

### Backtest and dry-run with real data

The exchange in the config (`binance`) is a placeholder. Pick one you can legally use first.

```bash
trademate-cli download-data   --config config/config.dry-run.json --userdir user_data -t 4h 1d --timerange 20210101-
trademate-cli backtesting     --config config/config.dry-run.json --userdir user_data --strategy TradeMateTrend
trademate-cli trade           --config config/config.dry-run.json --userdir user_data --strategy TradeMateTrend
```

`TradeMateTrend` is the running default. These are opt-in. Pass `--strategy` with one of the names. None of them beat the baseline on both out-of-sample windows, so none of them is the default:

| Strategy | Style |
| --- | --- |
| `TradeMateTrendV2` | Daily 200 EMA regime, 4h ADX, pullback through the 20 EMA |
| `TradeMateDonchian` | 20-bar Donchian breakout, same daily regime, break-even and a 3 ATR trail |
| `TradeMateRange` | RSI / Bollinger reclaim when ADX is low. Target is the upper band |
| `TradeMateMtfMomentum` | Daily 50/200 EMA stack, 4h ADX, MACD cross |
| `TradeMateVolTrend` | Cross of the 55 EMA only inside a volatility band, half off at 2R |

`scripts/walkforward.sh` reproduces the comparison. `scripts/download-crypto.sh` re-downloads clean Binance 4h and 1d candles into `user_data/data/binance`.

`trade` runs in dry-run mode (simulated money, real prices). The config contains no API keys. Do not trade live until a strategy passes backtest and at least four weeks of paper trading. Live start is refused unless the checks in [Go live](#go-live) pass.

If `user_data/data` has corrupt candles, re-download with `--erase`:

```bash
./scripts/download-crypto.sh
```

That writes 4h and 1d spot candles from 2021-01-01 into `user_data/data/binance`. It calls `download-data --erase` when `api.binance.com` answers. When that API is blocked it erases the directory and refills it from `data.binance.vision`. The same `--erase` command by hand is:

```bash
trademate-cli download-data \
  --config config/config.dry-run.json \
  --userdir user_data \
  -t 4h 1d \
  --timerange 20210101- \
  --erase
```

`--erase` deletes the stored candles for those pairs and timeframes before writing new ones. Use it when a file is truncated, prices do not match the exchange, or a backtest is full of impossible exits.

`api.binance.com` answers HTTP 451 from some regions. `scripts/walkforward.sh --download` reads the public files at `data.binance.vision` instead, and `config/config.backtest-public.json` points the backtest's market metadata at `data-api.binance.vision`. That file does not change dry-run or live trading. Pass it as a second `--config` only when the main API is blocked.

### Paper test entry (crypto)

`config/config.dry-run.json` sets `force_entry_enable` to false, so an unattended dry-run will not accept a manual order. To send one test entry, copy that file to gitignored `config/config.local.json`, set `force_entry_enable` to true only in the copy, and start with both `--config` arguments. The bot API is `POST /api/v1/forceenter` with `{"pair":"BTC/USDT","side":"long"}`. Freqtrade still calls `confirm_trade_entry`, so the Risk Engine can reject the order. Put the flag back to false when you are done. Leave it false in the live config.

## Dashboard

TradeMate has its own dashboard. It talks to the bot's local REST API. The screen shows a paper or live badge, estimated balance, today's PnL, whitelist prices, open positions, orders, trade history, a candle chart, and the Risk Engine.

One command, from the repo root (macOS or Linux, Node 20 or newer):

```bash
./scripts/run-dashboard.sh
```

That installs the UI dependencies if needed and serves http://127.0.0.1:5173. The dev server proxies `/api` to http://127.0.0.1:8080, so the browser does not need CORS.

The bot has to be running with its API on that port. Copy `config/config.api.example.json` into the gitignored `config/config.local.json`, set a username, password, and `jwt_secret_key`, then:

```bash
trademate-cli trade \
  --config config/config.dry-run.json \
  --config config/config.local.json \
  --userdir user_data \
  --strategy TradeMateTrend
```

Sign in with that username and password. Leave the bot address blank. The badge reads **PAPER** while `dry_run` is true and **LIVE** only when the bot reports `dry_run: false`.

`./scripts/serve-dashboard.sh` builds the UI and serves it at http://127.0.0.1:8088 with the same proxy. `npm run dev` and `npm run build` live in `dashboard/`.

If you open the UI from a different origin than the proxy, add that origin to `api_server.CORS_origins` with no trailing slash:

```json
"CORS_origins": [
  "http://127.0.0.1:5173",
  "http://localhost:5173",
  "http://127.0.0.1:8088",
  "http://localhost:8088"
]
```

The risk panel reads `GET /api/v1/trademate/risk`, which TradeMate adds when the bot starts through `trademate-cli` or a TradeMate strategy. It reports capital deployed against the 50% cap, daily and weekly loss against their limits, and open positions against the cap. `GET /api/v1/trademate/pnl` reports gross, fees, and net after the estimated tax line. Pause and Resume in the top bar are per engine. **Stop all** asks for confirmation, then flattens open positions on both engines and stops both. A closed stock session is reported instead of a made-up fill.

The dev server proxies `/api` to the crypto bot on `127.0.0.1:8080`, `/stocks-api` to the stock engine on `127.0.0.1:8081`, and `/signals-api` to the alerts process on `127.0.0.1:8083`. Use the **Crypto / Stocks** switch in the top bar. Crypto keeps using `/api`. Each market has its own sign-in and its own PAPER or LIVE badge. The **Signals** tab lists webhook signals.

## Stocks (NSE/BSE cash)

Freqtrade does not trade Indian equities. `trademate/stocks` is a separate process. It reuses `RiskEngine` (50% deployed, 2% daily halt, 4% weekly halt, 0.5% risk per trade, minimum 1:3, three positions, 20% per name) in INR. The placeholder strategy is `TradeMateStockTrend` on RELIANCE, TCS, HDFCBANK, INFY, and ICICIBANK. It is not an edge. `config/config.stocks.paper.json` boots in `initial_state: running`, so a restart keeps trading without `POST /start`. The live example stays `initial_state: stopped`.

```bash
PYTHONUNBUFFERED=1 trademate-cli stocks paper      # default. Simulated fills, real Upstox prices when a token is present
trademate-cli stocks backtest --symbol RELIANCE --candles candles.json
trademate-cli stocks backtest --all --candles-dir user_data/data/stocks
trademate-cli stocks backtest --all --candles-dir user_data/data/stocks --strategy TradeMateStockTrendV2
trademate-cli stocks login      # daily OAuth, after the app below exists
trademate-cli stocks live       # refused until the checklist passes
```

`--all` runs the watchlist through one shared cash balance and one Risk Engine (the 50% cap, three positions, and the loss halts apply to the book). Repeat `--symbol` or pass a comma-separated list to choose a subset. The config strategy stays `TradeMateStockTrend`. These are opt-in with `--strategy`:

| Strategy | Style |
| --- | --- |
| `TradeMateStockTrendV2` | EMA 50, session VWAP, 1.5x volume, skips the open and the last bar |
| `TradeMateStockDonchian` | 20-bar high breakout above the 50 EMA, break-even and a 3 ATR trail |
| `TradeMateStockRange` | Lower-band reclaim while ADX is quiet. Target is the upper band |
| `TradeMateStockMomentum` | Cross of the 20 EMA in an ADX uptrend, half off at 2R |

Paper mode starts a local API on `127.0.0.1:8081`. The username and password are written to gitignored `config/stocks-api-login.txt`. Sign in on the dashboard with **Stocks** selected and the API base left blank. Lines are written to `user_data/logs/stocks.log` and flushed on every record. `PYTHONUNBUFFERED=1` keeps the terminal output from sitting in a block buffer. Every Upstox request sends `Accept: application/json` and `User-Agent: TradeMate/<version> (+https://github.com/bhupit20/trademate)`. If Cloudflare answers with error 1010, the CLI and the dashboard say so instead of only showing prices as offline.

### Paper test entry (stocks)

`POST /api/v1/forceenter` with `{"pair":"RELIANCE/INR","side":"long"}` opens one long in paper mode. The stop defaults to 2% and the target to 4R. The order still goes through the Risk Engine, so a halt, a full book, or a reward below 1:3 refuses it. Live mode returns 403 unless `force_entry_enable` is the boolean `true` in the stock config. The paper config and the live example leave that flag false. Do not set it on a live config except for an intentional test, and turn it off again after. The dashboard proxy accepts the same path under `/stocks-api`.

### Upstox app

1. Open the [Upstox developer console](https://account.upstox.com/developer/apps) and create an app.
2. Set the redirect URI to `http://127.0.0.1:8082/callback`. It must match exactly.
3. Copy the API key and secret into the environment. Do not commit them.

   ```bash
   export UPSTOX_API_KEY="..."
   export UPSTOX_API_SECRET="..."
   # optional, if you registered a different localhost URI
   export UPSTOX_REDIRECT_URI="http://127.0.0.1:8082/callback"
   ```

4. Daily login (a normal OAuth token lasts until 03:30 IST):

   ```bash
   trademate-cli stocks login
   ```

   The browser opens the Upstox dialog. The helper listens on the redirect URI, exchanges the code, and writes `config/upstox_token.json` with mode 600. That file is gitignored. The login does not overwrite `~/.trademate/upstox_access_token`.

### Which token is used

The first one that applies:

1. `--token-file`, when a command has that flag.
2. `UPSTOX_ACCESS_TOKEN`.
3. A daily token in `config/upstox_token.json` that has not reached its 03:30 IST expiry.
4. The raw token in `~/.trademate/upstox_access_token` (mode 600 on the machine that owns it). An extended token (`isExtended`, valid well past a single session) is stored this way and is not expired locally at 03:30 IST.
5. An expired daily file, so the CLI can tell you to log in again.

To use a fresh daily token for live orders, pass it explicitly or move the extended home file aside. Otherwise the home file keeps winning after the daily file expires.

### Market data vs account APIs

Paper mode only needs market data: `GET /v2/market-quote/ltp`, quotes, and v3 historical or intraday candles. It does not call funds, positions, or orders. Fills, MIS/CNC, and the INR ledger are local. Starting capital defaults to ₹1,00,000 (`starting_capital` in `config/config.stocks.paper.json`). Brokerage, STT, exchange charges, SEBI fee, GST, stamp duty, and a flat delivery DP charge are applied from `costs` in that file. They are approximate. Check them against a contract note.

Upstox account APIs (profile, funds, positions, orders) answer `UDAPI1221` unless the request comes from the static IP registered on the developer app. The CLI and the dashboard then say: **Upstox account APIs need your static IP registered in the Upstox developer app.** Paper trading continues on market data. Register the IP in the Upstox app (primary, and secondary if you use one) before live orders.

Extended tokens can read market data from other networks and may still be blocked for order APIs. Live mode should use a normal daily OAuth token minted while you are on the registered static IP.

### Hours, products, holidays

NSE cash is 09:15–15:30 IST. 09:00–09:15 is pre-open: orders can be queued and are not filled until the open. Nothing is sent on weekends, on dates in `config/nse_holidays.json`, or after 15:30. The 2026 holiday list follows NSE circular NSE/CMTR/71775 (12 December 2025). Edit that file when the exchange updates it. Muhurat timing is not assumed.

`product` is `MIS` (intraday, squared off at 15:15 IST by default, `market.mis_square_off`) or `CNC` (delivery, left open). The dashboard shows MIS or CNC on the position.

### Go live (stocks)

Live trading stays off until every line below is true. `config/config.stocks.paper.json` is `dry_run: true`. Copy `config/config.stocks.live.example.json` only when you mean it. `config/*.live.json` is gitignored.

1. Backtest the placeholder, or your own strategy, on historical candles. A failed backtest stops here.
2. Paper trade for at least four weeks. The badge must say PAPER. Watch the Risk panel. No rule breaches, no duplicate orders.
3. Register this machine's public IP as the static IP on the Upstox developer app.
4. From that IP, run `trademate-cli stocks login` so `config/upstox_token.json` is a normal daily token. Do not rely on an extended token for orders.
5. Set `trademate_risk.max_capital_quote` to the most INR the bot may size against. Live start refuses limits looser than the defaults.
6. Set a real API password (`TRADEMATE_STOCKS_API_PASSWORD` and `TRADEMATE_STOCKS_JWT_SECRET`, or the gitignored login file).
7. Check, without sending orders:

   ```bash
   TRADEMATE_STOCKS_LIVE_CONFIRM=yes trademate-cli stocks live --config config/config.stocks.live.json
   ```

   Preflight calls `GET /v2/user/profile`. It must succeed. `TRADEMATE_STOCKS_LIVE_CONFIRM` must be the exact string `yes`. `UDAPI1221` refuses the start and prints the static-IP message. The example config boots in `initial_state: stopped`.
8. Open the dashboard, select Stocks, and confirm the badge says **LIVE** and the session says **Market open** before you press Start.
9. Keep **Stop all** in reach. It market-exits open positions only while the cash session is open, then stops the engine. Crypto is flattened in the same action.
10. Scale only by editing the cap and restarting. Do not loosen the loss limits to get a trade through.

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

## Go live

Live trading is off unless you opt in. `config/config.dry-run.json` stays `dry_run: true`. Nothing in this repo contains an exchange key.

1. Backtest `TradeMateTrend` (or your strategy) against the table above. A failed backtest stops here.
2. Paper trade for at least four weeks and 30 trades. Watch it on the dashboard. The badge must say PAPER. There should be no risk-rule breaches and no duplicate orders.
3. Create an exchange API key that can trade and cannot withdraw. Restrict it to your IP. Binance and Binance US are checked for withdrawal permission. Other exchanges are not; confirm that yourself.
4. Copy `config/config.live.example.json` to `config/config.live.json`. That filename is gitignored. The example is Binance. Set `exchange.name` to another id the engine supports (for example `okx`, `kraken`, `bybit`, `kucoin`). OKX and KuCoin also need `exchange.password`.
5. Put the key and secret in the environment or in gitignored `config/config.secrets.json` (see `config/config.secrets.example.json`). Do not commit them.

   ```bash
   export TRADEMATE_EXCHANGE_KEY="..."
   export TRADEMATE_EXCHANGE_SECRET="..."
   # optional, for exchanges that require it
   export TRADEMATE_EXCHANGE_PASSWORD="..."
   # optional override of exchange.name
   export TRADEMATE_EXCHANGE="binance"
   ```

   `TRADEMATE_EXCHANGE_*` is copied to `FREQTRADE__EXCHANGE_*` for the process. A secrets file next to the config is passed as an extra `--config`. Environment variables win over the file. The file wins over empty placeholders in the example.
6. Set `available_capital` and `trademate_risk.max_capital_quote` to a small quote amount. The example uses 500 USDT. New entries are sized against the smaller of equity and that cap. Live start also refuses limits looser than the defaults: 50% deployed, 2% daily, 4% weekly, 0.5% per trade, 1:3, 3 positions, 20% per asset.
7. Set a real `api_server` password and `jwt_secret_key` in `config/config.local.json`. The example leaves the password empty on purpose.
8. Check, without starting the bot:

   ```bash
   TRADEMATE_LIVE_CONFIRM=yes trademate-cli live-check \
     --config config/config.live.json \
     --strategy TradeMateTrend
   ```

   `TRADEMATE_LIVE_CONFIRM` must be the exact string `yes`.
9. Start only after that command prints that the preflight passed. The example boots in `initial_state: stopped`, so it does not place orders until you press Start.

   ```bash
   TRADEMATE_LIVE_CONFIRM=yes trademate-cli trade \
     --config config/config.live.json \
     --config config/config.local.json \
     --userdir user_data \
     --strategy TradeMateTrend
   ```

   `trademate-cli trade` runs the same checks and exits before the engine starts if they fail. `--dry-run` still forces paper mode.
10. Open the dashboard and confirm the badge says **LIVE**. Then press Start.
11. Keep **Stop all** in reach. It flattens open crypto and stock positions, then stops both engines.
12. Scale only after four clean weeks, by editing the cap and restarting. Do not loosen the loss limits to get a trade through.

## Walk-forward

`scripts/walkforward.sh` (or `python3 scripts/walkforward.py`) prints in-sample, out-of-sample, and monthly results for the baseline and every candidate. Add `--download` on a machine that does not already have candles. `./scripts/download-crypto.sh` is the clean crypto re-download. Parameters are fixed in the strategy files. The only in-sample adjustment was a pre-declared trade-count fallback: the textbook RSI/ADX gate took one crypto trade and no stock trades, so those two range strategies use RSI below 40 and ADX below 25. Nothing was changed after the out-of-sample run.

Crypto windows, fixed beforehand:

- In-sample: 2023-01-01 through 2024-12-31
- Out-of-sample: 2025-01-01 through 2026-12-10
- Reference year, not used for tuning: 2025-12-10 through 2026-12-10

Candles are Binance spot 4h and 1d from `data.binance.vision`, 2021-01-01 through 2026-12-13, pairs BTC/USDT, ETH/USDT, SOL/USDT. `api.binance.com` returned HTTP 451, so the public archive was used. The fee is 0.1% per side. Profit is after that fee. The Fees column is USDT. The 2021-2022 history only warms the daily moving averages.

A candidate beats the baseline only when out-of-sample profit and profit factor are both higher, max drawdown is not more than 2 percentage points worse, and there are enough trades (15 on the long crypto window, 8 on the reference year). Crypto also has to win on the reference year. A pass is not a reason to loosen the risk limits.

The baseline on the reference year matches the earlier report: 68 trades, 14.7% wins, -6.78%, 10.60% max drawdown, 0.65 profit factor. From 2025-01-01 it made +1.97% with profit factor 1.05.

| Window | Strategy | Trades | Win rate | Profit % | Max drawdown | Profit factor | Fees (USDT) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| in-sample | TradeMateTrend | 160 | 33.1% | 56.69% | 5.75% | 2.03 | 54.74 |
| in-sample | TradeMateTrendV2 | 77 | 35.1% | 7.77% | 5.77% | 1.60 | 17.49 |
| in-sample | TradeMateDonchian | 152 | 50.7% | 25.54% | 3.88% | 1.86 | 40.69 |
| in-sample | TradeMateRange | 34 | 26.5% | -4.65% | 5.49% | 0.46 | 12.75 |
| in-sample | TradeMateMtfMomentum | 78 | 35.9% | 2.65% | 4.49% | 1.21 | 17.60 |
| in-sample | TradeMateVolTrend | 365 | 20.3% | 4.74% | 6.16% | 1.09 | 82.25 |
| out-of-sample | TradeMateTrend | 125 | 20.8% | 1.97% | 10.89% | 1.05 | 36.51 |
| out-of-sample | TradeMateTrendV2 | 46 | 17.4% | -5.09% | 5.44% | 0.47 | 11.05 |
| out-of-sample | TradeMateDonchian | 78 | 41.0% | 1.86% | 5.23% | 1.10 | 20.65 |
| out-of-sample | TradeMateRange | 54 | 44.4% | -7.27% | 7.55% | 0.40 | 18.83 |
| out-of-sample | TradeMateMtfMomentum | 34 | 38.2% | 0.12% | 1.48% | 1.03 | 9.32 |
| out-of-sample | TradeMateVolTrend | 373 | 15.8% | -16.43% | 20.34% | 0.71 | 82.47 |
| reference year | TradeMateTrend | 68 | 14.7% | -6.78% | 10.60% | 0.65 | 19.22 |
| reference year | TradeMateTrendV2 | 18 | 11.1% | -2.24% | 2.24% | 0.47 | 4.79 |
| reference year | TradeMateDonchian | 17 | 17.6% | -4.39% | 4.39% | 0.22 | 4.47 |
| reference year | TradeMateRange | 29 | 51.7% | -1.42% | 2.01% | 0.73 | 11.19 |
| reference year | TradeMateMtfMomentum | 8 | 50.0% | -0.21% | 0.88% | 0.77 | 2.11 |
| reference year | TradeMateVolTrend | 163 | 13.5% | -10.71% | 10.92% | 0.57 | 40.21 |

No crypto candidate wins both out-of-sample windows. Donchian is the closest on the long window (profit factor 1.10 and a smaller drawdown) but its return is 1.86% against the baseline's 1.97%, and on the reference year its profit factor is 0.22 against 0.65. The dry-run default stays `TradeMateTrend`.

Stocks had no Upstox token. The file is Yahoo Finance daily bars, adjusted for splits, from 2021-01-01 through 2026-12-14, timestamped 10:00 IST. The backtest uses CNC costs because holds span days. The paper engine is still 15-minute MIS. In-sample is 2021-01-01 to 2024-12-20. Out-of-sample is 2024-12-20 to 2026-12-14. Fees are INR. Profit is after those charges.

| Window | Strategy | Trades | Win rate | Profit % | Max drawdown | Profit factor | Fees (INR) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| in-sample | TradeMateStockTrend | 45 | 24.4% | -2.82% | 12.29% | 0.84 | 4123.56 |
| in-sample | TradeMateStockTrendV2 | 7 | 28.6% | -0.02% | 1.89% | 0.99 | 603.03 |
| in-sample | TradeMateStockDonchian | 76 | 36.8% | 1.15% | 4.61% | 1.07 | 6705.39 |
| in-sample | TradeMateStockRange | 21 | 9.5% | -2.23% | 3.02% | 0.57 | 2212.65 |
| in-sample | TradeMateStockMomentum | 37 | 27.0% | -6.87% | 7.39% | 0.28 | 3166.50 |
| out-of-sample | TradeMateStockTrend | 20 | 10.0% | -5.73% | 8.29% | 0.36 | 1838.11 |
| out-of-sample | TradeMateStockTrendV2 | 9 | 11.1% | -2.89% | 4.48% | 0.30 | 787.41 |
| out-of-sample | TradeMateStockDonchian | 30 | 30.0% | -2.31% | 4.99% | 0.60 | 2597.26 |
| out-of-sample | TradeMateStockRange | 15 | 6.7% | -4.01% | 5.29% | 0.36 | 1552.37 |
| out-of-sample | TradeMateStockMomentum | 13 | 30.8% | -0.86% | 2.89% | 0.67 | 1165.34 |

Donchian and Momentum lost less than the placeholder on that daily window, with a higher profit factor and a smaller drawdown. Both still lose money (profit factor 0.60 and 0.67). That test is not the 15-minute paper session. The paper default stays `TradeMateStockTrend`. `scripts/walkforward.sh` prints the monthly crypto breakdown. A fresh one-month stock account cannot warm these indicators, so the script does not treat those slices as a test.

## Telegram

Alerts are off until a token is set. The engines then trade exactly as before. One notifier sends the same text for both books: entry, exit, stop, risk halt, engine error or disconnect, a daily P&L summary, and a weekly summary. Stocks prints at 15:35 IST. Crypto prints at 23:55 IST. The weekly note is Sunday at 23:55 IST.

### BotFather

1. In Telegram, open [@BotFather](https://t.me/BotFather) and send `/newbot`.
2. Copy the token. Do not commit it and do not paste it into a log.
3. Send any message to the new bot, then open `https://api.telegram.org/bot<token>/getUpdates` once and copy the numeric `chat.id`. That is the only chat the bot will answer.
4. Put the two values in the environment or in gitignored `config/telegram.json` (start from `config/telegram.example.json`):

   ```bash
   export TELEGRAM_BOT_TOKEN="123456:replace-me"
   export TELEGRAM_CHAT_ID="123456789"
   ```

   A freqtrade `telegram` block is read only when those two are empty. Leave `"enabled": false` in the freqtrade config so Freqtrade does not send a second copy. TradeMate sends the messages itself.

5. Start the command loop. It also serves the webhook:

   ```bash
   trademate-cli alerts
   ```

   `trademate-cli trade` and `trademate-cli stocks paper` start the same loop in the background when a token or `TRADEMATE_WEBHOOK_SECRET` is set.

Commands, and only from `TELEGRAM_CHAT_ID`: `/status`, `/pnl`, `/positions`, `/pause`, `/resume`, `/killswitch`, `/approve`. `/killswitch` asks you to reply `/killswitch confirm` within 60 seconds. That confirm flattens paper or live positions on both engines and stops both. `/pause crypto` and `/resume stocks` take one engine; without a name they act on both.

Optional approval holds a trade whose notional is at or above a stake-currency limit until `/approve <id>`, or cancels it when the timer ends. In `config/telegram.json`:

```json
"approval_above": { "crypto": 200, "stocks": 50000 },
"approval_timeout_seconds": 300
```

`TELEGRAM_APPROVAL_CRYPTO`, `TELEGRAM_APPROVAL_STOCKS`, and `TELEGRAM_APPROVAL_TIMEOUT` override the file. Leave the limits null to enter without a confirmation. This does not change the 50% cap, the loss halts, the 0.5% size, or the 1:3 rule.

## P&L after costs

`GET /api/v1/trademate/pnl` on each engine returns gross, fees, and net. The dashboard shows the same three figures.

Stocks use the engine's charge model (brokerage, STT, exchange, SEBI, stamp, GST, DP). Slippage is already inside the paper fill. An extra line estimates tax: 30% of positive intraday (MIS) net as speculative business income, and 20% of positive delivery (CNC) net as listed-equity STCG. Cess is not included. The line is labelled **estimate, not tax advice**.

Crypto shows exchange fees, estimated slippage from `trademate_risk.slippage_rate`, Indian VDA tax at 30% of each winning trade's price gain (losses are not netted), and 1% TDS on sale value. TDS is a withholding credit against the 30%, so net does not subtract it twice. That line is also an estimate, not tax advice.

## Webhook signals

`trademate-cli alerts` listens on `127.0.0.1:8083`.

```http
POST /webhook/signal
Content-Type: application/json
```

```json
{
  "secret": "same-as-TRADEMATE_WEBHOOK_SECRET",
  "engine": "stocks",
  "symbol": "RELIANCE",
  "side": "buy",
  "sl": 2400,
  "tp": 2800,
  "product": "MIS"
}
```

`engine` is `crypto` or `stocks`. `side` is `buy` or `sell` (`long` is accepted as buy; `short` is rejected). Crypto symbols are pairs (`BTC/USDT`). `product` is optional and only used for stocks (`MIS` or `CNC`). The secret is the body field `secret`, from `TRADEMATE_WEBHOOK_SECRET`. A wrong or missing secret is refused and is not written to the log.

Every buy is passed through the Risk Engine: size comes from the stop, the reward must be at least 1:3 after costs, and the caps and halts still apply. A rejection includes the reason. The result is appended to `user_data/trademate/signals.json` and sent to Telegram. The same signal inside two minutes is a duplicate. More than 10 signals a minute on one engine is a rate limit. Live orders stay off unless `TRADEMATE_WEBHOOK_LIVE` is the exact string `yes`. Paper engines place the order. Crypto paper still needs `force_entry_enable: true` in the gitignored local config, as described under [Paper test entry (crypto)](#paper-test-entry-crypto). The strategy checks the webhook stop and target again, so the API flag does not skip the Risk Engine.

### TradingView

Create an alert on your chart. Set the webhook URL to a tunnel that reaches this machine if TradingView is not on localhost, or to `http://127.0.0.1:8083/webhook/signal` from a script on this machine. The alert message is the JSON above, with TradingView placeholders if you want them:

```json
{
  "secret": "same-as-TRADEMATE_WEBHOOK_SECRET",
  "engine": "crypto",
  "symbol": "{{ticker}}",
  "side": "buy",
  "sl": {{plot_0}},
  "tp": {{plot_1}}
}
```

`{{ticker}}` must already look like `BTC/USDT`. A bare `BTCUSDT` is rejected.

### Chartink

In the Chartink alert, choose webhook and paste the same URL. The body cannot use Chartink's default text. Use a custom JSON body with the secret, `"engine": "stocks"`, the scan symbol, `buy` or `sell`, and numeric `sl` and `tp`. Map Chartink's symbol into `symbol`. Leave `product` as `MIS` for an intraday scan or `CNC` for delivery. Chartink will not show a fill until the Risk Engine accepts the signal; rejected scans appear on the Signals tab with the reason.

## Run on a VPS

The crypto engine, the stocks paper engine, the alerts process, and the built dashboard can run on a small Ubuntu 24.04 server in India. Upstox account calls answer only from the static IP registered on the developer app. This host stays on paper and dry-run. `deploy/paper_guard.py` exits if it sees `stocks live`, a `*.live.json` config, an exchange secret file, or `TRADEMATE_WEBHOOK_LIVE=yes`.

systemd is the process manager. Each engine is a unit with `Restart=on-failure` and a `trademate.target` that boots with the machine. Logs go to journald, capped at 200 MB and 14 days, and `user_data/logs/*.log` is rotated by logrotate. The unit files are plain text, so `python deploy/validate.py` checks them without a container runtime. Freqtrade is already a long-lived Python process with files on disk; on a 2 GB server that is the whole stack.

| Process | Command | Bind |
| --- | --- | --- |
| Crypto dry-run | `trademate-cli trade` with `--dry-run` | `127.0.0.1:8080` |
| Stocks paper | `trademate-cli stocks paper` | `127.0.0.1:8081` |
| Alerts and webhook | `trademate-cli alerts` | `127.0.0.1:8083` |
| Dashboard | built `dashboard/dist`, same `/api`, `/stocks-api`, `/signals-api` proxies | `127.0.0.1:8088` |

Caddy is the only public listener. It serves HTTPS on 443 and asks for a browser password (`basicauth`) before the dashboard or the API proxies. The dashboard sends engine credentials in `X-TradeMate-Authorization`, and the dashboard process copies that back to `Authorization` for the engine. The webhook path is the exception, so TradingView and Chartink can post. Their JSON body still has to carry `TRADEMATE_WEBHOOK_SECRET`. ufw allows SSH and 443. fail2ban jails sshd and repeated Caddy 401s.

A timer runs `deploy/healthcheck.py` every minute. After two missed checks it sends a Telegram message through the same notifier the engines use (`TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`). It sends again when the process answers, and reminds every six hours while it is still down. The message is a warning. It does not flatten positions.

### Monthly cost

Prices below are the published USD list prices, before tax, and they move. Confirm them on the provider page. Indian AWS bills add GST. Upstox wants a public IPv4, so skip an IPv6-only bundle. A domain is optional and is a few dollars a year on top. The crypto process is the heavy one. 2 GB is the comfortable size. 1 GB works; setup adds a 1 GB swap file when the machine has less than about 1.8 GB of RAM.

| Host | Region | Plan | About |
| --- | --- | --- | --- |
| [AWS Lightsail](https://aws.amazon.com/lightsail/pricing/) | Mumbai | 1 GB, 2 vCPU, 40 GB SSD | $7/month. Mumbai transfer is half the listed allowance (1 TB). A static IP is included while it is attached to the instance. |
| AWS Lightsail | Mumbai | 2 GB, 2 vCPU, 60 GB SSD | $12/month. The size to start with. Mumbai transfer on this bundle is 1.5 TB. |
| [DigitalOcean](https://www.digitalocean.com/pricing/droplets) | Bangalore (BLR1) | Basic 1 GB, 1 vCPU, 25 GB | $6/month, 1 TB transfer. The public IPv4 stays for the life of the droplet. |
| DigitalOcean | Bangalore | Basic 2 GB, 1 vCPU, 50 GB | $12/month, 2 TB transfer. |

### Create the server

Lightsail, Mumbai:

1. Create an instance: Ubuntu 24.04, the 2 GB IPv4 bundle.
2. Add your SSH key.
3. Networking → Create static IP → attach it to this instance. An unattached static IP is billed, so leave it attached.
4. Open the IPv4 firewall for SSH (22) and HTTPS (443) only.

DigitalOcean, Bangalore:

1. Create a Droplet: Ubuntu 24.04, Bangalore, the 2 GB Basic plan, and your SSH key.
2. The public IPv4 is the static address. A reserved IP is only needed if you want to move the address to another droplet later.
3. If you add a cloud firewall, allow SSH and 443 only.

Point an optional DNS name at that address if you want a public certificate. Without a name, Caddy uses an internal certificate and the browser warns once.

### Install

```bash
sudo mkdir -p /opt
sudo git clone https://github.com/bhupit20/trademate.git /opt/trademate
sudo bash /opt/trademate/deploy/setup-vps.sh
```

The script installs Python, Node 20 or newer, Caddy, ufw, and fail2ban. It creates a `trademate` user with no sudo, builds the dashboard, installs the units, and turns the firewall on. SSH is allowed before the firewall is enabled. The engines stay off while `/etc/trademate/trademate.env` still has `replace-me`.

### Secrets

Passwords live in `/etc/trademate/trademate.env`, mode 600, owner root. systemd reads it and the processes run as `trademate`. The example with placeholders is `deploy/trademate.env.example`. The filled file is gitignored as `deploy/trademate.env`.

On the Mac, from the repo:

```bash
cp deploy/trademate.env.example deploy/trademate.env
# fill deploy/trademate.env, then:
./deploy/copy-secrets.sh ubuntu@YOUR_STATIC_IP
```

That copies `config/config.local.json`, `config/stocks-api-login.txt`, `config/telegram.json`, `config/upstox_token.json`, `config/dashboard-login.txt` when they exist, plus `~/.trademate/upstox_access_token`, and `deploy/trademate.env` when you created it. It leaves `config/config.secrets.json`, `config/*.live.json`, and `.env` on the Mac. Lightsail's user is `ubuntu`. A DigitalOcean root login uses `root@YOUR_STATIC_IP`.

`TRADEMATE_API_PASSWORD` is what the alerts process uses to sign in to the crypto API, and `deploy/render_host.py` writes the same value into `config/config.local.json` on `127.0.0.1:8080`. `TRADEMATE_STOCKS_API_PASSWORD` and `TRADEMATE_STOCKS_JWT_SECRET` override `config/stocks-api-login.txt`. After the env file has real values for the browser password, both API passwords, the stocks jwt, and the webhook secret, run setup again. It is safe to re-run. It does not overwrite an existing env file.

```bash
sudo bash /opt/trademate/deploy/setup-vps.sh
```

The browser password (`TRADEMATE_BASIC_PASSWORD`) is the Caddy prompt. Setup stores only its bcrypt hash in `/etc/caddy/basicauth.env`, mode 600, and Caddy reads that as `TRADEMATE_BASIC_HASH`. The crypto and stocks passwords are the sign-in on the dashboard after that. Set `TRADEMATE_DOMAIN` and a real `TRADEMATE_ACME_EMAIL` for a Let's Encrypt certificate. Leave the domain empty to serve the IP with an internal certificate. Caddy uses the TLS-ALPN challenge, so port 80 stays closed.

Webhook URL, once HTTPS answers:

```text
https://YOUR_DOMAIN/signals-api/webhook/signal
```

Use the same JSON body as [Webhook signals](#webhook-signals). Crypto webhook entries still need `force_entry_enable` in the gitignored local config, and this kit does not turn that flag on.

`TRADEMATE_ALLOW_IPS` is optional. A space-separated list of IPs or CIDRs limits who can open the site.

### Register the IP with Upstox

In the [Upstox developer console](https://account.upstox.com/developer/apps), set the app's static IP to the VPS address. Leave the redirect URI as `http://127.0.0.1:8082/callback`.

Daily login uses the Mac browser. The callback stays on the server, through an SSH tunnel. In one terminal:

```bash
ssh -L 8082:127.0.0.1:8082 ubuntu@YOUR_STATIC_IP
```

In a second terminal:

```bash
ssh ubuntu@YOUR_STATIC_IP
sudo bash /opt/trademate/deploy/stocks-login.sh
```

The script reads the root-only env file and runs `trademate-cli stocks login` as `trademate`. It prints an Upstox URL. Open that URL on the Mac. The redirect to `http://127.0.0.1:8082/callback` travels through the tunnel. The token file is `config/upstox_token.json`, mode 600. A token copied from the Mac with `copy-secrets.sh` is enough for paper prices. Account calls such as the static-IP probe succeed from the VPS once the address is registered.

### Check

```bash
systemctl status trademate.target
journalctl -u trademate-crypto -u trademate-stocks -u trademate-alerts -u trademate-dashboard -n 50
sudo -u trademate bash -lc 'cd /opt/trademate && .venv/bin/python deploy/healthcheck.py'
```

Open `https://YOUR_DOMAIN` (or `https://YOUR_STATIC_IP`). Accept the browser password, then sign in on Crypto and on Stocks. Both badges read **PAPER**. Stocks paper boots in `initial_state: stopped`, so press Start on that book. Crypto dry-run boots running.

`fail2ban-client status sshd` shows SSH bans. A lockout from the dashboard password is `sudo fail2ban-client set caddy-auth unbanip YOUR_IP`.

### Update, back up, roll back

Before an update, record the current commit:

```bash
sudo -u trademate git -C /opt/trademate rev-parse HEAD
```

Update:

```bash
sudo -u trademate git -C /opt/trademate pull --ff-only
sudo bash /opt/trademate/deploy/setup-vps.sh
```

Setup reinstalls the package, rebuilds the dashboard, refreshes the units, and restarts the stack. The env file stays.

Back up onto the Mac. The archive contains passwords and the token.

```bash
ssh ubuntu@YOUR_STATIC_IP 'sudo tar -C / -czf - \
  etc/trademate/trademate.env \
  opt/trademate/config/config.local.json \
  opt/trademate/config/stocks-api-login.txt \
  opt/trademate/config/telegram.json \
  opt/trademate/config/upstox_token.json \
  opt/trademate/user_data \
  home/trademate/.trademate' > trademate-backup-$(date +%F).tar.gz
```

Roll back to the commit you recorded:

```bash
sudo -u trademate git -C /opt/trademate checkout THE_PREVIOUS_SHA
sudo bash /opt/trademate/deploy/setup-vps.sh
```

Stop the stack with `sudo systemctl stop trademate.target`. Start it again with `sudo systemctl start trademate.target`. `sudo systemctl restart trademate.target` restarts every engine.

### On your side

The kit does not create the server, the SSH key, the DNS name, the Upstox app, or the Telegram bot. You attach the static IP, fill `/etc/trademate/trademate.env` (or run `copy-secrets.sh`), register that IP in the Upstox app, and complete the daily login when the token expires at 03:30 IST. Turn off SSH password login once key login works. Keep the backup off the VPS.

## Known limits

- **Not built yet:** an independent Watchdog process that halts and flattens even if the strategy crashes, a 24-hour delay before raised limits take effect. The VPS health timer sends a Telegram warning when a process stops answering. It does not flatten.

- The stock engine is long-only NSE/BSE cash. It does not trade F&O. Costs are a configurable approximation, not a contract note. Loss days use UTC, the same clock as the crypto Risk Engine (the boundary is 05:30 IST).
- An extended Upstox token is enough for paper prices. Live orders need a daily OAuth token from the static IP on the Upstox app. `UDAPI1221` means that IP check failed.
- Live crypto start is gated by `trademate-cli`. Starting the engine binary directly skips that gate. The strategy still blocks new live entries when the same checks fail.
- Risk limits are read from the config at start-up, so editing the file and restarting changes them at once.
- Equity is free stake currency plus open positions at market value. Exposure limits use cost basis for open positions.
- In backtests, unrealized losses are valued at the last candle close.
- A fresh install has no history, so the first day's loss baseline is the equity at first start.
- `stoploss_on_exchange` is enabled; confirm your exchange supports stop-market orders before live use.

## Roadmap

1. Real-data backtests and walk-forward testing of the first strategies.
2. Watchdog process and limit cooling-off.
3. Paper trading for four weeks or more, then a small live trial.
4. Performance monitoring per strategy. Alerts, the kill switch, and the Signals tab are in the dashboard.

## License

No license has been chosen yet. TradeMate builds on [Freqtrade](https://www.freqtrade.io) (GPL-3.0). Check those obligations before sharing or selling a modified version. The dashboard does not use the Freqtrade name or logo.

## Disclaimer

This software is for research and education. Trading crypto or equities carries a high risk of loss, and stops do not guarantee a maximum loss. You are responsible for your own decisions, taxes, and local regulations, including Indian securities rules if you connect an Upstox account.
