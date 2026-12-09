"""Indian equity engine for TradeMate.

This package is separate from the crypto bot. It reuses
:class:`trademate.risk_engine.RiskEngine` and speaks to Upstox for NSE/BSE
cash. Paper mode is the default.
"""

__all__ = ["STATIC_IP_MESSAGE"]

STATIC_IP_MESSAGE = (
    "Upstox account APIs need your static IP registered in the Upstox developer app"
)

EXTENDED_LIVE_HINT = (
    "Extended tokens may be limited for order APIs. "
    "Live mode should use a normal daily OAuth token from the registered static IP."
)
