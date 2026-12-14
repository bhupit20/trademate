"""``trademate-cli stocks`` commands."""

from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path

from . import STATIC_IP_MESSAGE
from .auth import login
from .logsetup import configure_stock_logging
from .backtest import load_candle_book, load_candle_file, performance, run_backtest, run_portfolio_backtest
from .config import load_config
from .instruments import NSE_MASTER_URL, InstrumentBook, parse_master
from .runtime import build_engine, check_live, ensure_api_login
from .server import serve
from .service import StockService
from .upstox import CLOUDFLARE_MESSAGE, is_cloudflare_block, urllib_transport


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="trademate-cli stocks", description="TradeMate NSE/BSE cash engine")
    sub = parser.add_subparsers(dest="command", required=True)

    login_cmd = sub.add_parser("login", help="Capture a daily Upstox OAuth token on localhost")
    login_cmd.add_argument("--token-file", default="config/upstox_token.json")
    login_cmd.add_argument("--redirect-uri", default=os.environ.get("UPSTOX_REDIRECT_URI", "http://127.0.0.1:8082/callback"))

    paper = sub.add_parser("paper", help="Run the paper engine (default)")
    live = sub.add_parser("live", help="Run live orders after preflight")
    for cmd in (paper, live):
        cmd.add_argument("--config", default="config/config.stocks.paper.json")

    backtest = sub.add_parser("backtest", help="Run a stock strategy on one or more symbols")
    backtest.add_argument("--config", default="config/config.stocks.paper.json")
    backtest.add_argument(
        "--strategy",
        default="",
        help="TradeMateStockTrend, TradeMateStockTrendV2, TradeMateStockDonchian, TradeMateStockRange, or TradeMateStockMomentum",
    )
    backtest.add_argument("--symbol", action="append", default=[], help="Repeat or pass a comma-separated list")
    backtest.add_argument("--all", action="store_true", help="Backtest the whole watchlist as one portfolio")
    backtest.add_argument("--candles", default="", help="JSON file of candles for one symbol, or a multi-symbol object")
    backtest.add_argument("--candles-dir", default="", help="Directory of SYMBOL.json files, one book")

    instruments = sub.add_parser("instruments", help="Resolve a symbol or refresh the NSE master")
    instruments.add_argument("--symbol", default="")
    instruments.add_argument("--download", action="store_true")
    instruments.add_argument("--out", default="config/instruments.nse.json")

    args = parser.parse_args(argv)
    if args.command == "login":
        return _login(args)
    if args.command == "paper":
        return _run(args, live=False)
    if args.command == "live":
        return _run(args, live=True)
    if args.command == "backtest":
        return _backtest(args)
    if args.command == "instruments":
        return _instruments(args)
    return 2


def _login(args: argparse.Namespace) -> int:
    key = os.environ.get("UPSTOX_API_KEY", "").strip()
    secret = os.environ.get("UPSTOX_API_SECRET", "").strip()
    try:
        login(
            client_id=key,
            client_secret=secret,
            redirect_uri=args.redirect_uri,
            token_file=Path(args.token_file),
            opener=webbrowser.open,
        )
    except Exception as exc:
        print(f"TradeMate stocks login: {exc}", file=sys.stderr)
        return 1
    print("Paper mode can use this token for market data.")
    print("Live orders need a normal daily token from the static IP registered on the Upstox app.")
    print(f"If account calls return UDAPI1221: {STATIC_IP_MESSAGE}")
    return 0


def _run(args: argparse.Namespace, *, live: bool) -> int:
    log_path = configure_stock_logging()
    print(f"Stock engine log: {log_path}", flush=True)
    config = load_config(args.config, os.environ)
    config.dry_run = not live
    if live:
        report = check_live(config, dict(os.environ))
        for warning in report.warnings:
            print(f"TradeMate stocks preflight warning: {warning}", file=sys.stderr)
        if not report.ok:
            for error in report.errors:
                print(f"TradeMate stocks preflight: {error}", file=sys.stderr)
            return 2
        print("TradeMate stocks preflight passed.")
        engine = build_engine(config, environ=dict(os.environ), probe=False, live_report=report)
    else:
        ensure_api_login(config, Path("config/stocks-api-login.txt"))
        engine = build_engine(config, environ=dict(os.environ), probe=True)
        print(f"Stock API login is in config/stocks-api-login.txt (mode 600). User {config.api.username}.")
        if engine.account_message:
            print(engine.account_message, file=sys.stderr)
            print("Paper mode keeps running on market data only.", file=sys.stderr)
        elif not engine.token_source:
            print("No Upstox token loaded. Prices stay blank until you log in or set UPSTOX_ACCESS_TOKEN.")
        else:
            print(f"Using the Upstox token from {engine.token_source}. Paper mode does not call account APIs.")
    service = StockService(engine, config.api.username, config.api.password, config.api.jwt_secret_key)
    from trademate.bridge import maybe_start

    maybe_start()
    serve(engine, service, config.api.listen_ip, config.api.listen_port)
    return 0


def _symbols(args: argparse.Namespace, config) -> list[str]:
    if args.all:
        return list(config.watchlist)
    found: list[str] = []
    for item in args.symbol or []:
        found.extend(part.strip().upper() for part in item.split(",") if part.strip())
    return found or ["RELIANCE"]


def _backtest(args: argparse.Namespace) -> int:
    config = load_config(args.config, os.environ)
    if args.strategy:
        config.strategy = args.strategy
    symbols = _symbols(args, config)
    book: dict = {}
    if args.candles_dir or (args.candles and len(symbols) > 1):
        loaded = load_candle_book(Path(args.candles_dir or args.candles))
        missing = [symbol for symbol in symbols if symbol not in loaded]
        if missing:
            print(f"Missing candles for {', '.join(missing)}.", file=sys.stderr)
            return 2
        book = {symbol: loaded[symbol] for symbol in symbols}
    elif args.candles:
        book = {symbols[0]: load_candle_file(Path(args.candles))}
    else:
        from .tokens import resolve_token
        from .upstox import UpstoxClient
        from .market import UpstoxMarket

        token = resolve_token(os.environ, oauth_file=Path(config.token_file))
        if token is None:
            print("Pass --candles or configure an Upstox token to download history.", file=sys.stderr)
            return 2
        market = UpstoxMarket(UpstoxClient(token.access_token), InstrumentBook.load(config.instruments_file))
        for symbol in symbols:
            book[symbol] = market.candles(symbol, config.timeframe, 400)
    if len(book) == 1:
        symbol, candles = next(iter(book.items()))
        result = run_backtest(candles, config, symbol)
    else:
        result = run_portfolio_backtest(book, config)
    _print_backtest(config, result)
    return 0


def _print_backtest(config, result) -> None:
    summary = performance(result)
    print(f"{config.strategy} on {result.symbol} ({config.product})")
    print(f"Trades: {summary['trades']}  ({summary['trades_per_month']:.2f} per month)")
    print(f"Win rate: {summary['win_rate'] * 100:.1f}%")
    print(f"Profit: {summary['profit_pct']:.2f}%")
    print(f"Max drawdown: {summary['max_drawdown_pct']:.2f}%")
    factor = summary["profit_factor"]
    factor_text = "inf" if factor == float("inf") else f"{factor:.2f}"
    print(f"Profit factor: {factor_text}")
    print(f"PnL: {result.pnl:.2f} INR")
    print(f"Ending equity: {result.ending_equity:.2f} INR")
    for trade in result.trades[-10:]:
        print(f"  {trade.symbol:12} {trade.reason:16} qty {trade.quantity:6}  {trade.entry:.2f} -> {trade.exit:.2f}  {trade.profit:.2f}")


def _instruments(args: argparse.Namespace) -> int:
    book = InstrumentBook.load(args.out)
    if args.download:
        status, raw = urllib_transport("GET", NSE_MASTER_URL, {"Accept": "application/json"}, None, 60)
        text = raw.decode("utf-8", errors="replace")
        if is_cloudflare_block(status, text):
            print(CLOUDFLARE_MESSAGE, file=sys.stderr)
            return 1
        if status >= 400:
            print(f"Could not download the instrument master (HTTP {status}).", file=sys.stderr)
            return 1
        parsed = parse_master(raw)
        book.map.update(parsed)
        Path(args.out).write_text(
            __import__("json").dumps(book.map, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"Wrote {len(book.map)} symbols to {args.out}")
    if args.symbol:
        try:
            print(f"{args.symbol.upper()} {book.key(args.symbol)}")
        except KeyError as exc:
            print(str(exc), file=sys.stderr)
            return 1
    elif not args.download:
        print("Pass --symbol RELIANCE or --download.")
        return 2
    return 0
