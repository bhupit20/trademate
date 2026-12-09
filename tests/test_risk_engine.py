from datetime import datetime, timedelta, timezone

import pytest

from trademate import RiskConfig, RiskEngine

T0 = datetime(2026, 12, 8, 9, 0, tzinfo=timezone.utc)  # a Tuesday
NO_COSTS = RiskConfig(fee_rate=0.0, slippage_rate=0.0)


def engine(cfg=NO_COSTS, equity=10_000.0, now=T0):
    return RiskEngine(cfg, equity, now)


# ----------------------------------------------------------------- config


def test_default_config_is_valid():
    cfg = RiskConfig()
    assert cfg.max_deployed_pct == 0.50
    assert cfg.max_daily_loss_pct == 0.02
    assert cfg.min_reward_risk == 3.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_deployed_pct": 0},
        {"max_deployed_pct": 1.5},
        {"risk_per_trade_pct": 0.03},  # above daily limit
        {"max_daily_loss_pct": 0.05},  # above weekly limit
        {"max_asset_exposure_pct": 0.6},  # above deployed limit
        {"min_reward_risk": 0},
        {"max_open_positions": 0},
        {"fee_rate": -0.001},
        {"slippage_rate": 0.1},
    ],
)
def test_bad_config_is_rejected(kwargs):
    with pytest.raises(ValueError):
        RiskConfig(**kwargs)


# ------------------------------------------------------------ rule 3: sizing


def test_sizing_matches_the_spec_example():
    # 10,000 equity, 0.5% risk = 50; entry 100, stop 95 -> 10 units, 1,000 notional
    d = engine().evaluate_entry("BTC/USDT", 100, 95, 115, {})
    assert d.allowed
    assert d.quantity == pytest.approx(10)
    assert d.notional == pytest.approx(1000)
    assert d.risk_amount == pytest.approx(50)


def test_fees_and_slippage_shrink_the_position():
    with_costs = RiskEngine(RiskConfig(), 10_000, T0).evaluate_entry("BTC/USDT", 100, 95, 120, {})
    without = engine().evaluate_entry("BTC/USDT", 100, 95, 120, {})
    assert with_costs.allowed and without.allowed
    assert with_costs.quantity < without.quantity
    assert with_costs.risk_amount == pytest.approx(50)  # still risks 0.5% after costs


def test_risk_is_limited_by_remaining_daily_budget():
    e = engine()
    e.update_equity(9_850, T0)  # lost 150 of the 200 allowed today
    assert e.remaining_daily_budget() == pytest.approx(50)
    d = e.evaluate_entry("BTC/USDT", 100, 95, 115, {})
    # 0.5% of 9,850 is 49.25, below the 50 left, so the normal size applies
    assert d.risk_amount == pytest.approx(49.25)
    e.update_equity(9_830, T0)  # only 30 left
    d = e.evaluate_entry("BTC/USDT", 100, 95, 115, {})
    assert d.risk_amount == pytest.approx(30)


def test_gains_do_not_extend_the_daily_budget():
    e = engine()
    e.update_equity(10_500, T0)
    assert e.remaining_daily_budget() == pytest.approx(200)


# ------------------------------------------------------------ rule 1: exposure


def test_tight_stop_is_capped_by_per_asset_limit():
    # stop 0.5 away -> 100 units (10,000 notional) wanted, cap is 20% = 2,000
    d = engine().evaluate_entry("BTC/USDT", 100, 99.5, 101.6, {})
    assert d.allowed
    assert d.notional == pytest.approx(2_000)
    assert "size capped by exposure limit" in d.reasons
    assert d.risk_amount < 50


def test_total_deployment_never_passes_50_percent():
    e = engine()
    open_positions = {"A/USDT": 2_000, "B/USDT": 2_000}  # 4,000 deployed
    d = e.evaluate_entry("C/USDT", 100, 99.5, 101.6, open_positions)
    assert d.allowed
    assert d.notional == pytest.approx(1_000)  # only 1,000 of room under 5,000
    d = e.evaluate_entry("C/USDT", 100, 99.5, 101.6, {"A/USDT": 2_000, "B/USDT": 3_000})
    assert not d.allowed


def test_max_open_positions():
    e = engine()
    full = {"A/USDT": 100, "B/USDT": 100, "C/USDT": 100}
    d = e.evaluate_entry("D/USDT", 100, 95, 115, full)
    assert not d.allowed and "max open positions" in d.reasons[0]


def test_no_adding_to_an_open_pair():
    d = engine().evaluate_entry("BTC/USDT", 100, 95, 115, {"BTC/USDT": 500})
    assert not d.allowed and "already open" in d.reasons[0]


# ---------------------------------------------------------- rule 4: reward/risk


def test_reward_risk_below_three_is_rejected():
    assert not engine().evaluate_entry("BTC/USDT", 100, 95, 114.9, {}).allowed
    assert engine().evaluate_entry("BTC/USDT", 100, 95, 115, {}).allowed


def test_reward_risk_is_checked_after_costs():
    # 1:3 on raw prices, but costs push it under 3
    e = RiskEngine(RiskConfig(), 10_000, T0)
    d = e.evaluate_entry("BTC/USDT", 100, 95, 115, {})
    assert not d.allowed
    assert d.reward_risk < 3


@pytest.mark.parametrize("stop,entry,target", [(100, 100, 120), (105, 100, 120), (95, 100, 100), (0, 100, 120)])
def test_invalid_levels_are_rejected(stop, entry, target):
    assert not engine().evaluate_entry("BTC/USDT", entry, stop, target, {}).allowed


# ------------------------------------------------------------ rule 2: halts


def test_daily_halt_at_two_percent():
    e = engine()
    e.update_equity(9_801, T0)
    assert not e.halted
    e.update_equity(9_800, T0)
    assert e.day_halted and e.halted
    assert not e.evaluate_entry("BTC/USDT", 100, 95, 115, {}).allowed


def test_halt_latches_even_if_equity_recovers():
    e = engine()
    e.update_equity(9_700, T0)
    e.update_equity(10_100, T0 + timedelta(hours=1))
    assert e.day_halted


def test_daily_halt_clears_on_next_utc_day():
    e = engine()
    e.update_equity(9_700, T0)
    e.update_equity(9_700, T0 + timedelta(days=1))
    assert not e.day_halted
    assert e.day_start_equity == 9_700  # new baseline


def test_weekly_halt_survives_new_days_but_not_new_week():
    e = engine()  # Tuesday 2026-12-08
    e.update_equity(9_700, T0)  # day halt (and 3% on the week)
    e.update_equity(9_590, T0 + timedelta(days=1))  # Wed: new day baseline 9,700; down 1.1% on day, 4.1% on week
    assert e.week_halted and not e.day_halted
    e.update_equity(9_600, T0 + timedelta(days=2))  # Thu
    assert e.week_halted
    e.update_equity(9_600, T0 + timedelta(days=6))  # next Monday, new ISO week
    assert not e.halted


def test_resume_cannot_lift_a_breached_limit():
    e = engine()
    e.update_equity(9_700, T0)
    assert not e.resume(T0 + timedelta(hours=1))  # still below the limit
    assert e.day_halted


def test_resume_works_once_when_back_inside_limit_and_never_for_weekly():
    e = engine()
    e.update_equity(9_790, T0)
    assert e.day_halted
    e.equity = 9_900  # simulate recovery without a new update tick
    assert e.resume(T0 + timedelta(hours=2))
    assert not e.day_halted
    e.update_equity(9_790, T0 + timedelta(hours=3))  # halts again
    assert e.day_halted
    e.equity = 9_900
    assert not e.resume(T0 + timedelta(hours=4))  # only once per day
    w = engine()
    w.update_equity(9_500, T0)
    assert w.week_halted and not w.resume(T0)


def test_unrealized_losses_count_toward_the_limit():
    e = engine()
    e.update_equity(9_790, T0)  # equity includes open positions at market
    assert e.daily_loss_pct == pytest.approx(0.021)
    assert e.day_halted


# ------------------------------------------------------------- persistence


def test_state_round_trip_keeps_the_halt(tmp_path):
    path = tmp_path / "risk_state.json"
    e = engine()
    e.update_equity(9_700, T0)
    e.save(path)
    restored = RiskEngine.load_or_create(NO_COSTS, path, 9_700, T0 + timedelta(hours=2))
    assert restored.day_halted
    assert restored.day_start_equity == 10_000
    assert not restored.evaluate_entry("BTC/USDT", 100, 95, 115, {}).allowed


def test_fresh_start_uses_current_equity(tmp_path):
    e = RiskEngine.load_or_create(NO_COSTS, tmp_path / "missing.json", 5_000, T0)
    assert e.day_start_equity == 5_000 and not e.halted


def test_save_leaves_no_temp_files(tmp_path):
    path = tmp_path / "state" / "risk_state.json"
    engine().save(path)
    assert [p.name for p in path.parent.iterdir()] == ["risk_state.json"]


def test_max_capital_quote_shrinks_new_risk_only():
    cfg = RiskConfig(fee_rate=0.0, slippage_rate=0.0, max_capital_quote=1_000)
    e = RiskEngine(cfg, 10_000, T0)
    decision = e.evaluate_entry("BTC/USDT", 100, 95, 115, {})
    # 0.5% of the 1,000 cap, not of the 10,000 account
    assert decision.allowed
    assert decision.risk_amount == pytest.approx(5)
    assert decision.quantity == pytest.approx(1)
    assert e.remaining_daily_budget() == pytest.approx(200)


def test_max_capital_quote_must_be_positive():
    with pytest.raises(ValueError):
        RiskConfig(max_capital_quote=0)
    with pytest.raises(ValueError):
        RiskConfig(max_capital_quote=-10)
