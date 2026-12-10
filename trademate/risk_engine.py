"""TradeMate Risk Engine.

Independent of every strategy and of any AI component. Every entry order must
pass ``RiskEngine.evaluate_entry`` and nothing in here can be loosened by a
strategy at runtime.

Rules (v0, spot, long only):
  1. At most ``max_deployed_pct`` of equity is deployed; the rest is a reserve
     that is never used for new trades or for adding to losing positions.
  2. If the day's loss reaches ``max_daily_loss_pct`` of start-of-day equity
     (UTC day) the engine halts until the next UTC day. A weekly limit does
     the same for the ISO week.
  3. Position size = risk amount / loss per unit, where the loss per unit is
     the stop distance plus fees and slippage. The risk amount is
     ``risk_per_trade_pct`` of equity, never more than the daily loss budget
     that remains.
  4. A trade is rejected unless reward / risk is at least ``min_reward_risk``
     after fees and slippage.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

EPS = 1e-12


@dataclass(frozen=True)
class RiskConfig:
    max_deployed_pct: float = 0.50
    max_daily_loss_pct: float = 0.02
    max_weekly_loss_pct: float = 0.04
    risk_per_trade_pct: float = 0.005
    min_reward_risk: float = 3.0
    max_open_positions: int = 3
    max_asset_exposure_pct: float = 0.20
    fee_rate: float = 0.001  # per side, as a fraction of price
    slippage_rate: float = 0.0005  # per side, as a fraction of price
    # When set, new entries are sized against min(equity, this cap). Loss
    # baselines still use real equity. None leaves dry-run behavior unchanged.
    max_capital_quote: float | None = None

    def __post_init__(self) -> None:
        for name in (
            "max_deployed_pct",
            "max_daily_loss_pct",
            "max_weekly_loss_pct",
            "risk_per_trade_pct",
            "max_asset_exposure_pct",
        ):
            value = getattr(self, name)
            if not 0 < value <= 1:
                raise ValueError(f"{name} must be in (0, 1], got {value}")
        if self.risk_per_trade_pct > self.max_daily_loss_pct:
            raise ValueError("risk_per_trade_pct cannot exceed max_daily_loss_pct")
        if self.max_daily_loss_pct > self.max_weekly_loss_pct:
            raise ValueError("max_daily_loss_pct cannot exceed max_weekly_loss_pct")
        if self.max_asset_exposure_pct > self.max_deployed_pct:
            raise ValueError("max_asset_exposure_pct cannot exceed max_deployed_pct")
        if self.min_reward_risk <= 0:
            raise ValueError("min_reward_risk must be positive")
        if self.max_open_positions < 1:
            raise ValueError("max_open_positions must be at least 1")
        for name in ("fee_rate", "slippage_rate"):
            value = getattr(self, name)
            if not 0 <= value < 0.05:
                raise ValueError(f"{name} must be in [0, 0.05), got {value}")
        if self.max_capital_quote is not None:
            cap = self.max_capital_quote
            if isinstance(cap, bool) or not isinstance(cap, (int, float)):
                raise ValueError("max_capital_quote must be a positive number")
            if not math.isfinite(float(cap)) or float(cap) <= 0:
                raise ValueError("max_capital_quote must be a positive number")

    def cost_per_unit(self, entry: float, exit_price: float) -> float:
        """Fees and slippage for buying at ``entry`` and selling at ``exit_price``."""
        return (entry + exit_price) * (self.fee_rate + self.slippage_rate)

    def minimum_stop_distance(self, entry: float, reward_multiple: float) -> float:
        """Smallest stop distance that can still meet ``min_reward_risk`` after costs.

        ``reward_multiple`` is the target distance divided by the stop distance.
        The result is ``math.inf`` when that multiple is not above the minimum
        ratio, so a caller skips the entry instead of loosening the rule.
        """
        if entry <= 0 or reward_multiple <= self.min_reward_risk:
            return math.inf
        cost = self.fee_rate + self.slippage_rate
        denominator = (reward_multiple - self.min_reward_risk) * (1 - cost)
        if denominator <= 0:
            return math.inf
        return 2 * entry * cost * (1 + self.min_reward_risk) / denominator

    def loss_per_unit(self, entry: float, stop: float) -> float:
        return (entry - stop) + self.cost_per_unit(entry, stop)

    def reward_per_unit(self, entry: float, target: float) -> float:
        return (target - entry) - self.cost_per_unit(entry, target)


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reasons: tuple[str, ...]
    quantity: float = 0.0
    notional: float = 0.0
    risk_amount: float = 0.0
    reward_risk: float = 0.0


def _day_key(now: datetime) -> str:
    return now.astimezone(timezone.utc).date().isoformat()


def _week_key(now: datetime) -> str:
    year, week, _ = now.astimezone(timezone.utc).isocalendar()
    return f"{year}-W{week:02d}"


class RiskEngine:
    """Tracks day/week loss baselines and decides whether an entry may happen."""

    def __init__(self, cfg: RiskConfig, equity: float, now: datetime) -> None:
        if equity <= 0:
            raise ValueError("equity must be positive")
        self.cfg = cfg
        self.equity = equity
        self.day_key = _day_key(now)
        self.week_key = _week_key(now)
        self.day_start_equity = equity
        self.week_start_equity = equity
        self.day_halted = False
        self.week_halted = False
        self.resume_used_day: str | None = None

    # ------------------------------------------------------------------ state

    @property
    def halted(self) -> bool:
        return self.day_halted or self.week_halted

    @property
    def halt_reason(self) -> str:
        if self.week_halted:
            return "weekly loss limit reached; trading stops until next UTC week"
        if self.day_halted:
            return "daily loss limit reached; trading stops until next UTC day"
        return ""

    @property
    def daily_loss_pct(self) -> float:
        """Positive number means a loss versus start-of-day equity."""
        return (self.day_start_equity - self.equity) / self.day_start_equity

    @property
    def weekly_loss_pct(self) -> float:
        return (self.week_start_equity - self.equity) / self.week_start_equity

    def remaining_daily_budget(self) -> float:
        """Money that can still be lost today. Gains do not extend the budget."""
        limit = self.day_start_equity * self.cfg.max_daily_loss_pct
        lost = max(0.0, self.day_start_equity - self.equity)
        return max(0.0, limit - lost)

    def sizing_equity(self) -> float:
        """Equity used for new-trade size. An absolute cap shrinks it; it never grows it."""
        cap = self.cfg.max_capital_quote
        if cap is None:
            return self.equity
        return min(self.equity, float(cap))

    def update_equity(self, equity: float, now: datetime) -> None:
        """Feed current total equity (cash plus open positions at market)."""
        if equity <= 0:
            raise ValueError("equity must be positive")
        day, week = _day_key(now), _week_key(now)
        if week != self.week_key:
            self.week_key = week
            self.week_start_equity = equity
            self.week_halted = False
        if day != self.day_key:
            self.day_key = day
            self.day_start_equity = equity
            self.day_halted = False
            self.resume_used_day = None
        self.equity = equity
        if self.daily_loss_pct >= self.cfg.max_daily_loss_pct - EPS:
            self.day_halted = True
        if self.weekly_loss_pct >= self.cfg.max_weekly_loss_pct - EPS:
            self.week_halted = True

    def resume(self, now: datetime) -> bool:
        """Manual restart after a daily halt, once per UTC day.

        It can only lift the halt when equity is back inside the daily limit.
        It never raises a limit and never overrides the weekly halt.
        """
        day = _day_key(now)
        if not self.day_halted or self.week_halted:
            return False
        if self.resume_used_day == day:
            return False
        self.resume_used_day = day
        if self.daily_loss_pct >= self.cfg.max_daily_loss_pct - EPS:
            return False
        self.day_halted = False
        return True

    # --------------------------------------------------------------- decisions

    def evaluate_entry(
        self,
        pair: str,
        entry: float,
        stop: float,
        target: float,
        open_positions: Mapping[str, float],
    ) -> Decision:
        """Decide a long entry. ``open_positions`` maps pair to its notional value."""
        cfg = self.cfg
        if not (0 < stop < entry < target):
            return Decision(False, (f"invalid levels: need 0 < stop < entry < target, got {stop}/{entry}/{target}",))
        if self.halted:
            return Decision(False, (self.halt_reason,))
        if pair in open_positions:
            return Decision(False, (f"{pair} already open; adding to a position is not allowed",))
        if len(open_positions) >= cfg.max_open_positions:
            return Decision(False, (f"max open positions ({cfg.max_open_positions}) reached",))

        risk_unit = cfg.loss_per_unit(entry, stop)
        reward_unit = cfg.reward_per_unit(entry, target)
        rr = reward_unit / risk_unit
        if rr < cfg.min_reward_risk - EPS:
            return Decision(
                False,
                (f"reward/risk {rr:.2f} after costs is below the minimum {cfg.min_reward_risk:.2f}",),
                reward_risk=rr,
            )

        base = self.sizing_equity()
        risk_amount = min(base * cfg.risk_per_trade_pct, self.remaining_daily_budget())
        if risk_amount <= 0:
            return Decision(False, ("no daily loss budget left",), reward_risk=rr)
        quantity = risk_amount / risk_unit

        notes: list[str] = []
        deployed = sum(open_positions.values())
        room = min(
            cfg.max_deployed_pct * base - deployed,
            cfg.max_asset_exposure_pct * base,
        )
        if cfg.max_capital_quote is not None:
            room = min(room, float(cfg.max_capital_quote) - deployed)
        if room <= 0:
            return Decision(False, ("deployed capital limit reached",), reward_risk=rr)
        if quantity * entry > room:
            quantity = room / entry
            notes.append("size capped by exposure limit")

        notional = quantity * entry
        if notional < 1e-9:
            return Decision(False, ("position too small",), reward_risk=rr)
        return Decision(
            True,
            tuple(notes) or ("ok",),
            quantity=quantity,
            notional=notional,
            risk_amount=quantity * risk_unit,
            reward_risk=rr,
        )

    # ------------------------------------------------------------ persistence

    def to_dict(self) -> dict:
        return {
            "equity": self.equity,
            "day_key": self.day_key,
            "week_key": self.week_key,
            "day_start_equity": self.day_start_equity,
            "week_start_equity": self.week_start_equity,
            "day_halted": self.day_halted,
            "week_halted": self.week_halted,
            "resume_used_day": self.resume_used_day,
        }

    @classmethod
    def from_dict(cls, cfg: RiskConfig, data: dict) -> "RiskEngine":
        engine = cls.__new__(cls)
        engine.cfg = cfg
        engine.equity = float(data["equity"])
        engine.day_key = data["day_key"]
        engine.week_key = data["week_key"]
        engine.day_start_equity = float(data["day_start_equity"])
        engine.week_start_equity = float(data["week_start_equity"])
        engine.day_halted = bool(data["day_halted"])
        engine.week_halted = bool(data["week_halted"])
        engine.resume_used_day = data.get("resume_used_day")
        return engine

    def save(self, path: str | Path) -> None:
        """Write state atomically so a crash cannot leave a half-written file."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(self.to_dict(), handle)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @classmethod
    def load_or_create(cls, cfg: RiskConfig, path: str | Path, equity: float, now: datetime) -> "RiskEngine":
        """Restore saved state (including halts) after a restart, else start fresh.

        A fresh start uses the current equity as today's baseline, because the
        earlier part of the day is unknown.
        """
        path = Path(path)
        if path.exists():
            engine = cls.from_dict(cfg, json.loads(path.read_text()))
            engine.update_equity(equity, now)
            return engine
        return cls(cfg, equity, now)
