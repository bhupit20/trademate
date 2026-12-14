"""Candidates stay inside the risk limits and do not add to a position."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta, timezone

import pytest

from trademate.risk_engine import RiskConfig, RiskEngine
from trademate.stocks.backtest import run_backtest
from trademate.stocks.config import load_config
from trademate.stocks.strategy import Candle, load_strategy
from trademate.stocks.strategy_candidates import StockDonchian, StockMomentum, StockRange, session_allows

ROOT_CONFIG = "config/config.stocks.paper.json"
UTC = datetime(2026, 6, 1, tzinfo=timezone.utc)


def test_download_script_erases_into_the_binance_directory():
    from pathlib import Path

    script = Path(__file__).resolve().parents[1] / "scripts" / "download-crypto.sh"
    text = script.read_text(encoding="utf-8")
    assert "--erase" in text
    assert "user_data/data/binance" in text
    assert "--timerange 20210101-" in text


def test_erase_data_files_removes_only_files(tmp_path):
    module = _walkforward()
    (tmp_path / "BTC_USDT-4h.feather").write_text("x", encoding="utf-8")
    (tmp_path / "ETH_USDT-1d.feather").write_text("y", encoding="utf-8")
    nested = tmp_path / "keep"
    nested.mkdir()
    (nested / "leave.txt").write_text("z", encoding="utf-8")
    assert module.erase_data_files(tmp_path) == 2
    assert not (tmp_path / "BTC_USDT-4h.feather").exists()
    assert (nested / "leave.txt").exists()


def test_unknown_stock_strategy_is_refused_and_candidates_load():
    config = load_config(ROOT_CONFIG)
    config.strategy = "TradeMateStockNope"
    with pytest.raises(ValueError, match="Unknown stock strategy"):
        load_strategy(config)
    for name in ("TradeMateStockDonchian", "TradeMateStockRange", "TradeMateStockMomentum", "TradeMateStockTrend"):
        config.strategy = name
        strategy = load_strategy(config)
        assert strategy.name == name
        assert strategy.placeholder is True


def test_stock_candidates_reject_the_open_and_pass_the_risk_engine_when_they_signal():
    ist = timezone(timedelta(hours=5, minutes=30))
    opening = datetime(2026, 12, 9, 9, 15, tzinfo=ist)
    assert session_allows(opening, "MIS") is False
    assert session_allows(datetime(2026, 12, 9, 10, 0, tzinfo=ist), "MIS") is True
    candles = _breakout(datetime(2026, 1, 1, 10, 0, tzinfo=ist))
    risk = RiskConfig()
    engine = RiskEngine(risk, 100_000, candles[-1].time)
    for strategy in (StockDonchian(risk=risk), StockMomentum(risk=risk)):
        proposal = strategy.proposal("RELIANCE", candles, candles[-1].close, now=candles[-1].time)
        if proposal is None:
            continue
        assert (candles[-1].close - proposal.stop) / candles[-1].close <= 0.10
        decision = engine.evaluate_entry("RELIANCE/INR", candles[-1].close, proposal.stop, proposal.target, {})
        assert decision.allowed, decision.reasons
        assert decision.reward_risk >= 3
    quiet = _flat(datetime(2026, 1, 1, 10, 0, tzinfo=ist), 80, 100.0)
    assert StockRange(risk=risk).proposal("RELIANCE", quiet, 100.0) is None


def test_stock_breakout_ratchet_moves_the_stop_up_without_loosening_risk(tmp_path):
    del tmp_path
    ist = timezone(timedelta(hours=5, minutes=30))
    start = datetime(2026, 1, 1, 10, 0, tzinfo=ist)
    candles = _breakout(start)
    # A run through 1R, then a give-back toward the entry. The next bar should
    # not be allowed to use a stop below the one that was already stored.
    last = candles[-1].close
    candles.append(Candle(start + timedelta(days=len(candles)), last, last * 1.08, last * 1.01, last * 1.05, 2_000))
    candles.append(Candle(start + timedelta(days=len(candles)), last, last * 1.02, last * 0.99, last, 2_000))
    config = load_config(ROOT_CONFIG)
    config.product = "CNC"
    result = run_backtest(candles, config, "RELIANCE", StockDonchian(risk=config.risk))
    assert result.trades
    assert all(trade.exit >= trade.entry * 0.9 for trade in result.trades)


def test_crypto_candidates_keep_the_risk_limits_and_only_reduce():
    pytest.importorskip("freqtrade")
    import pandas as pd

    from user_data.strategies.trademate_donchian import TradeMateDonchian
    from user_data.strategies.trademate_mtf import TradeMateMtfMomentum
    from user_data.strategies.trademate_range import TradeMateRange
    from user_data.strategies.trademate_voltrend import TradeMateVolTrend

    config = {"stake_currency": "USDT", "timeframe": "4h"}
    for cls in (TradeMateDonchian, TradeMateRange, TradeMateMtfMomentum, TradeMateVolTrend):
        strategy = cls(config)
        assert strategy.can_short is False
        assert strategy.stoploss == -0.10
        assert strategy.max_stop_pct == 0.10
        assert strategy.risk_config.max_deployed_pct == 0.5
        assert strategy.risk_config.max_daily_loss_pct == 0.02
        assert strategy.risk_config.max_weekly_loss_pct == 0.04
        assert strategy.risk_config.risk_per_trade_pct == 0.005
        assert strategy.risk_config.min_reward_risk == 3.0
        assert strategy.max_entry_position_adjustment == 0
        levels = strategy.entry_levels("BTC/USDT", 100.0, pd.DataFrame({"atr": [1.0], "bb_upper": [110.0]}))
        if levels is not None:
            engine = RiskEngine(strategy.risk_config, 10_000, UTC)
            decision = engine.evaluate_entry("BTC/USDT", 100.0, levels[0], levels[1], {})
            assert decision.allowed, decision.reasons
        assert strategy.entry_levels("BTC/USDT", 100.0, pd.DataFrame({"atr": [30.0], "bb_upper": [110.0]})) is None

    donchian = TradeMateDonchian(config)
    frame = pd.DataFrame(
        {
            "close": [100.0, 101.0, 103.0],
            "donchian_high": [102.0, 102.0, 102.0],
            "donchian_low": [90.0, 90.0, 90.0],
            "atr": [1.0, 1.0, 1.0],
            "volume": [1.0, 1.0, 1.0],
            "regime_ok_1d": [True, True, True],
        }
    )
    entered = donchian.populate_entry_trend(frame.copy(), {})
    assert entered["enter_long"].iloc[-1] == 1
    blocked = frame.copy()
    blocked["regime_ok_1d"] = False
    assert donchian.populate_entry_trend(blocked, {}).get("enter_long", _zeros()).iloc[-1] != 1

    ranged = TradeMateRange(config)
    bands = pd.DataFrame(
        {
            "close": [90.0, 96.0],
            "bb_lower": [95.0, 94.0],
            "bb_upper": [110.0, 110.0],
            "rsi": [25.0, 28.0],
            "adx": [15.0, 16.0],
            "atr": [1.0, 1.0],
            "volume": [1.0, 1.0],
        }
    )
    assert ranged.populate_entry_trend(bands.copy(), {})["enter_long"].iloc[-1] == 1
    trending = bands.copy()
    trending["adx"] = [40.0, 40.0]
    assert ranged.populate_entry_trend(trending, {}).get("enter_long", _zeros()).iloc[-1] != 1
    assert ranged.populate_exit_trend(trending, {})["exit_long"].iloc[-1] == 1
    assert ranged.entry_levels("BTC/USDT", 100.0, pd.DataFrame({"atr": [1.0], "bb_upper": [101.0]})) is None

    vol = TradeMateVolTrend(config)
    assert vol.position_adjustment_enable is True
    trade = _trade()
    trade.open_rate = 100.0
    trade.stake_amount = 100.0
    trade.data["initial_stop"] = 90.0
    trade.data["stop"] = 90.0
    first = vol.adjust_trade_position(trade, UTC, 119.0, 0.19, None, 1000, 119, 119, 0.19, 0.19)
    assert first is None
    second = vol.adjust_trade_position(trade, UTC, 120.0, 0.2, None, 1000, 120, 120, 0.2, 0.2)
    assert isinstance(second, tuple)
    assert second[0] < 0
    assert trade.data["partial_done"] is True
    assert trade.data["stop"] >= 100
    assert vol.adjust_trade_position(trade, UTC, 130.0, 0.3, None, 1000, 130, 130, 0.3, 0.3) is None

    managed = TradeMateDonchian(config)
    managed.dp = _Atr()
    held = _trade()
    held.open_rate = 100.0
    held.data["initial_stop"] = 95.0
    held.data["stop"] = 95.0
    held.data["peak"] = 100.0
    held.data["mark"] = 100.0
    ratio = managed.custom_stoploss("BTC/USDT", held, UTC, 106.0, 0.06, False)
    assert ratio is not None
    assert held.data["stop"] == 95.0
    assert held.data["peak"] == 106.0
    managed.custom_stoploss("BTC/USDT", held, UTC, 106.0, 0.06, False)
    assert held.data["stop"] > 95.0
    stored = held.data["stop"]
    managed.custom_stoploss("BTC/USDT", held, UTC, 101.0, 0.01, False)
    assert held.data["stop"] >= stored


class _Atr:
    def get_analyzed_dataframe(self, pair, timeframe):
        del pair, timeframe
        import pandas as pd

        return pd.DataFrame({"atr": [1.0]}), UTC


class _Trade:
    def __init__(self):
        self.pair = "BTC/USDT"
        self.open_rate = 100.0
        self.stake_amount = 100.0
        self.amount = 1.0
        self.data = {}
        self.nr_of_successful_exits = 0

    def get_custom_data(self, key, default=None):
        return self.data.get(key, default)

    def set_custom_data(self, key, value):
        self.data[key] = value


def _trade():
    return _Trade()


def _zeros():
    import pandas as pd

    return pd.Series([0, 0])


def _flat(start: datetime, count: int, price: float) -> list[Candle]:
    return [
        Candle(start + timedelta(days=i), price, price + 0.4, price - 0.4, price, 1_000)
        for i in range(count)
    ]


def _breakout(start: datetime) -> list[Candle]:
    candles = _flat(start, 60, 100.0)
    moment = start + timedelta(days=60)
    candles.append(Candle(moment, 100.0, 103.0, 99.5, 102.5, 5_000))
    return candles


def _walkforward():
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "walkforward.py"
    spec = importlib.util.spec_from_file_location("walkforward_under_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module
