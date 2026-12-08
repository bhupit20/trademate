"""TradeMate: risk-first crypto trading bot built on Freqtrade."""

from .risk_engine import Decision, RiskConfig, RiskEngine

__all__ = ["Decision", "RiskConfig", "RiskEngine"]
__version__ = "0.1.0"
