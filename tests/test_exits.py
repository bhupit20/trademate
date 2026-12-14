"""Exit rules tighten a stop and only reduce a position."""

from datetime import datetime, timedelta, timezone

from trademate.exits import advanced_stop, band_levels, long_levels, partial_shares, partial_stake
from trademate.risk_engine import RiskConfig
from trademate.stocks.backtest import performance, run_backtest
from trademate.stocks.config import load_config
from trademate.stocks.ledger import PaperLedger
from trademate.stocks.strategy import Candle, TrendStrategy

UTC = datetime(2026, 6, 1, tzinfo=timezone.utc)


def test_long_levels_clear_one_to_three_and_reject_a_wide_stop():
    risk = RiskConfig()
    levels = long_levels(risk, 100.0, 1.0, 2.5, 4.0, 0.10)
    assert levels is not None
    stop, target = levels
    assert 0 < stop < 100 < target
    assert (100 - stop) / 100 <= 0.10
    loss = risk.loss_per_unit(100, stop)
    reward = risk.reward_per_unit(100, target)
    assert reward / loss >= 3
    assert long_levels(risk, 100.0, 20.0, 2.5, 4.0, 0.10) is None
    assert long_levels(risk, 100.0, float("nan"), 2.5, 4.0, 0.10) is None


def test_band_levels_skip_a_target_that_is_too_close():
    risk = RiskConfig()
    wide = band_levels(risk, 100.0, 1.0, 108.0, 1.0, 0.10)
    assert wide is not None
    assert wide[1] == 108.0
    assert band_levels(risk, 100.0, 2.0, 103.0, 1.0, 0.10) is None
    assert band_levels(risk, 100.0, 1.0, 99.0, 1.0, 0.10) is None


def test_advanced_stop_never_moves_down_and_waits_for_the_trigger():
    original = advanced_stop(
        entry=100,
        initial_stop=95,
        current_stop=95,
        peak=100,
        price=104,
        atr=1,
        break_even_r=1.0,
        trail_atr=3.0,
        trail_start_r=1.0,
        fee_rate=0.001,
        slippage=0.0005,
    )
    assert original == 95
    armed = advanced_stop(
        entry=100,
        initial_stop=95,
        current_stop=95,
        peak=106,
        price=106,
        atr=1,
        break_even_r=1.0,
        trail_atr=3.0,
        trail_start_r=1.0,
        fee_rate=0.001,
        slippage=0.0005,
    )
    assert armed > 95
    held = advanced_stop(
        entry=100,
        initial_stop=95,
        current_stop=armed,
        peak=104,
        price=104,
        atr=1,
        break_even_r=1.0,
        trail_atr=3.0,
        trail_start_r=1.0,
        fee_rate=0.001,
        slippage=0.0005,
    )
    assert held == armed


def test_partials_reduce_once_and_never_add():
    assert partial_shares(10, 100, 95, 109, 2.0, 0.5, False) == 0
    assert partial_shares(10, 100, 95, 110, 2.0, 0.5, False) == 5
    assert partial_shares(10, 100, 95, 120, 2.0, 0.5, True) == 0
    assert partial_shares(1, 100, 95, 120, 2.0, 0.5, False) == 0
    assert partial_stake(100, 100, 95, 109, 2.0, 0.5, False) == 0
    reduction = partial_stake(100, 100, 95, 110, 2.0, 0.5, False)
    assert reduction < 0
    assert partial_stake(100, 100, 95, 120, 2.0, 0.5, True) == 0


def test_placeholder_backtest_does_not_grow_new_exit_reasons():
    start = datetime(2026, 1, 1, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    plan = [100.0] * 25 + [97.0] * 8 + [103 + i * 0.4 for i in range(15)]
    candles = [Candle(start + timedelta(days=i), price, price + 0.4, price - 0.4, price, 1_000) for i, price in enumerate(plan)]
    config = load_config("config/config.stocks.paper.json")
    result = run_backtest(candles, config, "RELIANCE", TrendStrategy())
    assert result.trades
    assert {trade.reason for trade in result.trades} <= {"stop", "target", "end_of_data", "mis_square_off"}
    summary = performance(result)
    assert summary["fees"] == sum(trade.costs for trade in result.trades)
    assert summary["fees"] > 0


def test_reduce_symbol_keeps_a_runner_and_the_cash(tmp_path):
    ledger = PaperLedger(100_000, load_config("config/config.stocks.paper.json").costs, 0.0, tmp_path / "ledger.json")
    from trademate.stocks.ledger import OrderRequest

    ledger.submit(
        OrderRequest(symbol="RELIANCE", side="BUY", product="MIS", order_type="MARKET", quantity=10, stop=95, target=120),
        "regular",
        UTC,
        100,
    )
    closed = ledger.reduce_symbol("RELIANCE", 4, 110, UTC, "partial")
    assert closed is not None
    assert closed.quantity == 4
    assert ledger.positions["RELIANCE"].quantity == 6
    assert ledger.reduce_symbol("RELIANCE", 6, 110, UTC, "partial") is None
    assert ledger.cash < 100_000
