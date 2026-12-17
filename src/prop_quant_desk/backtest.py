"""Zero-lookahead bar-by-bar backtesting engine with prop-firm drawdown rules.

Core guarantees:
- No lookahead bias: signals computed at bar ``t`` execute on the open of bar ``t + 1``.
- Mandatory SL and TP on every trade; if both are touched within the same bar, SL wins
  (conservative intrabar fill assumption).
- Prop-firm daily loss reset aligned to midnight Europe/Prague (FTMO convention), with
  both intrabar floating worst-case equity and closed-trade drawdown checks.
- Built-in stress tools: ``--check-lookahead``, doubled execution costs, ``--drop-top-n``,
  and ``--param KEY=VALUE`` sensitivity perturbation sweeps.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

PRAGUE_TZ = ZoneInfo("Europe/Prague")


def load_strategy(path: str | Path) -> Any:
    """Dynamically load a strategy module exposing ``generate_signals(df)``."""
    resolved = Path(path).resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Strategy file not found: {resolved}")
    spec = importlib.util.spec_from_file_location("strategy_mod", str(resolved))
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load strategy module from: {resolved}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, "generate_signals"):
        raise AttributeError("Strategy module must define generate_signals(df).")
    return mod


def load_ohlcv(path: str | Path, start: str | None = None, end: str | None = None) -> pd.DataFrame:
    """Load a UTC-indexed OHLCV CSV file with optional date slicing."""
    df = pd.read_csv(path, index_col=0, parse_dates=True)
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")
    df = df.sort_index()
    if start:
        df = df[df.index >= pd.Timestamp(start, tz="UTC")]
    if end:
        df = df[df.index <= pd.Timestamp(end, tz="UTC")]
    if df.empty:
        raise ValueError("No OHLCV rows available in the requested date range.")
    required = {"Open", "High", "Low", "Close"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(f"OHLCV CSV is missing required columns: {sorted(missing)}")
    return df


def normalize_signals(result: pd.DataFrame | pd.Series, index: pd.Index) -> pd.DataFrame:
    """Normalize strategy output into a standard DataFrame(signal, sl_dist, tp_dist)."""
    if isinstance(result, pd.DataFrame):
        out = result.reindex(index)
        sig = out["signal"].fillna(0).astype(int)
        sl = out["sl_dist"].astype(float) if "sl_dist" in out.columns else pd.Series(5.0, index=index)
        tp = out["tp_dist"].astype(float) if "tp_dist" in out.columns else sl * 2.0
    else:
        sig = pd.Series(result, index=index).fillna(0).astype(int)
        sl = pd.Series(5.0, index=index)
        tp = pd.Series(10.0, index=index)
    return pd.DataFrame({"signal": sig, "sl_dist": sl, "tp_dist": tp}, index=index)


def check_lookahead(mod: Any, df: pd.DataFrame, trim_bars: int = 100) -> dict[str, Any]:
    """Verify causal invariance by comparing full-series vs. truncated-series signals."""
    if len(df) <= trim_bars + 50:
        return {
            "passed": False,
            "reason": f"Insufficient history ({len(df)} bars) to trim {trim_bars} bars.",
        }
    full = normalize_signals(mod.generate_signals(df.copy()), df.index)
    short_df = df.iloc[:-trim_bars].copy()
    short = normalize_signals(mod.generate_signals(short_df), short_df.index)
    common = full.loc[short.index]

    signal_diffs = int((common["signal"] != short["signal"]).sum())
    sl_diff = float(np.nanmax(np.abs((common["sl_dist"].fillna(0) - short["sl_dist"].fillna(0)).to_numpy())))
    tp_diff = float(np.nanmax(np.abs((common["tp_dist"].fillna(0) - short["tp_dist"].fillna(0)).to_numpy())))
    passed = signal_diffs == 0 and sl_diff < 1e-6 and tp_diff < 1e-6
    return {
        "passed": bool(passed),
        "bars_compared": len(short),
        "signal_diffs": signal_diffs,
        "max_sl_diff": round(sl_diff, 6),
        "max_tp_diff": round(tp_diff, 6),
    }


def simulate(
    df: pd.DataFrame,
    signals_df: pd.DataFrame,
    initial_capital: float = 10_000.0,
    risk_per_trade_pct: float = 0.0025,
    cost_per_side: float = 0.35,
    daily_loss_limit_pct: float = 0.03,
    total_loss_limit_pct: float = 0.06,
    drop_top_n: int = 0,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Run conservative bar-by-bar simulation with Prague-midnight daily loss enforcement."""
    opens = df["Open"].to_numpy(dtype=float)
    highs = df["High"].to_numpy(dtype=float)
    lows = df["Low"].to_numpy(dtype=float)
    times_utc = df.index
    times_prague = times_utc.tz_convert(PRAGUE_TZ)

    sigs = signals_df["signal"].to_numpy(dtype=int)
    sls = signals_df["sl_dist"].to_numpy(dtype=float)
    tps = signals_df["tp_dist"].to_numpy(dtype=float)

    balance = float(initial_capital)
    peak_equity = float(initial_capital)
    max_dd_pct = 0.0
    worst_day_pct = 0.0
    breached_daily = False
    breached_total = False

    current_day = None
    day_start_balance = float(initial_capital)
    day_locked = False
    total_locked = False

    pos: dict[str, Any] | None = None
    trades: list[dict[str, Any]] = []
    daily_returns: dict[str, float] = {}
    bars_in_market = 0

    n = len(df)
    for i in range(n):
        prague_day = times_prague[i].date()
        if current_day != prague_day:
            if current_day is not None:
                daily_returns[str(current_day)] = (balance - day_start_balance) / day_start_balance
            current_day = prague_day
            day_start_balance = balance
            day_locked = False

        # 1. Manage open position on bar i (conservative: SL evaluated before TP)
        if pos is not None:
            bars_in_market += 1
            exit_price: float | None = None
            exit_reason: str | None = None

            if pos["dir"] == 1:
                hit_sl = lows[i] <= pos["sl_price"]
                hit_tp = highs[i] >= pos["tp_price"]
                if hit_sl:
                    exit_price = min(opens[i], pos["sl_price"]) - cost_per_side
                    exit_reason = "SL"
                elif hit_tp:
                    exit_price = max(opens[i], pos["tp_price"]) - cost_per_side
                    exit_reason = "TP"
            else:
                hit_sl = highs[i] >= pos["sl_price"]
                hit_tp = lows[i] <= pos["tp_price"]
                if hit_sl:
                    exit_price = max(opens[i], pos["sl_price"]) + cost_per_side
                    exit_reason = "SL"
                elif hit_tp:
                    exit_price = min(opens[i], pos["tp_price"]) + cost_per_side
                    exit_reason = "TP"

            # Check worst-case intrabar floating equity drawdown
            worst_price = lows[i] if pos["dir"] == 1 else highs[i]
            float_pnl = (worst_price - pos["entry"]) * pos["dir"] * pos["qty"]
            worst_equity = balance + float_pnl
            dd_day_float = max(0.0, (day_start_balance - worst_equity) / day_start_balance)
            dd_tot_float = max(0.0, (initial_capital - worst_equity) / initial_capital)
            worst_day_pct = max(worst_day_pct, dd_day_float)
            max_dd_pct = max(max_dd_pct, max(0.0, (peak_equity - worst_equity) / peak_equity))
            if dd_day_float >= daily_loss_limit_pct:
                breached_daily = True
                day_locked = True
            if dd_tot_float >= total_loss_limit_pct:
                breached_total = True
                total_locked = True

            if exit_price is not None:
                pnl = (exit_price - pos["entry"]) * pos["dir"] * pos["qty"]
                balance += pnl
                peak_equity = max(peak_equity, balance)
                max_dd_pct = max(max_dd_pct, (peak_equity - balance) / peak_equity)
                dd_day_now = max(0.0, (day_start_balance - balance) / day_start_balance)
                worst_day_pct = max(worst_day_pct, dd_day_now)
                if dd_day_now >= daily_loss_limit_pct:
                    breached_daily = True
                    day_locked = True
                if (initial_capital - balance) / initial_capital >= total_loss_limit_pct:
                    breached_total = True
                    total_locked = True

                trades.append(
                    {
                        "entry_time": str(pos["entry_time"]),
                        "exit_time": str(times_utc[i]),
                        "direction": "BUY" if pos["dir"] == 1 else "SELL",
                        "entry_price": round(pos["entry"], 4),
                        "exit_price": round(exit_price, 4),
                        "reason": exit_reason,
                        "pnl_usd": round(pnl, 2),
                        "r_multiple": round(pnl / pos["risk_usd"], 3) if pos["risk_usd"] > 0 else 0.0,
                    }
                )
                pos = None

        # 2. If flat and unlocked, execute previous bar (i - 1) signal at open of bar i
        if pos is None and i > 0 and not day_locked and not total_locked:
            sig = int(sigs[i - 1])
            sl_dist = float(sls[i - 1])
            tp_dist = float(tps[i - 1])
            if sig in (1, -1) and np.isfinite(sl_dist) and np.isfinite(tp_dist) and sl_dist > 0 and tp_dist > 0:
                risk_usd = min(balance, initial_capital) * risk_per_trade_pct
                risk_per_unit = sl_dist + (2.0 * cost_per_side)
                qty = risk_usd / risk_per_unit
                entry = opens[i] + (cost_per_side if sig == 1 else -cost_per_side)
                sl_price = entry - sl_dist if sig == 1 else entry + sl_dist
                tp_price = entry + tp_dist if sig == 1 else entry - tp_dist
                pos = {
                    "dir": sig,
                    "entry": entry,
                    "sl_price": sl_price,
                    "tp_price": tp_price,
                    "qty": qty,
                    "risk_usd": risk_usd,
                    "entry_time": times_utc[i],
                }

    if current_day is not None:
        daily_returns[str(current_day)] = (balance - day_start_balance) / day_start_balance

    # Optional outlier removal stress test (drop N largest winners)
    trades_calc = list(trades)
    if drop_top_n > 0 and len(trades_calc) > drop_top_n:
        ranked = sorted(range(len(trades_calc)), key=lambda idx: trades_calc[idx]["pnl_usd"], reverse=True)
        to_remove = set(ranked[:drop_top_n])
        trades_calc = [t for idx, t in enumerate(trades_calc) if idx not in to_remove]

    pnls = np.array([t["pnl_usd"] for t in trades_calc], dtype=float)
    rs = np.array([t["r_multiple"] for t in trades_calc], dtype=float)
    net_profit = float(pnls.sum()) if len(pnls) else 0.0
    return_pct = (net_profit / initial_capital) * 100.0

    gross_profit = float(pnls[pnls > 0].sum()) if len(pnls) else 0.0
    gross_loss = float(abs(pnls[pnls < 0].sum())) if len(pnls) else 0.0
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
    win_rate = float((pnls > 0).mean() * 100.0) if len(pnls) else 0.0
    expectancy_r = float(rs.mean()) if len(rs) else 0.0

    if drop_top_n > 0:
        day_pnl: dict[str, float] = {}
        for t in trades_calc:
            d_key = str(pd.Timestamp(t["exit_time"]).tz_convert(PRAGUE_TZ).date())
            day_pnl[d_key] = day_pnl.get(d_key, 0.0) + t["pnl_usd"]
        ret_arr = np.array([day_pnl.get(d, 0.0) / initial_capital for d in daily_returns.keys()], dtype=float)
    else:
        ret_arr = np.array(list(daily_returns.values()), dtype=float)

    if len(ret_arr) > 1 and float(np.std(ret_arr, ddof=1)) > 1e-12:
        sharpe = float((np.mean(ret_arr) / np.std(ret_arr, ddof=1)) * math.sqrt(252))
    else:
        sharpe = 0.0

    total_days = max(1, (times_utc[-1] - times_utc[0]).days)
    annualized_return_pct = return_pct * (365.0 / total_days)

    summary = {
        "sharpe": round(sharpe, 3),
        "profit_factor": round(profit_factor, 3),
        "return_pct": round(return_pct, 2),
        "annualized_return_pct": round(annualized_return_pct, 2),
        "net_profit_usd": round(net_profit, 2),
        "max_drawdown_pct": round(max_dd_pct * 100.0, 2),
        "worst_prague_day_pct": round(worst_day_pct * 100.0, 2),
        "breached_daily_limit": bool(breached_daily),
        "breached_total_limit": bool(breached_total),
        "trades": len(trades_calc),
        "win_rate_pct": round(win_rate, 2),
        "expectancy_r": round(expectancy_r, 3),
        "exposure_pct": round((bars_in_market / max(1, n)) * 100.0, 2),
        "cost_per_side": cost_per_side,
        "drop_top_n": drop_top_n,
        "from_utc": str(times_utc[0]),
        "to_utc": str(times_utc[-1]),
    }
    return summary, trades_calc


def _apply_param_overrides(mod: Any, overrides: list[str]) -> None:
    for item in overrides:
        if "=" not in item:
            raise ValueError(f"Invalid --param format: {item!r}. Expected KEY=VALUE.")
        key, raw_val = item.split("=", 1)
        if not hasattr(mod, key):
            raise AttributeError(f"Parameter {key!r} not found in strategy module.")
        current = getattr(mod, key)
        if isinstance(current, bool):
            parsed: Any = raw_val.lower() in ("true", "1", "yes")
        elif isinstance(current, int):
            parsed = int(round(float(raw_val)))
        elif isinstance(current, float):
            parsed = float(raw_val)
        else:
            parsed = raw_val
        setattr(mod, key, parsed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-lookahead prop-firm bar-by-bar backtester.")
    parser.add_argument("--strategy", required=True, help="Path to strategy.py defining generate_signals(df)")
    parser.add_argument("--data", required=True, help="Path to UTC OHLCV CSV file")
    parser.add_argument("--cost-per-side", type=float, default=0.35, help="Execution cost per side in price units")
    parser.add_argument("--capital", type=float, default=10_000.0, help="Initial account capital in USD")
    parser.add_argument("--risk-pct", type=float, default=0.0025, help="Risk per trade as fraction (0.0025 = 0.25%)")
    parser.add_argument("--daily-limit", type=float, default=0.03, help="Internal daily loss limit fraction")
    parser.add_argument("--total-limit", type=float, default=0.06, help="Internal total loss limit fraction")
    parser.add_argument("--from", dest="start", default=None, help="Start date UTC (e.g. 2025-01-01)")
    parser.add_argument("--to", dest="end", default=None, help="End date UTC (e.g. 2025-12-31)")
    parser.add_argument("--drop-top-n", type=int, default=0, help="Drop N largest winning trades (outlier test)")
    parser.add_argument("--check-lookahead", action="store_true", help="Run causal invariance lookahead check only")
    parser.add_argument("--list-losers", type=int, default=0, help="Include N worst losing trades in JSON output")
    parser.add_argument("--param", action="append", default=[], help="Override module constant (KEY=VALUE)")
    args = parser.parse_args(argv)

    mod = load_strategy(args.strategy)
    _apply_param_overrides(mod, args.param)
    df = load_ohlcv(args.data, start=args.start, end=args.end)

    if args.check_lookahead:
        res = check_lookahead(mod, df)
        print(json.dumps(res, indent=2))
        return 0 if res["passed"] else 1

    signals_df = normalize_signals(mod.generate_signals(df.copy()), df.index)
    summary, trades = simulate(
        df,
        signals_df,
        initial_capital=args.capital,
        risk_per_trade_pct=args.risk_pct,
        cost_per_side=args.cost_per_side,
        daily_loss_limit_pct=args.daily_limit,
        total_loss_limit_pct=args.total_limit,
        drop_top_n=args.drop_top_n,
    )

    if args.list_losers > 0:
        losers = sorted([t for t in trades if t["pnl_usd"] < 0], key=lambda x: x["pnl_usd"])
        summary["worst_trades"] = losers[: args.list_losers]

    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
