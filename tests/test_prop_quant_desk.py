"""Comprehensive unit test suite for prop-quant-desk (compatible with unittest & pytest)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "examples"))

from ema_breakout_strategy import generate_signals as example_generate_signals  # noqa: E402
from generate_sample_data import generate_ohlcv  # noqa: E402
from prop_quant_desk.backtest import check_lookahead, normalize_signals, simulate  # noqa: E402
from prop_quant_desk.guard.hook import evaluate_tool_call  # noqa: E402
from prop_quant_desk.guard.promote import PromotionBlocked, promote  # noqa: E402
from prop_quant_desk.guard.risk import (  # noqa: E402
    KillSwitchTripped,
    OrderRejected,
    guard_account,
    validate_bot_config,
)


class BacktestEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.df = generate_ohlcv(bars=600, seed=7)

    def test_lookahead_passes_causal_strategy(self) -> None:
        mod = SimpleNamespace(generate_signals=example_generate_signals)
        res = check_lookahead(mod, self.df, trim_bars=100)
        self.assertTrue(res["passed"])
        self.assertEqual(res["signal_diffs"], 0)

    def test_lookahead_detects_future_peeking(self) -> None:
        def leaky_shift_strategy(df: pd.DataFrame) -> pd.DataFrame:
            # Peeks 5 bars into the future: always 1 when future bar exists, 0 on last 5 bars
            sig = df["Close"].shift(-5).notna().astype(int)
            return pd.DataFrame({"signal": sig, "sl_dist": 5.0, "tp_dist": 10.0}, index=df.index)

        res_shift = check_lookahead(SimpleNamespace(generate_signals=leaky_shift_strategy), self.df, trim_bars=100)
        self.assertFalse(res_shift["passed"])
        self.assertEqual(res_shift["signal_diffs"], 5)

        def leaky_global_mean_strategy(df: pd.DataFrame) -> pd.DataFrame:
            # Uses full-sample mean (classic lookahead leakage)
            sig = (df["Close"] > df["Close"].mean()).astype(int)
            return pd.DataFrame({"signal": sig, "sl_dist": 5.0, "tp_dist": 10.0}, index=df.index)

        res_global = check_lookahead(SimpleNamespace(generate_signals=leaky_global_mean_strategy), self.df, trim_bars=100)
        self.assertFalse(res_global["passed"])
        self.assertGreater(res_global["signal_diffs"], 0)

    def test_conservative_sl_beats_tp_intrabar(self) -> None:
        idx = pd.date_range("2026-01-05 08:00:00", periods=4, freq="1h", tz="UTC")
        df = pd.DataFrame(
            {
                "Open": [100.0, 100.0, 100.0, 100.0],
                "High": [101.0, 120.0, 101.0, 101.0],
                "Low": [99.0, 80.0, 99.0, 99.0],
                "Close": [100.0, 100.0, 100.0, 100.0],
            },
            index=idx,
        )
        signals = normalize_signals(
            pd.DataFrame({"signal": [1, 0, 0, 0], "sl_dist": [5.0] * 4, "tp_dist": [10.0] * 4}, index=idx),
            idx,
        )
        df.loc[idx[2], "High"] = 120.0
        df.loc[idx[2], "Low"] = 80.0
        _, trades = simulate(df, signals, cost_per_side=0.0)
        self.assertEqual(len(trades), 1)
        self.assertEqual(trades[0]["reason"], "SL")
        self.assertLess(trades[0]["pnl_usd"], 0)

    def test_drop_top_n_removes_best_winners(self) -> None:
        signals = normalize_signals(example_generate_signals(self.df), self.df.index)
        base_summary, base_trades = simulate(self.df, signals, cost_per_side=0.35)
        self.assertGreater(base_summary["trades"], 3)
        trimmed_summary, _ = simulate(self.df, signals, cost_per_side=0.35, drop_top_n=2)
        self.assertEqual(trimmed_summary["trades"], len(base_trades) - 2)
        self.assertLessEqual(trimmed_summary["net_profit_usd"], base_summary["net_profit_usd"])

    def test_daily_drawdown_breach_locks_day(self) -> None:
        idx = pd.date_range("2026-01-05 08:00:00", periods=6, freq="1h", tz="UTC")
        df = pd.DataFrame(
            {
                "Open": [100.0, 100.0, 90.0, 90.0, 90.0, 90.0],
                "High": [101.0, 101.0, 91.0, 91.0, 91.0, 91.0],
                "Low": [99.0, 99.0, 50.0, 89.0, 89.0, 89.0],
                "Close": [100.0, 100.0, 90.0, 90.0, 90.0, 90.0],
            },
            index=idx,
        )
        signals = normalize_signals(
            pd.DataFrame({"signal": [1, 0, 1, 0, 0, 0], "sl_dist": [5.0] * 6, "tp_dist": [10.0] * 6}, index=idx),
            idx,
        )
        summary, _ = simulate(df, signals, risk_per_trade_pct=0.02, daily_loss_limit_pct=0.03, cost_per_side=0.0)
        self.assertTrue(summary["breached_daily_limit"])


class KillSwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp_dir.name) / "risk_state.json"

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_safe_order_passes(self) -> None:
        ok = guard_account(
            10_000,
            trade_risk_usd=25,
            lots=0.05,
            day_start_equity=10_000,
            today="2026-01-01",
            state_path=self.state_path,
        )
        self.assertTrue(ok)

    def test_missing_sl_or_oversized_risk_rejected(self) -> None:
        with self.assertRaises(OrderRejected):
            guard_account(10_000, trade_risk_usd=20, lots=0.05, has_sl=False, today="2026-01-01", state_path=self.state_path)
        with self.assertRaises(OrderRejected):
            guard_account(10_000, trade_risk_usd=75, lots=0.05, today="2026-01-01", state_path=self.state_path)

    def test_daily_loss_locks_persistently_across_days(self) -> None:
        guard_account(10_000, trade_risk_usd=20, lots=0.05, day_start_equity=10_000, today="2026-01-01", state_path=self.state_path)
        with self.assertRaises(KillSwitchTripped):
            guard_account(9_740, trade_risk_usd=20, lots=0.05, today="2026-01-01", state_path=self.state_path)
        with self.assertRaises(KillSwitchTripped):
            guard_account(10_200, trade_risk_usd=20, lots=0.05, today="2026-01-02", state_path=self.state_path)

    def test_bot_config_validation(self) -> None:
        valid_cfg = {
            "initial_capital_usd": 10_000,
            "risk_per_trade_pct": 0.25,
            "max_risk_usd": 25,
            "max_daily_loss_usd": 150,
            "max_total_loss_usd": 600,
            "max_lots": 0.15,
            "reward_risk_ratio": 2.0,
            "block_live_account": True,
        }
        self.assertTrue(validate_bot_config(valid_cfg))

        unsafe_cfg = dict(valid_cfg, block_live_account=False)
        with self.assertRaises(OrderRejected):
            validate_bot_config(unsafe_cfg)


class SecurityHookTests(unittest.TestCase):
    def test_blocks_guard_edits_and_env_reads(self) -> None:
        allowed, _ = evaluate_tool_call({"tool_name": "Edit", "tool_input": {"file_path": "guard/risk.py"}})
        self.assertFalse(allowed)

        allowed, _ = evaluate_tool_call({"tool_name": "Read", "tool_input": {"file_path": "guard/.env"}})
        self.assertFalse(allowed)

        allowed, _ = evaluate_tool_call({"tool_name": "Bash", "tool_input": {"command": "python risk.py --unlock"}})
        self.assertFalse(allowed)

    def test_enforces_holdout_isolation(self) -> None:
        allowed, _ = evaluate_tool_call(
            {"tool_name": "Read", "agent_type": "critic", "tool_input": {"file_path": "data/holdout/XAUUSD.csv"}}
        )
        self.assertFalse(allowed)

        allowed, _ = evaluate_tool_call(
            {"tool_name": "Read", "agent_type": "breaker", "tool_input": {"file_path": "data/holdout/XAUUSD.csv"}}
        )
        self.assertTrue(allowed)

    def test_enforces_research_agent_isolation(self) -> None:
        allowed, _ = evaluate_tool_call(
            {"tool_name": "Read", "agent_type": "skeptic", "tool_input": {"file_path": "research/price.md"}}
        )
        self.assertFalse(allowed)

        allowed, _ = evaluate_tool_call(
            {"tool_name": "Read", "agent_type": "critic", "tool_input": {"file_path": "research/price.md"}}
        )
        self.assertTrue(allowed)


class PromotionGateTests(unittest.TestCase):
    def test_promotes_only_verified_survivors(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hyp_csv = root / "hypotheses.csv"
            hyp_csv.write_text(
                "id;date;symbol;timeframe;core_rule;status;train_sharpe;holdout_sharpe;train_max_dd;holdout_max_dd;violated_rules;notes\n"
                "H-001;2026-01-10;XAUUSD;h1;EMA breakout;survived;1.20;0.95;2.1%;2.4%;no;ok\n"
                "H-002;2026-01-11;XAUUSD;h1;Bad idea;dead;0.40;;5.5%;;yes;failed\n",
                encoding="utf-8",
            )
            cfg_ok = root / "H-001.json"
            cfg_ok.write_text(
                json.dumps(
                    {
                        "id": "H-001",
                        "symbol": "XAUUSD",
                        "timeframe": "h1",
                        "initial_capital_usd": 10_000,
                        "risk_per_trade_pct": 0.25,
                        "max_risk_usd": 25,
                        "max_daily_loss_usd": 200,
                        "max_total_loss_usd": 600,
                        "max_lots": 0.15,
                        "reward_risk_ratio": 2.0,
                        "block_live_account": True,
                    }
                ),
                encoding="utf-8",
            )
            res = promote(cfg_ok, hyp_csv, root / "out", log_path=root / "promotions.log", dry_run=False)
            self.assertTrue(Path(res["preset_file"]).exists())
            self.assertTrue(Path(res["guide_file"]).exists())

            cfg_dead = root / "H-002.json"
            cfg_dead.write_text(cfg_ok.read_text(encoding="utf-8").replace("H-001", "H-002"), encoding="utf-8")
            with self.assertRaises(PromotionBlocked):
                promote(cfg_dead, hyp_csv, root / "out")


if __name__ == "__main__":
    unittest.main()
