"""Risk compliance for TradeMateTrendV2 and TradeMateStockTrendV2.

These tests do not loosen the shared limits: 50% deployed, 2% daily, 4% weekly,
0.5% per trade, 1:3 after costs, three positions, 10% maximum stop.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from trademate.risk_engine import RiskConfig, RiskEngine
from trademate.stocks.backtest import performance, run_backtest, run_portfolio_backtest
from trademate.stocks.config import load_config
from trademate.stocks.costs import CostConfig
from trademate.stocks.service import StockService
from trademate.stocks.strategy import Candle, TrendStrategy, ema
from trademate.stocks.strategy_v2 import (
    CHARGE_MULTIPLE,
    TrendStrategyV2,
    move_beats_charges,
    session_vwap,
)
from tests.test_stocks import MORNING, FixedStrategy, make_engine

ROOT = Path(__file__).resolve().parents[1]
UTC = datetime(2026, 6, 1, tzinfo=__import__("datetime").timezone.utc)


def _numeric_stop_floor(cfg: RiskConfig, entry: float, multiple: float) -> float:
    lo, hi = 0.0, entry * 0.5
    for _ in range(50):
        mid = (lo + hi) / 2
        reward = cfg.reward_per_unit(entry, entry + multiple * mid)
        loss = cfg.loss_per_unit(entry, entry - mid)
        if loss > 0 and reward / loss >= cfg.min_reward_risk:
            hi = mid
        else:
            lo = mid
    return hi


def test_minimum_stop_distance_matches_the_risk_engine():
    cfg = RiskConfig()
    entry = 100.0
    multiple = 4.0
    distance = cfg.minimum_stop_distance(entry, multiple)
    assert distance == pytest.approx(_numeric_stop_floor(cfg, entry, multiple), rel=1e-6)
    engine = RiskEngine(cfg, 10_000, UTC)
    allowed = engine.evaluate_entry("BTC/USDT", entry, entry - distance, entry + multiple * distance, {})
    assert allowed.allowed
    assert allowed.reward_risk >= cfg.min_reward_risk
    tighter = distance * 0.97
    rejected = engine.evaluate_entry("BTC/USDT", entry, entry - tighter, entry + multiple * tighter, {})
    assert not rejected.allowed
    assert cfg.minimum_stop_distance(entry, cfg.min_reward_risk) == float("inf")


def test_published_risk_limits_are_unchanged():
    expected = {
        "max_deployed_pct": 0.5,
        "max_daily_loss_pct": 0.02,
        "max_weekly_loss_pct": 0.04,
        "risk_per_trade_pct": 0.005,
        "min_reward_risk": 3.0,
        "max_open_positions": 3,
        "max_asset_exposure_pct": 0.2,
    }
    paths = [
        ROOT / "config" / "config.dry-run.json",
        ROOT / "config" / "config.live.example.json",
        ROOT / "config" / "config.stocks.paper.json",
        ROOT / "config" / "config.stocks.live.example.json",
    ]
    for path in paths:
        risk = json.loads(path.read_text(encoding="utf-8"))["trademate_risk"]
        for key, value in expected.items():
            assert risk[key] == value, path.name
    paper = json.loads((ROOT / "config" / "config.stocks.paper.json").read_text(encoding="utf-8"))
    assert paper["strategy"] == "TradeMateStockTrend"
    assert paper["dry_run"] is True
    assert paper["force_entry_enable"] is False
    assert paper["initial_state"] == "running"
    live = json.loads((ROOT / "config" / "config.stocks.live.example.json").read_text(encoding="utf-8"))
    assert live["strategy"] == "TradeMateStockTrend"
    assert live["force_entry_enable"] is False
    assert live["initial_state"] == "stopped"
    dry = json.loads((ROOT / "config" / "config.dry-run.json").read_text(encoding="utf-8"))
    assert dry["dry_run"] is True
    assert dry["force_entry_enable"] is False
    assert dry["initial_state"] == "running"
    crypto_live = json.loads((ROOT / "config" / "config.live.example.json").read_text(encoding="utf-8"))
    assert crypto_live["initial_state"] == "stopped"
    assert crypto_live["dry_run"] is False


def test_string_true_does_not_enable_live_force_entry(tmp_path):
    raw = json.loads((ROOT / "config" / "config.stocks.paper.json").read_text(encoding="utf-8"))
    raw["force_entry_enable"] = "true"
    path = tmp_path / "stocks.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert load_config(path).force_entry_enable is False


def test_v2_levels_pass_the_risk_engine_and_reject_a_wide_stop():
    pytest.importorskip("freqtrade")
    from user_data.strategies.trademate_trend_v2 import TradeMateTrendV2

    strategy = TradeMateTrendV2({"stake_currency": "USDT", "timeframe": "4h"})
    assert strategy.stoploss == -0.10
    assert strategy.can_short is False
    assert strategy.max_stop_pct == 0.10
    assert strategy.risk_config.max_daily_loss_pct == 0.02
    assert strategy.risk_config.min_reward_risk == 3.0
    assert strategy.risk_config.risk_per_trade_pct == 0.005
    assert strategy.risk_config.max_deployed_pct == 0.5

    tight = strategy.entry_levels("BTC/USDT", 100.0, _atr_frame(0.1))
    assert tight is not None
    stop, target = tight
    assert 0 < stop < 100 < target
    assert (100 - stop) / 100 <= 0.10
    engine = RiskEngine(strategy.risk_config, 10_000, UTC)
    decision = engine.evaluate_entry("BTC/USDT", 100.0, stop, target, {})
    assert decision.allowed
    assert decision.reward_risk >= 3
    assert strategy.entry_levels("BTC/USDT", 100.0, _atr_frame(10)) is None
    assert strategy.entry_levels("BTC/USDT", 100.0, _atr_frame(float("nan"))) is None


def test_v2_entry_requires_regime_trend_and_a_pullback():
    pytest.importorskip("freqtrade")
    from user_data.strategies.trademate_trend_v2 import TradeMateTrendV2

    strategy = TradeMateTrendV2({"stake_currency": "USDT", "timeframe": "4h"})
    frame = _signal_frame()
    entered = strategy.populate_entry_trend(frame.copy(), {})
    assert entered["enter_long"].iloc[-1] == 1

    chopped = frame.copy()
    chopped["adx"] = 10
    assert strategy.populate_entry_trend(chopped, {}).get("enter_long", _blank(chopped)).iloc[-1] != 1

    bear = frame.copy()
    bear["regime_ok_1d"] = False
    assert strategy.populate_entry_trend(bear, {}).get("enter_long", _blank(bear)).iloc[-1] != 1

    below = frame.copy()
    below["close"] = [90, 90, 90]
    assert strategy.populate_entry_trend(below, {}).get("enter_long", _blank(below)).iloc[-1] != 1

    exited = strategy.populate_exit_trend(bear, {})
    assert exited["exit_long"].iloc[-1] == 1


def test_v2_indicators_use_the_previous_daily_candle_only():
    pytest.importorskip("freqtrade")
    import pandas as pd

    from user_data.strategies.trademate_trend_v2 import TradeMateTrendV2

    strategy = TradeMateTrendV2({"stake_currency": "USDT", "timeframe": "4h"})
    strategy.daily_ema = 1
    strategy.daily_slope_bars = 1
    four_hour = pd.DataFrame(
        {
            "date": pd.date_range("2024-01-01", periods=12, freq="4h", tz="UTC"),
            "open": [100.0] * 12,
            "high": [101.0] * 12,
            "low": [99.0] * 12,
            "close": [100.0] * 12,
            "volume": [10.0] * 12,
        }
    )
    daily = pd.DataFrame(
        {
            "date": pd.to_datetime(["2024-01-01", "2024-01-02"], utc=True),
            "open": [100.0, 100.0],
            "high": [110.0, 110.0],
            "low": [90.0, 90.0],
            "close": [100.0, 500.0],
            "volume": [10.0, 10.0],
        }
    )

    class Stub:
        def get_pair_dataframe(self, pair, timeframe):
            del pair, timeframe
            return daily

        def current_whitelist(self):
            return ["BTC/USDT"]

    strategy.dp = Stub()
    merged = strategy.populate_indicators(four_hour, {"pair": "BTC/USDT"})
    assert "regime_ok_1d" in merged.columns
    first_day = merged[merged["date"] < "2024-01-02"]
    if "close_1d" in merged.columns and len(first_day):
        assert (first_day["close_1d"].fillna(0) < 200).all()


def _atr_frame(atr: float):
    import pandas as pd

    return pd.DataFrame({"atr": [atr]})


def _signal_frame():
    import pandas as pd

    return pd.DataFrame(
        {
            "close": [100.0, 101.0, 102.0],
            "ema_pullback": [100.0, 102.0, 101.0],
            "ema_trend": [90.0, 90.0, 90.0],
            "adx": [25.0, 25.0, 25.0],
            "plus_di": [30.0, 30.0, 30.0],
            "minus_di": [10.0, 10.0, 10.0],
            "atr": [2.0, 2.0, 2.0],
            "volume": [1.0, 1.0, 1.0],
            "regime_ok_1d": [True, True, True],
            "breakout_high": [99.0, 99.0, 99.0],
        }
    )


def _blank(frame):
    import pandas as pd

    return pd.Series([0, 0, 0])


def test_stock_v2_skips_the_open_and_the_square_off():
    strategy = TrendStrategyV2()
    opening = _flat_day(datetime(2026, 12, 9, 9, 15, tzinfo=_ist()))
    assert strategy.proposal("RELIANCE", opening, opening[-1].close, now=opening[-1].time) is None
    late = _flat_day(datetime(2026, 12, 9, 15, 0, tzinfo=_ist()))
    assert strategy.proposal("RELIANCE", late, late[-1].close, now=late[-1].time) is None


def test_stock_v2_setup_clears_risk_volume_vwap_and_charges():
    candles = _trending_book()
    strategy = TrendStrategyV2(equity=100_000)
    fast = ema([candle.close for candle in candles], strategy.fast)
    slow = ema([candle.close for candle in candles], strategy.slow)
    trend = ema([candle.close for candle in candles], strategy.trend)
    hits = [index for index in range(len(candles)) if strategy._setup(candles, index, fast, slow, trend)]
    assert hits, "fixture did not produce a confirmed setup"
    index = hits[0]
    window = candles[: index + 1]
    price = window[-1].close
    proposal = strategy.proposal("RELIANCE", window, price, now=window[-1].time)
    assert proposal is not None
    assert 0 < proposal.stop < price < proposal.target
    assert (price - proposal.stop) / price <= 0.10
    engine = RiskEngine(strategy.risk, 100_000, window[-1].time)
    decision = engine.evaluate_entry("RELIANCE/INR", price, proposal.stop, proposal.target, {})
    assert decision.allowed, decision.reasons
    assert decision.reward_risk >= 3
    vwap = session_vwap(window, len(window) - 1)
    assert vwap is not None and price > vwap
    quiet = list(window)
    last = quiet[-1]
    quiet[-1] = Candle(last.time, last.open, last.high, last.low, last.close, volume=1)
    assert strategy.proposal("RELIANCE", quiet, price, now=last.time) is None
    costs = CostConfig()
    assert move_beats_charges(
        price=100, target=100.05, quantity=1, costs=costs, product="MIS", multiple=CHARGE_MULTIPLE
    ) is False
    assert move_beats_charges(
        price=2500, target=2700, quantity=8, costs=costs, product="MIS", multiple=CHARGE_MULTIPLE
    ) is True


def test_portfolio_matches_one_symbol_and_caps_open_positions():
    start = datetime(2026, 1, 1, tzinfo=_ist())
    plan = [100.0] * 25 + [97.0] * 8 + [103 + i * 0.4 for i in range(15)]
    candles = [
        Candle(start + timedelta(days=i), price, price + 0.4, price - 0.4, price, 1_000)
        for i, price in enumerate(plan)
    ]
    config = load_config(ROOT / "config" / "config.stocks.paper.json")
    single = run_backtest(candles, config, "RELIANCE", TrendStrategy())
    booked = run_portfolio_backtest({"RELIANCE": candles}, config, TrendStrategy())
    assert len(booked.trades) == len(single.trades)
    assert booked.ending_equity == pytest.approx(single.ending_equity)
    assert single.trades
    summary = performance(single)
    assert summary["trades"] == len(single.trades)
    assert summary["max_drawdown_pct"] >= 0

    morning = datetime(2026, 12, 9, 10, 0, tzinfo=_ist())
    book = {}
    for offset, symbol in enumerate(["RELIANCE", "TCS", "HDFCBANK", "INFY"]):
        price = 100 + offset
        book[symbol] = [
            Candle(morning + timedelta(minutes=15 * i), price, price + 0.4, price - 0.4, price, 1_000)
            for i in range(8)
        ]
    config.watchlist = tuple(book)
    capped = run_portfolio_backtest(book, config, FixedStrategy())
    assert len(capped.trades) == 3
    assert _peak_open(capped.trades) <= 3


def test_force_entry_is_paper_only_until_the_flag_and_still_risk_checked(tmp_path):
    engine = make_engine(tmp_path)
    assert engine.force_entry("TCS", MORNING) == "TCS is not on the watchlist."
    assert engine.force_entry("RELIANCE", MORNING) is None
    assert len(engine.account.positions_list()) == 1
    assert engine.account.positions_list()[0].stop < engine.account.positions_list()[0].entry

    blocked = make_engine(tmp_path / "poor")
    message = blocked.force_entry("RELIANCE", MORNING, stop=2490, target=2510)
    assert message and "reward/risk" in message
    assert blocked.account.positions_list() == []

    halted = make_engine(tmp_path / "halted")
    halted.risk.update_equity(halted.risk.day_start_equity * 0.97, MORNING)
    assert halted.force_entry("RELIANCE", MORNING) == halted.risk.halt_reason
    assert halted.account.positions_list() == []

    live = make_engine(tmp_path / "live")
    live.config.dry_run = False
    refused = live.force_entry("RELIANCE", MORNING)
    assert refused is not None and refused.startswith("Force entry is refused in live")
    assert live.account.positions_list() == []
    live.config.force_entry_enable = True
    assert live.force_entry("RELIANCE", MORNING) is None
    assert live.account.positions_list()

    service = StockService(
        make_engine(tmp_path / "api"),
        "trademate",
        "secretsecret",
        "jwt-secret-value",
        clock=lambda: MORNING,
    )
    token = _login(service)
    status, body = service.handle(
        "POST",
        "/api/v1/forceenter",
        {"Authorization": f"Bearer {token}"},
        json.dumps({"pair": "RELIANCE/INR", "side": "long"}).encode(),
    )
    assert status == 200
    assert body["pair"] == "RELIANCE/INR"
    assert body["quantity"] >= 1
    status, body = service.handle(
        "POST",
        "/api/v1/forceenter",
        {"Authorization": f"Bearer {token}"},
        json.dumps({"pair": "RELIANCE/INR", "side": "short"}).encode(),
    )
    assert status == 400
    live_service = StockService(
        live,
        "trademate",
        "secretsecret",
        "jwt-secret-value",
        clock=lambda: MORNING,
    )
    live.config.force_entry_enable = False
    status, body = live_service.handle(
        "POST",
        "/api/v1/forceenter",
        {"Authorization": f"Bearer {_login(live_service)}"},
        json.dumps({"pair": "RELIANCE/INR"}).encode(),
    )
    assert status == 403


def _login(service: StockService) -> str:
    import base64

    raw = base64.b64encode(b"trademate:secretsecret").decode()
    status, body = service.handle("POST", "/api/v1/token/login", {"Authorization": f"Basic {raw}"}, b"")
    assert status == 200
    return body["access_token"]


def _ist():
    from trademate.stocks.calendar import IST

    return IST


def _flat_day(moment: datetime) -> list[Candle]:
    candles = []
    cursor = moment - timedelta(minutes=15 * 80)
    price = 100.0
    while cursor <= moment:
        candles.append(Candle(cursor, price, price + 0.2, price - 0.2, price, 1_000))
        cursor += timedelta(minutes=15)
        price += 0.01
    return candles


def _trending_book() -> list[Candle]:
    """Several sessions, a dip, then a volume-backed cross back above VWAP."""
    times = _session_times(datetime(2026, 12, 1, tzinfo=_ist()), days=6)
    prices = [100.0] * (len(times) - 30)
    dip = [100 - step * 0.35 for step in range(1, 16)]
    rally = [dip[-1] + step * 0.45 for step in range(1, 16)]
    prices.extend(dip)
    prices.extend(rally)
    prices = prices[: len(times)]
    if len(prices) < len(times):
        prices.extend([prices[-1]] * (len(times) - len(prices)))
    candles = []
    for index, (moment, price) in enumerate(zip(times, prices)):
        volume = 8_000 if index >= len(times) - 18 else 1_000
        candles.append(Candle(moment, price - 0.15, price + 0.4, price - 0.45, price, volume))
    return candles


def _session_times(start: datetime, days: int) -> list[datetime]:
    times = []
    day = start
    produced = 0
    while produced < days:
        if day.weekday() < 5:
            clock = day.replace(hour=9, minute=30, second=0, microsecond=0)
            end = day.replace(hour=15, minute=0, second=0, microsecond=0)
            while clock <= end:
                times.append(clock)
                clock += timedelta(minutes=15)
            produced += 1
        day += timedelta(days=1)
    return times


def _peak_open(trades) -> int:
    events = []
    for trade in trades:
        if trade.opened_at is None or trade.closed_at is None:
            continue
        events.append((trade.opened_at, 1))
        events.append((trade.closed_at, -1))
    events.sort(key=lambda item: (item[0], item[1]))
    open_positions = 0
    peak = 0
    for _, delta in events:
        open_positions += delta
        peak = max(peak, open_positions)
    return peak
