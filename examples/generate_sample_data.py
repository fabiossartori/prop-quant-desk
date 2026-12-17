"""Generate a deterministic synthetic hourly OHLCV CSV split (70% train / 30% holdout)."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd


def generate_ohlcv(bars: int = 2000, seed: int = 42, start_price: float = 2400.0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-02 00:00:00", periods=bars, freq="1h", tz="UTC")

    # Regime-switching drift + noise to produce realistic trends and ranges
    drift = np.sin(np.linspace(0, 8 * np.pi, bars)) * 0.45
    returns = drift + rng.normal(0.0, 4.2, size=bars)
    closes = start_price + np.cumsum(returns)
    opens = np.concatenate([[start_price], closes[:-1]])
    spreads = np.abs(rng.normal(2.5, 1.2, size=bars))
    highs = np.maximum(opens, closes) + spreads
    lows = np.minimum(opens, closes) - spreads
    volumes = rng.integers(100, 1500, size=bars)

    return pd.DataFrame(
        {
            "Open": np.round(opens, 2),
            "High": np.round(highs, 2),
            "Low": np.round(lows, 2),
            "Close": np.round(closes, 2),
            "Volume": volumes,
        },
        index=idx,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic train/holdout OHLCV CSVs.")
    parser.add_argument("--bars", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out-dir", default="data")
    args = parser.parse_args()

    df = generate_ohlcv(bars=args.bars, seed=args.seed)
    split = int(len(df) * 0.70)
    out_dir = Path(args.out_dir)
    (out_dir / "train").mkdir(parents=True, exist_ok=True)
    (out_dir / "holdout").mkdir(parents=True, exist_ok=True)

    train_path = out_dir / "train" / "SAMPLE_H1.csv"
    holdout_path = out_dir / "holdout" / "SAMPLE_H1.csv"
    df.iloc[:split].to_csv(train_path)
    df.iloc[split:].to_csv(holdout_path)
    print(f"Wrote {len(df.iloc[:split])} train bars -> {train_path}")
    print(f"Wrote {len(df.iloc[split:])} holdout bars -> {holdout_path}")


if __name__ == "__main__":
    main()
