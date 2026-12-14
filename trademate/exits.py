"""Exit math shared by the crypto and stock strategies.

Stops only move up. Partials only reduce a position. Nothing here changes the
risk per trade, the 1:3 gate, or the 10% stop cap. A tighter stop is applied
on the next bar: the caller checks the stop that was already in force, then
stores the new one.

``long_levels`` is the planned stop and target at entry. The planned target
still has to clear 1:3 after costs. Trailing, break-even, and partials can
leave the trade before that target. They do not move the target further away.
"""

from __future__ import annotations

from trademate.risk_engine import RiskConfig


def long_levels(
    risk: RiskConfig,
    rate: float,
    atr: float,
    stop_mult: float,
    reward_mult: float,
    max_stop_pct: float,
) -> tuple[float, float] | None:
    """ATR stop widened to the cost floor, target at ``reward_mult`` R.

    Returns None when the stop would be wider than ``max_stop_pct`` or the
    reward multiple cannot clear the minimum after costs.
    """
    if rate <= 0 or atr is None or atr != atr or float(atr) <= 0:
        return None
    if stop_mult <= 0 or reward_mult <= 0:
        return None
    floor = risk.minimum_stop_distance(rate, reward_mult)
    if floor == float("inf"):
        return None
    distance = max(stop_mult * float(atr), floor * 1.01)
    if distance / rate > max_stop_pct:
        return None
    stop = rate - distance
    if stop <= 0:
        return None
    return stop, rate + reward_mult * distance


def band_levels(
    risk: RiskConfig,
    rate: float,
    atr: float,
    upper: float,
    stop_mult: float,
    max_stop_pct: float,
) -> tuple[float, float] | None:
    """Stop at ``stop_mult`` ATR and target at ``upper``.

    Used by range strategies. The target is not stretched past the band to
    force a pass. The trade is skipped when that band is not at least 1:3
    after costs, or when the stop is wider than ``max_stop_pct``.
    """
    if rate <= 0 or upper is None or not (float(upper) > rate):
        return None
    if atr is None or atr != atr or float(atr) <= 0 or stop_mult <= 0:
        return None
    distance = stop_mult * float(atr)
    if distance <= 0 or distance / rate > max_stop_pct:
        return None
    stop = rate - distance
    if stop <= 0:
        return None
    loss = risk.loss_per_unit(rate, stop)
    reward = risk.reward_per_unit(rate, float(upper))
    if loss <= 0 or reward <= 0 or reward / loss < risk.min_reward_risk:
        return None
    return stop, float(upper)


def break_even_price(entry: float, fee_rate: float, slippage: float) -> float:
    """Entry plus a round trip of fees and slippage, so break-even is not a loss."""
    return entry + entry * (fee_rate + slippage) * 2


def advanced_stop(
    *,
    entry: float,
    initial_stop: float,
    current_stop: float,
    peak: float,
    price: float,
    atr: float | None,
    break_even_r: float | None,
    trail_atr: float | None,
    trail_start_r: float | None,
    fee_rate: float,
    slippage: float,
) -> float:
    """Next stop after ``price`` printed. Never lower than ``current_stop``."""
    stop = current_stop
    risk = entry - initial_stop
    if entry <= 0 or risk <= 0 or price <= 0:
        return current_stop
    if break_even_r is not None and price >= entry + break_even_r * risk:
        stop = max(stop, break_even_price(entry, fee_rate, slippage))
    start = trail_start_r if trail_start_r is not None else break_even_r
    if (
        trail_atr is not None
        and trail_atr > 0
        and atr is not None
        and atr == atr
        and atr > 0
        and start is not None
        and peak >= entry + start * risk
    ):
        stop = max(stop, peak - trail_atr * atr)
    return max(current_stop, stop)


def partial_shares(
    quantity: int,
    entry: float,
    initial_stop: float,
    price: float,
    partial_r: float | None,
    fraction: float | None,
    done: bool,
) -> int:
    """Shares to sell once. Never the whole position, and never an add."""
    if done or partial_r is None or fraction is None or fraction <= 0 or quantity < 2:
        return 0
    risk = entry - initial_stop
    if risk <= 0 or price < entry + partial_r * risk:
        return 0
    sell = int(quantity * fraction)
    if sell < 1:
        sell = 1
    if sell >= quantity:
        sell = quantity - 1
    return sell


def partial_stake(
    stake: float,
    entry: float,
    initial_stop: float,
    price: float,
    partial_r: float | None,
    fraction: float | None,
    done: bool,
) -> float:
    """Negative stake to reduce a crypto position. Zero means do nothing.

    Positive stake would add to the position, which the Risk Engine forbids.
    This function never returns a positive number.
    """
    if done or partial_r is None or fraction is None or fraction <= 0 or stake <= 0:
        return 0.0
    risk = entry - initial_stop
    if risk <= 0 or price < entry + partial_r * risk:
        return 0.0
    reduction = stake * fraction
    if reduction <= 0 or reduction >= stake:
        return 0.0
    return -reduction
