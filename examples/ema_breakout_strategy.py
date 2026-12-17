"""Educational example strategy: strictly causal EMA trend + ATR stop/target.

Intended for testing and demonstrating the zero-lookahead backtesting engine.
Not financial advice and not a production trading strategy.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

FAST_EMA = 20
SLOW_EMA = 50
ATR_PERIOD = 14
ATR_STOP_MULT = 1.8
REWARD_RISK = 2.0


def generate_signals(df: pd.DataFrame) -> pd.DataFrame:
    """Return causal DataFrame(signal, sl_dist, tp_dist) indexed identically to ``df``."""
    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)

    ema_fast = close.ewm(span=FAST_EMA, adjust=False).mean()
    ema_slow = close.ewm(span=SLOW_EMA, adjust=False).mean()

    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = tr.rolling(ATR_PERIOD, min_periods=ATR_PERIOD).mean()

    cross_up = (ema_fast > ema_slow) & (ema_fast.shift(1) <= ema_slow.shift(1))
    cross_dn = (ema_fast < ema_slow) & (ema_fast.shift(1) >= ema_slow.shift(1))

    signal = pd.Series(0, index=df.index, dtype=int)
    signal = signal.mask(cross_up, 1).mask(cross_dn, -1)

    sl_dist = (atr * ATR_STOP_MULT).replace([np.inf, -np.inf], np.nan)
    tp_dist = sl_dist * REWARD_RISK

    return pd.DataFrame(
        {"signal": signal, "sl_dist": sl_dist, "tp_dist": tp_dist},
        index=df.index,
    )
