#!/usr/bin/env python3
"""Reproduce the TradeMate baseline vs V2 comparison.

Crypto uses Freqtrade on Binance spot candles (4h and 1d) from 2021-01-01 so
the 200-day EMA is warm. Stocks use the shared Risk Engine backtest. An
Upstox token is used when one is already on the machine. Otherwise the script
downloads 15-minute bars from Yahoo Finance, which only serves about 60 days,
and says so.

Windows, fixed before any out-of-sample run:

- Crypto in-sample: 2023-01-01 through 2024-12-31
- Crypto out-of-sample: 2025-01-01 through 2026-12-10
- Crypto reference (the previously reported year, not used for tuning):
  2025-12-10 through 2026-12-10
- Stocks: first two thirds of the downloaded history is in-sample, the last
  third is out-of-sample. Each window starts from a fresh paper account.

V2 beats the baseline out of sample only when profit percent and profit factor
are both higher, max drawdown is not more than 2 percentage points worse, and
there are enough trades to read the result (15 crypto trades on the long
out-of-sample window, and a stock window of at least 15 calendar days). The
crypto call also has to hold on the reference year. This script does not edit
parameters from those results.

Fee in the crypto backtest is 0.1% per side (``--fee 0.001``), the same number
the Risk Engine uses. Freqtrade does not add the engine's 0.05% slippage to
the fill. Both strategies are run with that same setting.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DATA = ROOT / "user_data" / "data"
BINANCE = DATA / "binance"
STOCKS = DATA / "stocks"
RESULTS = ROOT / "user_data" / "backtest_results" / "walkforward"

PAIRS = ("BTC/USDT", "ETH/USDT", "SOL/USDT")
STOCK_SYMBOLS = ("RELIANCE", "TCS", "HDFCBANK", "INFY", "ICICIBANK")
YAHOO = {
    "RELIANCE": "RELIANCE.NS",
    "TCS": "TCS.NS",
    "HDFCBANK": "HDFCBANK.NS",
    "INFY": "INFY.NS",
    "ICICIBANK": "ICICIBANK.NS",
}
CRYPTO_IS = "20230101-20241231"
CRYPTO_OOS = "20250101-20261210"
CRYPTO_REFERENCE = "20251210-20261210"
USER_AGENT = "TradeMate/0.1 (research backfill; +https://github.com/bhupit20/trademate)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Baseline vs V2 in-sample, out-of-sample, and monthly walk-forward")
    parser.add_argument("--download", action="store_true", help="Download Binance and stock history first")
    parser.add_argument("--phase", choices=("in-sample", "out-of-sample", "all"), default="all")
    parser.add_argument("--skip-crypto", action="store_true")
    parser.add_argument("--skip-stocks", action="store_true")
    args = parser.parse_args(argv)
    notes: list[str] = []
    if args.download:
        notes.extend(download_binance())
        notes.extend(download_stocks())
    sections: list[str] = ["# TradeMate walk-forward", ""]
    if notes:
        sections.append("## Data")
        sections.extend(f"- {note}" for note in notes)
        sections.append("")
    crypto_rows: list[dict] = []
    stock_rows: list[dict] = []
    if not args.skip_crypto:
        crypto_rows, crypto_notes, monthly = run_crypto(args.phase)
        sections.extend(crypto_notes)
        sections.extend(monthly)
    if not args.skip_stocks:
        stock_rows, stock_notes, monthly = run_stocks(args.phase)
        sections.extend(stock_notes)
        sections.extend(monthly)
    sections.extend(verdict(crypto_rows, stock_rows))
    text = "\n".join(sections).rstrip() + "\n"
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "report.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


def download_binance() -> list[str]:
    BINANCE.mkdir(parents=True, exist_ok=True)
    start = date(2021, 1, 1)
    today = date.today()
    notes = []
    for pair in PAIRS:
        symbol = pair.replace("/", "")
        for interval in ("4h", "1d"):
            rows = _binance_rows(symbol, interval, start, today)
            frame = _frame(rows)
            _store_crypto(pair, interval, frame)
            notes.append(f"{pair} {interval}: {len(frame)} candles, {frame['date'].iloc[0]} to {frame['date'].iloc[-1]}")
    notes.append("Source: https://data.binance.vision spot klines. No API key.")
    return notes


def download_stocks() -> list[str]:
    STOCKS.mkdir(parents=True, exist_ok=True)
    token_note = _download_upstox()
    if token_note is not None:
        return token_note
    notes = [
        "No Upstox token in the environment, config/upstox_token.json, or ~/.trademate/upstox_access_token.",
        "Fell back to Yahoo Finance 15-minute bars. Yahoo only returns about 60 days, so the stock sample is short and is not a multi-year test.",
    ]
    from trademate.stocks.calendar import IST

    for symbol, ticker in YAHOO.items():
        candles = _yahoo_15m(ticker, IST)
        path = STOCKS / f"{symbol}.json"
        path.write_text(json.dumps(candles, indent=2) + "\n", encoding="utf-8")
        notes.append(f"{symbol}: {len(candles)} Yahoo 15m candles" + (f", {candles[0]['time']} to {candles[-1]['time']}" if candles else ", empty"))
    return notes


def run_crypto(phase: str) -> tuple[list[dict], list[str], list[str]]:
    if not any(BINANCE.glob("*-4h.*")) or not any(BINANCE.glob("*-1d.*")):
        return [], ["## Crypto", "", "No Binance 4h and 1d files in user_data/data/binance. Run `scripts/walkforward.sh --download`.", ""], []
    windows = [("in-sample", CRYPTO_IS)]
    if phase != "in-sample":
        windows.append(("out-of-sample", CRYPTO_OOS))
        windows.append(("reference 2025-12-10 to 2026-12-10", CRYPTO_REFERENCE))
    rows = []
    lines = [
        "## Crypto",
        "",
        "Freqtrade backtest, fee 0.1% per side, stake from the Risk Engine, pairs BTC/USDT ETH/USDT SOL/USDT, 4h.",
        "TradeMateTrendV2 parameters are fixed: daily EMA 200 rising over 20 days, ADX 14 at least 20 with +DI above -DI, pullback through the 20 EMA while price is above the 50 EMA, stop 2.5 ATR (widened to clear 1:3), target 4R.",
        "",
    ]
    monthly_lines: list[str] = []
    for label, timerange in windows:
        for strategy in ("TradeMateTrend", "TradeMateTrendV2"):
            summary, trades = _freqtrade(strategy, timerange)
            summary["market"] = "crypto"
            summary["window"] = label
            summary["strategy"] = strategy
            rows.append(summary)
        if label == "out-of-sample":
            monthly_lines = _monthly_from_last_oos()
    lines.extend(_table(rows))
    lines.append("")
    return rows, lines, monthly_lines


def run_stocks(phase: str) -> tuple[list[dict], list[str], list[str]]:
    from trademate.stocks.backtest import load_candle_book, performance, run_portfolio_backtest
    from trademate.stocks.config import load_config
    from trademate.stocks.strategy import TrendStrategy, load_strategy

    if not any(STOCKS.glob("*.json")):
        return [], ["## Stocks", "", "No stock candles in user_data/data/stocks. Run `scripts/walkforward.sh --download`.", ""], []
    book = load_candle_book(STOCKS)
    book = {symbol: book[symbol] for symbol in STOCK_SYMBOLS if symbol in book and len(book[symbol]) >= 3}
    if len(book) < 2:
        return [], ["## Stocks", "", "Need at least two symbols of candles to run the portfolio backtest.", ""], []
    start = min(series[0].time for series in book.values())
    end = max(series[-1].time for series in book.values())
    cut = start + (end - start) * (2 / 3)
    windows = [("in-sample", start, cut)]
    if phase != "in-sample":
        windows.append(("out-of-sample", cut, end + timedelta(seconds=1)))
    config = load_config(ROOT / "config" / "config.stocks.paper.json")
    lines = [
        "## Stocks",
        "",
        f"Portfolio backtest on {', '.join(book)}, fresh ₹{config.starting_capital:,.0f}, product {config.product}.",
        f"In-sample is {start.date()} to {cut.date()} and out-of-sample is {cut.date()} to {end.date()}. Each window starts flat. The first sessions are indicator warmup.",
        "TradeMateStockTrendV2 requires an EMA 9/21 cross above the EMA 50 and session VWAP, 1.5x the prior 20-bar volume, skips 09:15 and the 15:00 bar, takes the first signal of the day, and requires the planned move to clear 3x estimated charges. Stops still have to pass 1:3 and 10%.",
        "",
    ]
    rows = []
    for label, window_start, window_end in windows:
        sliced = {
            symbol: [candle for candle in candles if window_start <= candle.time < window_end]
            for symbol, candles in book.items()
        }
        sliced = {symbol: candles for symbol, candles in sliced.items() if len(candles) >= 3}
        for strategy_name, factory in (
            ("TradeMateStockTrend", lambda: TrendStrategy(config.fast_ema, config.slow_ema, max_stop_pct=config.max_stop_pct)),
            ("TradeMateStockTrendV2", lambda: _v2(config, load_strategy)),
        ):
            config.strategy = strategy_name
            result = run_portfolio_backtest(sliced, config, factory())
            summary = performance(result)
            summary.update(market="stocks", window=label, strategy=strategy_name)
            rows.append(summary)
    lines.extend(_table(rows))
    lines.append("")
    monthly = []
    if phase != "in-sample":
        monthly = _stock_months(book, config, cut, end)
    return rows, lines, monthly


def verdict(crypto_rows: list[dict], stock_rows: list[dict]) -> list[str]:
    lines = ["## Does V2 beat the baseline out of sample?", ""]
    lines.append(_market_verdict("Crypto", crypto_rows, "out-of-sample", min_trades=15))
    reference = [row for row in crypto_rows if row["window"].startswith("reference")]
    if reference:
        lines.append(_market_verdict("Crypto reference year", crypto_rows, reference[0]["window"], min_trades=8))
        long_ok = _beats([row for row in crypto_rows if row["window"] == "out-of-sample"], 15)[0]
        ref_ok = _beats(reference, 8)[0]
        if long_ok and ref_ok:
            lines.append("Crypto V2 beats the baseline on both out-of-sample windows under the rule above.")
        else:
            lines.append("Crypto V2 does not beat the baseline out of sample. The running default stays TradeMateTrend.")
    lines.append(_market_verdict("Stocks", stock_rows, "out-of-sample", min_trades=8, min_days=15))
    stock_oos = [row for row in stock_rows if row["window"] == "out-of-sample"]
    if stock_oos:
        span_days = stock_oos[0].get("months", 0) * 30.4375
        ok, reason = _beats(stock_oos, 8)
        if span_days < 15:
            lines.append(
                f"The stock out-of-sample window is only about {span_days:.0f} days. "
                "That is too short to switch the default, whatever the point estimate says. The running default stays TradeMateStockTrend."
            )
        elif ok:
            lines.append("Stock V2 beats the baseline on the out-of-sample window under the rule above.")
        else:
            lines.append(f"Stock V2 does not beat the baseline out of sample ({reason}). The running default stays TradeMateStockTrend.")
    lines.append("")
    return lines


def _market_verdict(name: str, rows: list[dict], window: str, min_trades: int, min_days: float | None = None) -> str:
    chosen = [row for row in rows if row["window"] == window]
    if len(chosen) < 2:
        return f"{name}: not run."
    ok, reason = _beats(chosen, min_trades)
    base = next(row for row in chosen if not row["strategy"].endswith("V2"))
    chall = next(row for row in chosen if row["strategy"].endswith("V2"))
    return (
        f"{name} {window}: V2 profit {chall['profit_pct']:.2f}% vs baseline {base['profit_pct']:.2f}%, "
        f"profit factor {_fmt_pf(chall['profit_factor'])} vs {_fmt_pf(base['profit_factor'])}, "
        f"max drawdown {chall['max_drawdown_pct']:.2f}% vs {base['max_drawdown_pct']:.2f}%, "
        f"trades {chall['trades']} vs {base['trades']}. "
        + ("Beats the baseline. " if ok else f"Does not beat the baseline ({reason}). ")
    )


def _beats(rows: list[dict], min_trades: int) -> tuple[bool, str]:
    if len(rows) < 2:
        return False, "missing a side"
    base = next(row for row in rows if not str(row["strategy"]).endswith("V2"))
    chall = next(row for row in rows if str(row["strategy"]).endswith("V2"))
    if chall["trades"] < min_trades:
        return False, f"only {chall['trades']} trades"
    if chall["profit_pct"] <= base["profit_pct"]:
        return False, "profit is not higher"
    if chall["profit_factor"] <= base["profit_factor"]:
        return False, "profit factor is not higher"
    if chall["max_drawdown_pct"] > base["max_drawdown_pct"] + 2:
        return False, "drawdown is more than 2 percentage points worse"
    return True, "higher profit and profit factor, drawdown within 2 points"


def _table(rows: list[dict]) -> list[str]:
    header = "| Window | Strategy | Trades | Trades/month | Win rate | Profit % | Max drawdown | Profit factor |"
    sep = "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"
    lines = [header, sep]
    for row in rows:
        lines.append(
            "| {window} | {strategy} | {trades} | {tpm:.2f} | {win:.1f}% | {profit:.2f}% | {dd:.2f}% | {pf} |".format(
                window=row["window"],
                strategy=row["strategy"],
                trades=row["trades"],
                tpm=row["trades_per_month"],
                win=row["win_rate"] * 100,
                profit=row["profit_pct"],
                dd=row["max_drawdown_pct"],
                pf=_fmt_pf(row["profit_factor"]),
            )
        )
    return lines


def _fmt_pf(value: float) -> str:
    if value == float("inf"):
        return "inf"
    return f"{value:.2f}"


def _freqtrade(strategy: str, timerange: str) -> tuple[dict, list[dict]]:
    import subprocess

    out = RESULTS / f"{strategy}-{timerange}"
    if out.exists():
        for child in out.iterdir():
            child.unlink()
    else:
        out.mkdir(parents=True)
    command = [
        sys.executable,
        "-m",
        "trademate",
        "backtesting",
        "--config",
        str(ROOT / "config" / "config.dry-run.json"),
        "--config",
        str(ROOT / "config" / "config.backtest-public.json"),
        "--userdir",
        str(ROOT / "user_data"),
        "--strategy",
        strategy,
        "--strategy-path",
        str(ROOT / "user_data" / "strategies"),
        "--timerange",
        timerange,
        "--timeframe",
        "4h",
        "--fee",
        "0.001",
        "--cache",
        "none",
        "--export",
        "trades",
        "--backtest-directory",
        str(out),
        "--breakdown",
        "month",
    ]
    completed = subprocess.run(command, cwd=ROOT, text=True, capture_output=True)
    log = out / "backtest.log"
    log.write_text(completed.stdout + "\n" + completed.stderr, encoding="utf-8")
    if completed.returncode != 0:
        tail = "\n".join((completed.stderr or completed.stdout).splitlines()[-30:])
        raise SystemExit(f"Freqtrade backtest failed for {strategy} {timerange}\n{tail}")
    payload = _load_backtest_payload(out)
    blob = _strategy_blob(payload, strategy)
    trades = list(blob.get("trades") or [])
    days = float(blob.get("backtest_days") or _timerange_days(timerange))
    months = max(days / 30.4375, 1 / 30.4375)
    total = int(blob.get("total_trades") or len(trades))
    wins = int(blob.get("wins") or sum(1 for trade in trades if float(trade.get("profit_abs") or 0) > 0))
    profit_pct = blob.get("profit_total_pct")
    if profit_pct is None:
        profit_pct = float(blob.get("profit_total") or 0) * 100
    # Freqtrade's "max % of account underwater".
    drawdown = blob.get("max_relative_drawdown")
    if drawdown is None:
        drawdown = blob.get("max_drawdown_account") or 0
    if float(drawdown) <= 1.5:
        drawdown = float(drawdown) * 100
    factor = float(blob.get("profit_factor") or 0)
    win_rate = blob.get("winrate")
    if win_rate is None:
        win_rate = (wins / total) if total else 0
    elif float(win_rate) > 1:
        win_rate = float(win_rate) / 100
    summary = {
        "trades": total,
        "months": months,
        "trades_per_month": total / months,
        "win_rate": float(win_rate),
        "profit_pct": float(profit_pct),
        "max_drawdown_pct": float(drawdown),
        "profit_factor": factor,
    }
    (out / "summary.json").write_text(json.dumps({"summary": summary, "trades": trades}, default=str), encoding="utf-8")
    return summary, trades


def _monthly_from_last_oos() -> list[str]:
    lines = ["### Crypto monthly walk-forward (out-of-sample, frozen parameters)", ""]
    lines.append("Each month is the closed trades from the single out-of-sample backtest. The wallet is not reset, and parameters are not refit.")
    lines.append("")
    lines.append("| Month | Strategy | Trades | Win rate | Profit % of month-start equity |")
    lines.append("| --- | --- | ---: | ---: | ---: |")
    for strategy in ("TradeMateTrend", "TradeMateTrendV2"):
        path = RESULTS / f"{strategy}-{CRYPTO_OOS}" / "summary.json"
        if not path.is_file():
            continue
        saved = json.loads(path.read_text(encoding="utf-8"))
        lines.extend(_month_rows(strategy, saved.get("trades") or []))
    lines.append("")
    return lines


def _month_rows(strategy: str, trades: list[dict]) -> list[str]:
    starting = 1000.0
    equity = starting
    buckets: dict[str, list[dict]] = {}
    for trade in sorted(trades, key=lambda item: str(item.get("close_date") or "")):
        month = str(trade.get("close_date") or "")[:7]
        if len(month) != 7:
            continue
        buckets.setdefault(month, []).append(trade)
    lines = []
    for month in sorted(buckets):
        group = buckets[month]
        profit = sum(float(trade.get("profit_abs") or 0) for trade in group)
        wins = sum(1 for trade in group if float(trade.get("profit_abs") or 0) > 0)
        base = equity if equity else starting
        lines.append(
            f"| {month} | {strategy} | {len(group)} | {(wins / len(group) * 100) if group else 0:.1f}% | {profit / base * 100:.2f}% |"
        )
        equity += profit
    return lines


def _stock_months(book, config, cut, end) -> list[str]:
    from trademate.stocks.backtest import performance, run_portfolio_backtest
    from trademate.stocks.strategy import TrendStrategy, load_strategy

    lines = ["### Stock monthly walk-forward (out-of-sample months, fresh account, frozen parameters)", ""]
    lines.append("| Month | Strategy | Trades | Trades/month | Win rate | Profit % | Max drawdown | Profit factor |")
    lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
    cursor = datetime(cut.year, cut.month, 1, tzinfo=cut.tzinfo)
    while cursor < end:
        nxt = _next_month(cursor)
        window_start = max(cursor, cut)
        sliced = {
            symbol: [candle for candle in candles if window_start <= candle.time < nxt]
            for symbol, candles in book.items()
        }
        sliced = {symbol: candles for symbol, candles in sliced.items() if len(candles) >= 3}
        if sliced:
            for strategy_name, factory in (
                ("TradeMateStockTrend", lambda: TrendStrategy(config.fast_ema, config.slow_ema, max_stop_pct=config.max_stop_pct)),
                ("TradeMateStockTrendV2", lambda: _v2(config, load_strategy)),
            ):
                config.strategy = strategy_name
                result = run_portfolio_backtest(sliced, config, factory())
                summary = performance(result)
                summary.update(window=cursor.strftime("%Y-%m"), strategy=strategy_name)
                lines.append(_table([summary])[-1])
        cursor = nxt
    lines.append("")
    return lines


def _v2(config, load_strategy):
    config.strategy = "TradeMateStockTrendV2"
    return load_strategy(config)


def _next_month(moment: datetime) -> datetime:
    year = moment.year + (1 if moment.month == 12 else 0)
    month = 1 if moment.month == 12 else moment.month + 1
    return moment.replace(year=year, month=month, day=1)


def _binance_rows(symbol: str, interval: str, start: date, today: date) -> list[list[float]]:
    rows: dict[int, list[float]] = {}
    cursor = date(start.year, start.month, 1)
    while cursor <= today:
        if cursor.year == today.year and cursor.month == today.month:
            day = date(cursor.year, cursor.month, 1)
            while day < today:
                _take_zip(_daily_url(symbol, interval, day), rows)
                day += timedelta(days=1)
            break
        _take_zip(_monthly_url(symbol, interval, cursor), rows)
        year = cursor.year + (1 if cursor.month == 12 else 0)
        month = 1 if cursor.month == 12 else cursor.month + 1
        cursor = date(year, month, 1)
    if not rows:
        raise SystemExit(f"No Binance candles for {symbol} {interval}")
    return [rows[key] for key in sorted(rows)]


def _take_zip(url: str, rows: dict[int, list[float]]) -> None:
    try:
        raw = _get(url)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return
        raise
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        name = archive.namelist()[0]
        text = archive.read(name).decode("utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.split(",")
        if len(parts) < 6 or not parts[0].isdigit():
            continue
        opened = _epoch_ms(int(parts[0]))
        rows[opened] = [opened, float(parts[1]), float(parts[2]), float(parts[3]), float(parts[4]), float(parts[5])]


def _epoch_ms(value: int) -> int:
    """Binance kline open times are milliseconds, except newer files use microseconds."""
    if value > 10**14:
        return value // 1000
    if value < 10**11:
        return value * 1000
    return value


def _monthly_url(symbol: str, interval: str, day: date) -> str:
    stamp = f"{day.year}-{day.month:02d}"
    return f"https://data.binance.vision/data/spot/monthly/klines/{symbol}/{interval}/{symbol}-{interval}-{stamp}.zip"


def _daily_url(symbol: str, interval: str, day: date) -> str:
    stamp = day.isoformat()
    return f"https://data.binance.vision/data/spot/daily/klines/{symbol}/{interval}/{symbol}-{interval}-{stamp}.zip"


def _frame(rows: list[list[float]]):
    import pandas as pd

    frame = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    frame["date"] = pd.to_datetime(frame["date"], unit="ms", utc=True)
    return frame.drop_duplicates("date").sort_values("date").reset_index(drop=True)


def _store_crypto(pair: str, timeframe: str, frame) -> None:
    from freqtrade.data.history import get_datahandler
    from freqtrade.enums import CandleType

    handler = get_datahandler(BINANCE, "feather")
    stored = frame.copy()
    handler.ohlcv_store(pair, timeframe, data=stored, candle_type=CandleType.SPOT)


def _yahoo_15m(ticker: str, ist) -> list[dict]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=15m&range=60d&includePrePost=false&events=div%2Csplits"
    payload = json.loads(_get(url))
    result = (payload.get("chart") or {}).get("result") or []
    if not result:
        return []
    chart = result[0]
    stamps = chart.get("timestamp") or []
    quote = (chart.get("indicators") or {}).get("quote") or [{}]
    quote = quote[0]
    candles = []
    for index, stamp in enumerate(stamps):
        moment = datetime.fromtimestamp(int(stamp), tz=ist)
        if moment.weekday() >= 5:
            continue
        minutes = moment.hour * 60 + moment.minute
        if minutes < 9 * 60 + 15 or minutes > 15 * 60 + 15:
            continue
        close = (quote.get("close") or [None])[index]
        if close is None:
            continue
        candles.append(
            {
                "time": moment.isoformat(),
                "open": float((quote.get("open") or [close])[index] or close),
                "high": float((quote.get("high") or [close])[index] or close),
                "low": float((quote.get("low") or [close])[index] or close),
                "close": float(close),
                "volume": float((quote.get("volume") or [0])[index] or 0),
            }
        )
    return candles


def _download_upstox() -> list[str] | None:
    import os

    from trademate.stocks.calendar import IST
    from trademate.stocks.config import load_config
    from trademate.stocks.instruments import InstrumentBook
    from trademate.stocks.tokens import resolve_token
    from trademate.stocks.upstox import UpstoxClient

    config = load_config(ROOT / "config" / "config.stocks.paper.json", os.environ)
    token = resolve_token(os.environ, oauth_file=ROOT / config.token_file)
    if token is None:
        return None
    client = UpstoxClient(token.access_token)
    book = InstrumentBook.load(ROOT / config.instruments_file)
    today = datetime.now(IST).date()
    start = date(2024, 1, 1)
    notes = [f"Using the Upstox token from {token.source}. Pulling 15m history in monthly chunks from {start.isoformat()}."]
    for symbol in STOCK_SYMBOLS:
        try:
            key = book.key(symbol)
        except KeyError as exc:
            notes.append(str(exc))
            continue
        rows: list = []
        cursor = start
        while cursor <= today:
            chunk_end = min(_month_end(cursor), today)
            try:
                rows.extend(
                    client.historical_candles(key, "minutes", "15", chunk_end.isoformat(), cursor.isoformat())
                )
            except Exception as exc:
                notes.append(f"{symbol} {cursor.isoformat()} failed: {exc}")
                break
            cursor = chunk_end + timedelta(days=1)
            time.sleep(0.2)
        candles = _upstox_rows(rows, IST)
        (STOCKS / f"{symbol}.json").write_text(json.dumps(candles, indent=2) + "\n", encoding="utf-8")
        notes.append(f"{symbol}: {len(candles)} Upstox 15m candles")
    return notes


def _upstox_rows(rows: list, ist) -> list[dict]:
    from trademate.stocks.market import parse_candles

    candles = []
    for candle in parse_candles(rows):
        moment = candle.time.astimezone(ist)
        minutes = moment.hour * 60 + moment.minute
        if moment.weekday() >= 5 or minutes < 9 * 60 + 15 or minutes > 15 * 60 + 15:
            continue
        candles.append(
            {
                "time": moment.isoformat(),
                "open": candle.open,
                "high": candle.high,
                "low": candle.low,
                "close": candle.close,
                "volume": candle.volume,
            }
        )
    candles.sort(key=lambda item: item["time"])
    unique = {}
    for candle in candles:
        unique[candle["time"]] = candle
    return [unique[key] for key in sorted(unique)]


def _month_end(day: date) -> date:
    nxt = date(day.year + (1 if day.month == 12 else 0), 1 if day.month == 12 else day.month + 1, 1)
    return nxt - timedelta(days=1)


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def _load_backtest_payload(directory: Path) -> dict:
    zips = sorted(directory.glob("*.zip"))
    jsons = sorted(directory.glob("*.json"))
    if zips:
        with zipfile.ZipFile(zips[-1]) as archive:
            name = next(item for item in archive.namelist() if item.endswith(".json") and "config" not in item)
            return json.loads(archive.read(name))
    for path in jsons:
        if path.name == "summary.json":
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            return payload
    last = _last_zip(ROOT / "user_data" / "backtest_results")
    if last is not None:
        with zipfile.ZipFile(last) as archive:
            name = next(item for item in archive.namelist() if item.endswith(".json") and "config" not in item)
            return json.loads(archive.read(name))
    raise SystemExit(f"No backtest JSON in {directory}")


def _last_zip(directory: Path) -> Path | None:
    found = sorted(directory.glob("backtest-result-*.zip"))
    return found[-1] if found else None


def _strategy_blob(payload: dict, strategy: str) -> dict:
    if "strategy" in payload and isinstance(payload["strategy"], dict):
        blob = payload["strategy"].get(strategy)
        if isinstance(blob, dict):
            return blob
    if strategy in payload and isinstance(payload[strategy], dict):
        return payload[strategy]
    raise SystemExit(f"Could not find {strategy} in the backtest result. Keys: {list(payload)[:12]}")


def _timerange_days(timerange: str) -> float:
    start_text, _, end_text = timerange.partition("-")
    start = datetime.strptime(start_text, "%Y%m%d")
    end = datetime.strptime(end_text, "%Y%m%d")
    return max((end - start).days, 1)


if __name__ == "__main__":
    raise SystemExit(main())
