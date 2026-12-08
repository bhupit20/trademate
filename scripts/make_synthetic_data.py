"""Create SYNTHETIC 4h candles for plumbing tests only. Not market data; results mean nothing."""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

out = Path(sys.argv[1] if len(sys.argv) > 1 else "user_data/data/binance")
out.mkdir(parents=True, exist_ok=True)
rng = np.random.default_rng(42)
dates = pd.date_range("2023-01-01", "2026-12-01", freq="4h", tz="UTC")
for pair, start in (("BTC_USDT", 20000), ("ETH_USDT", 1500), ("SOL_USDT", 80)):
    n = len(dates)
    drift = np.where(np.sin(np.arange(n) / 900) > 0, 0.0004, -0.0003)
    returns = drift + rng.normal(0, 0.012, n)
    close = start * np.exp(np.cumsum(returns))
    open_ = np.concatenate([[start], close[:-1]])
    spread = np.abs(rng.normal(0, 0.006, n))
    high = np.maximum(open_, close) * (1 + spread)
    low = np.minimum(open_, close) * (1 - spread)
    volume = rng.uniform(100, 1000, n)
    frame = pd.DataFrame({"date": dates, "open": open_, "high": high, "low": low, "close": close, "volume": volume})
    frame.to_feather(out / f"{pair}-4h.feather")
    print(pair, len(frame))
