"""Hardened prop-firm Kill Switch.

This module enforces hard risk boundaries outside AI agent prompts:
- Daily loss limit (Prague midnight reset) with safety margin below typical 5% prop limits
- Total loss limit from initial capital with safety margin below typical 10% prop limits
- Peak-to-trough drawdown cap
- Mandatory atomic Stop Loss and Take Profit
- Per-trade risk cap and maximum position lot cap
- Persistent lock state that requires an interactive human TTY to unlock (``--unlock``)
"""

from __future__ import annotations

import datetime
import json
import sys
import tempfile
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_INITIAL_CAPITAL = 10_000.0
MAX_DAILY_LOSS = 0.025        # 2.5% internal cap (margin below 5% prop limit)
MAX_TOTAL_LOSS = 0.060        # 6.0% internal cap (margin below 10% prop limit)
MAX_PEAK_DRAWDOWN = 0.080     # 8.0% from equity high-water mark
MAX_RISK_PER_TRADE = 0.005    # 0.50% of capital per trade
MAX_LOTS = 0.25               # Maximum lot cap for 10k reference account
MIN_REWARD_RISK = 1.5         # Minimum required reward:risk ratio for promoted bots

STATE_PATH = Path(__file__).with_name("risk_state.json")


class KillSwitchTripped(Exception):
    """Raised when a hard drawdown boundary trips the persistent kill switch."""


class OrderRejected(Exception):
    """Raised when a single order or bot configuration violates risk constraints."""


def _today_prague() -> str:
    try:
        tz = ZoneInfo("Europe/Prague")
    except ZoneInfoNotFoundError:
        tz = datetime.timezone(datetime.timedelta(hours=1))
    return datetime.datetime.now(tz).date().isoformat()


def _read_state(state_path: Path = STATE_PATH) -> dict[str, Any]:
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _write_state(state: dict[str, Any], state_path: Path = STATE_PATH) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_name(state_path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(state_path)


def guard_account(
    equity: float,
    trade_risk_usd: float,
    lots: float = 0.0,
    has_sl: bool = True,
    has_tp: bool = True,
    day_start_equity: float | None = None,
    initial_capital: float = DEFAULT_INITIAL_CAPITAL,
    today: str | None = None,
    state_path: Path = STATE_PATH,
) -> bool:
    """Validate account health and single-order risk before execution."""
    if equity <= 0 or initial_capital <= 0:
        raise KillSwitchTripped("Equity or initial capital is zero or negative.")

    today_key = today or _today_prague()
    state = _read_state(state_path)
    if state.get("locked"):
        raise KillSwitchTripped(f"Kill switch locked since {state['locked']}: {state['reason']}")

    if state.get("day") != today_key:
        state["day"] = today_key
        state["day_start_equity"] = float(day_start_equity if day_start_equity is not None else equity)

    state["peak_equity"] = max(float(state.get("peak_equity", equity)), float(equity))

    daily_loss = 1.0 - (equity / state["day_start_equity"])
    total_loss = 1.0 - (equity / initial_capital)
    peak_dd = 1.0 - (equity / state["peak_equity"])

    reason: str | None = None
    if daily_loss >= MAX_DAILY_LOSS:
        reason = f"Daily loss {daily_loss:.2%} reached internal cap {MAX_DAILY_LOSS:.1%}"
    elif total_loss >= MAX_TOTAL_LOSS:
        reason = f"Total loss {total_loss:.2%} reached internal cap {MAX_TOTAL_LOSS:.1%}"
    elif peak_dd >= MAX_PEAK_DRAWDOWN:
        reason = f"Peak drawdown {peak_dd:.2%} reached internal cap {MAX_PEAK_DRAWDOWN:.1%}"

    if reason:
        state["locked"] = datetime.datetime.now().isoformat(timespec="seconds")
        state["reason"] = reason
        _write_state(state, state_path)
        raise KillSwitchTripped(reason)

    _write_state(state, state_path)

    if not has_sl or not has_tp:
        raise OrderRejected("Orders must include both atomic Stop Loss and Take Profit.")

    max_risk_usd = min(equity, initial_capital) * MAX_RISK_PER_TRADE
    if trade_risk_usd > max_risk_usd + 1e-9:
        raise OrderRejected(
            f"Trade risk ${trade_risk_usd:.2f} exceeds cap ${max_risk_usd:.2f} ({MAX_RISK_PER_TRADE:.2%})."
        )

    if lots > MAX_LOTS + 1e-9:
        raise OrderRejected(f"Lot size {lots:.2f} exceeds cap {MAX_LOTS:.2f}.")

    return True


def validate_bot_config(cfg: dict[str, Any]) -> bool:
    """Validate a candidate bot configuration before promoting it to a preset file."""
    capital = float(cfg.get("initial_capital_usd", DEFAULT_INITIAL_CAPITAL))
    risk_pct = float(cfg.get("risk_per_trade_pct", 0.0)) / 100.0
    max_risk_usd = float(cfg.get("max_risk_usd", 0.0))
    daily_loss_usd = float(cfg.get("max_daily_loss_usd", 0.0))
    total_loss_usd = float(cfg.get("max_total_loss_usd", 0.0))
    max_lots = float(cfg.get("max_lots", 0.0))
    rr = float(cfg.get("reward_risk_ratio", 0.0))
    block_live = bool(cfg.get("block_live_account", False))

    if capital <= 0:
        raise OrderRejected("initial_capital_usd must be positive.")
    if not block_live:
        raise OrderRejected("block_live_account must start as true (validate on Demo first).")
    if risk_pct <= 0 or risk_pct > MAX_RISK_PER_TRADE + 1e-9:
        raise OrderRejected(
            f"risk_per_trade_pct ({risk_pct:.2%}) out of bounds (0 < r <= {MAX_RISK_PER_TRADE:.2%})."
        )
    if max_risk_usd <= 0 or max_risk_usd > capital * MAX_RISK_PER_TRADE + 1e-9:
        raise OrderRejected(
            f"max_risk_usd (${max_risk_usd:.2f}) exceeds cap ${capital * MAX_RISK_PER_TRADE:.2f}."
        )
    if daily_loss_usd <= 0 or (daily_loss_usd / capital) > MAX_DAILY_LOSS + 1e-9:
        raise OrderRejected(
            f"max_daily_loss_usd (${daily_loss_usd:.2f}) exceeds {MAX_DAILY_LOSS:.1%} of capital."
        )
    if total_loss_usd <= 0 or (total_loss_usd / capital) > MAX_TOTAL_LOSS + 1e-9:
        raise OrderRejected(
            f"max_total_loss_usd (${total_loss_usd:.2f}) exceeds {MAX_TOTAL_LOSS:.1%} of capital."
        )
    if max_lots <= 0 or max_lots > MAX_LOTS + 1e-9:
        raise OrderRejected(f"max_lots ({max_lots:.2f}) exceeds cap {MAX_LOTS:.2f}.")
    if rr < MIN_REWARD_RISK:
        raise OrderRejected(f"reward_risk_ratio ({rr:.2f}) below minimum {MIN_REWARD_RISK:.2f}.")
    return True


def _self_test() -> int:
    tmp_state = Path(tempfile.mkdtemp()) / "risk_state_test.json"
    guard_account(10_000, trade_risk_usd=25, lots=0.05, day_start_equity=10_000, today="2026-01-01", state_path=tmp_state)
    try:
        guard_account(9_740, trade_risk_usd=20, lots=0.05, today="2026-01-01", state_path=tmp_state)
        print("FAIL: daily loss breach did not trip kill switch")
        return 1
    except KillSwitchTripped:
        pass
    print("OK: kill switch self-test passed")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    arg = args[0] if args else ""
    if arg == "--test":
        return _self_test()
    if arg == "--status":
        print(json.dumps(_read_state(), indent=2))
        return 0
    if arg == "--unlock":
        if not sys.stdin.isatty():
            print("Refused: --unlock must be run interactively by a human in a TTY.", file=sys.stderr)
            return 1
        if input("Type UNLOCK to reset the kill switch: ").strip() != "UNLOCK":
            print("Cancelled: state unchanged.")
            return 1
        state = _read_state()
        now = datetime.datetime.now().isoformat(timespec="seconds")
        history = state.get("history", []) + [
            {"locked": state.get("locked"), "reason": state.get("reason"), "unlocked": now}
        ]
        _write_state({"history": history})
        print("Unlocked: Prague day and equity peak will reset on next guard check.")
        return 0
    print("Usage: prop-risk [--test | --status | --unlock]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
