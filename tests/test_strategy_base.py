"""Tests for the Freqtrade integration, using stand-ins for wallet, data provider and trades.

A full backtest needs exchange market data, which is not reachable from every
environment, so these tests check the hook logic directly.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("freqtrade")

from freqtrade.enums import RunMode  # noqa: E402

import trademate.strategy_base as strategy_base  # noqa: E402
from user_data.strategies.trademate_trend import TradeMateTrend  # noqa: E402

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)


class FakeTrade:
    entry_side = "buy"

    def __init__(self, pair, stake_amount, open_rate):
        self.pair = pair
        self.stake_amount = stake_amount
        self.open_rate = open_rate
        self.amount = stake_amount / open_rate
        self.data = {}

    def calc_profit(self, rate):
        return (rate - self.open_rate) * self.amount

    def get_custom_data(self, key, default=None):
        return self.data.get(key, default)

    def set_custom_data(self, key, value):
        self.data[key] = value


def candles(n=400, seed=1):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.001, 0.01, n)))
    open_ = np.concatenate([[100], close[:-1]])
    high = np.maximum(open_, close) * 1.004
    low = np.minimum(open_, close) * 0.996
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC"),
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": np.full(n, 500.0),
        }
    )


@pytest.fixture
def bot(tmp_path, monkeypatch):
    config = {
        "stake_currency": "USDT",
        "timeframe": "4h",
        "user_data_dir": tmp_path,
        "runmode": RunMode.DRY_RUN,
        "trademate_risk": {"fee_rate": 0.0, "slippage_rate": 0.0},
    }
    strategy = TradeMateTrend(config)
    strategy.dp = SimpleNamespace(
        runmode=RunMode.DRY_RUN,
        get_analyzed_dataframe=lambda pair, tf: (strategy.populate_indicators(candles(), {}), NOW),
        ticker=lambda pair: {"last": 100.0},
    )
    strategy.wallets = SimpleNamespace(get_free=lambda currency: 10_000.0)
    strategy.open_trades = []
    monkeypatch.setattr(strategy_base.Trade, "get_open_trades", staticmethod(lambda: strategy.open_trades))
    return strategy


def start(bot, equity=10_000.0, when=NOW):
    bot.wallets = SimpleNamespace(get_free=lambda currency: equity)
    bot.bot_loop_start(when)


# ------------------------------------------------------------------ signals


def test_indicators_and_signals_are_produced():
    strategy = TradeMateTrend({"stake_currency": "USDT", "timeframe": "4h", "runmode": RunMode.BACKTEST})
    frame = strategy.populate_indicators(candles(), {})
    frame = strategy.populate_entry_trend(frame, {})
    frame = strategy.populate_exit_trend(frame, {})
    assert {"ema_trend", "atr", "breakout_high", "enter_long"} <= set(frame.columns)
    assert frame["enter_long"].fillna(0).sum() > 0


def test_entry_levels_surround_the_entry(bot):
    frame = bot.populate_indicators(candles(), {})
    stop, target = bot.entry_levels("BTC/USDT", 100.0, frame)
    assert 0 < stop < 100.0 < target
    assert (target - 100.0) == pytest.approx(3.6 * (100.0 - stop))


# --------------------------------------------------------------------- sizing


def test_stake_follows_the_risk_engine(bot):
    start(bot)
    stake = bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long")
    decision = bot._engine.evaluate_entry("BTC/USDT", 100.0, *bot._pending["BTC/USDT"], {})
    assert stake == pytest.approx(decision.notional)
    assert 0 < stake <= 2_000  # never above the 20% per-asset cap


def test_stake_never_exceeds_available_balance(bot):
    start(bot)
    assert bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 50.0, 1.0, None, "long") <= 50.0


def test_no_stake_before_the_engine_is_ready(bot):
    assert bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long") == 0.0


def test_open_pair_cannot_be_added_to(bot):
    start(bot)
    bot.open_trades = [FakeTrade("BTC/USDT", 500, 100.0)]
    assert bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long") == 0.0


# ------------------------------------------------------------- entry blocking


def test_entry_larger_than_approved_is_blocked(bot):
    start(bot)
    stake = bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long")
    assert bot.confirm_trade_entry("BTC/USDT", "limit", stake / 100.0, 100.0, "GTC", NOW, None, "long")
    # Freqtrade rounding the stake up to an exchange minimum must not slip through
    assert not bot.confirm_trade_entry("BTC/USDT", "limit", stake * 1.3 / 100.0, 100.0, "GTC", NOW, None, "long")


def test_entries_are_blocked_after_a_daily_halt(bot):
    start(bot)
    start(bot, equity=9_790.0, when=NOW + timedelta(hours=1))
    assert bot._engine.day_halted
    assert bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_000, 1.0, None, "long") == 0.0
    assert not bot.confirm_trade_entry("BTC/USDT", "limit", 1.0, 100.0, "GTC", NOW, None, "long")


def test_wide_stop_is_rejected(bot, monkeypatch):
    start(bot)
    monkeypatch.setattr(bot, "entry_levels", lambda pair, rate, frame: (85.0, 200.0))
    assert bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long") == 0.0


# --------------------------------------------------------- stops and exits


def filled_trade(bot):
    start(bot)
    bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long")
    trade = FakeTrade("BTC/USDT", 1_000, 100.0)
    bot.order_filled("BTC/USDT", trade, SimpleNamespace(ft_order_side="buy"), NOW)
    return trade


def test_levels_are_stored_on_the_first_entry_fill(bot):
    trade = filled_trade(bot)
    assert trade.data["stop"] < 100.0 < trade.data["target"]
    assert "BTC/USDT" not in bot._pending


def test_exit_fills_do_not_overwrite_levels(bot):
    trade = filled_trade(bot)
    stop = trade.data["stop"]
    bot.order_filled("BTC/USDT", trade, SimpleNamespace(ft_order_side="sell"), NOW)
    assert trade.data["stop"] == stop


def test_custom_stoploss_is_relative_to_current_rate(bot):
    trade = filled_trade(bot)
    stop = trade.data["stop"]
    relative = bot.custom_stoploss("BTC/USDT", trade, NOW, 100.0, 0.0, True)
    assert 100.0 * (1 - relative) == pytest.approx(stop)


def test_target_exit_and_halt_exit(bot):
    trade = filled_trade(bot)
    assert bot.custom_exit("BTC/USDT", trade, NOW, 100.0, 0.0) is None
    assert bot.custom_exit("BTC/USDT", trade, NOW, trade.data["target"] + 0.01, 0.1) == "target_hit"
    start(bot, equity=9_700.0, when=NOW + timedelta(hours=1))
    assert bot.custom_exit("BTC/USDT", trade, NOW, 100.0, 0.0) == "risk_halt"


# ---------------------------------------------------------------- persistence


def test_halt_survives_a_restart(bot, tmp_path):
    start(bot)
    start(bot, equity=9_700.0, when=NOW + timedelta(hours=1))
    assert bot.state_path.exists()
    fresh = TradeMateTrend(dict(bot.config))
    fresh.dp, fresh.wallets = bot.dp, SimpleNamespace(get_free=lambda currency: 9_700.0)
    fresh.open_trades = []
    fresh.bot_loop_start(NOW + timedelta(hours=2))
    assert fresh._engine.day_halted
    assert fresh._engine.day_start_equity == 10_000.0


def test_open_positions_count_at_market_value(bot):
    bot.open_trades = [FakeTrade("ETH/USDT", 1_000, 200.0)]  # worth 500 at a price of 100
    bot.wallets = SimpleNamespace(get_free=lambda currency: 9_000.0)
    assert bot._equity() == pytest.approx(9_500.0)


def test_live_entries_are_blocked_until_preflight_passes(bot, monkeypatch):
    from trademate.preflight import PreflightReport

    bot.config["dry_run"] = False
    bot.dp.runmode = RunMode.LIVE
    monkeypatch.setattr(
        strategy_base,
        "run_preflight",
        lambda *args, **kwargs: PreflightReport(False, ("confirm",), ()),
    )
    start(bot)
    assert bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long") == 0.0
    assert not bot.confirm_trade_entry("BTC/USDT", "limit", 1.0, 100.0, "GTC", NOW, None, "long")


def test_live_entries_proceed_when_preflight_passes(bot, monkeypatch):
    from trademate.preflight import PreflightReport

    bot.config["dry_run"] = False
    bot.dp.runmode = RunMode.LIVE
    monkeypatch.setattr(
        strategy_base,
        "run_preflight",
        lambda *args, **kwargs: PreflightReport(True, (), ()),
    )
    start(bot)
    stake = bot.custom_stake_amount("BTC/USDT", NOW, 100.0, 5_000, 10, 9_900, 1.0, None, "long")
    assert stake > 0
