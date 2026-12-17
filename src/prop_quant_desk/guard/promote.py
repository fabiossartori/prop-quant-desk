"""Single human-only promotion gate for exporting approved strategies to cTrader presets.

Promotion is blocked unless:
1. The hypothesis ID exists in ``hypotheses.csv`` with status ``survived`` (or ``paper``).
2. A holdout Sharpe ratio is recorded and zero prop-firm rule violations occurred.
3. ``validate_bot_config`` in ``risk.py`` approves every risk boundary.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import json
import re
import sys
from pathlib import Path
from typing import Any

from prop_quant_desk.guard.risk import OrderRejected, validate_bot_config


class PromotionBlocked(Exception):
    """Raised when a hypothesis fails promotion eligibility checks."""


def verify_holdout_approval(hypothesis_id: str, hypotheses_csv: Path) -> dict[str, str]:
    """Verify holdout survival and clean prop-firm compliance in hypotheses.csv."""
    if not hypotheses_csv.exists():
        raise PromotionBlocked(f"Hypotheses registry not found: {hypotheses_csv}")
    with hypotheses_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=";")
        for row in reader:
            if (row.get("id") or "").strip().upper() == hypothesis_id.upper():
                status = (row.get("status") or "").strip().lower()
                holdout_sharpe = (row.get("holdout_sharpe") or "").strip()
                violated = (row.get("violated_rules") or "").strip().lower()
                if status not in ("survived", "paper"):
                    raise PromotionBlocked(
                        f"Hypothesis {hypothesis_id} has status {status!r}; only 'survived' or 'paper' may be promoted."
                    )
                if not holdout_sharpe:
                    raise PromotionBlocked(
                        f"Hypothesis {hypothesis_id} is missing a recorded holdout_sharpe."
                    )
                if violated in ("yes", "true", "1"):
                    raise PromotionBlocked(
                        f"Hypothesis {hypothesis_id} violated prop-firm rules during validation."
                    )
                return row
    raise PromotionBlocked(f"Hypothesis {hypothesis_id} not found in {hypotheses_csv}.")


def build_cbotset(cfg: dict[str, Any], hypothesis_id: str) -> dict[str, Any]:
    """Build a cTrader .cbotset JSON dictionary with BlockLiveAccount forced to True."""
    tf = str(cfg.get("timeframe", "m15"))
    return {
        "Chart": {
            "Symbol": cfg.get("symbol", "XAUUSD"),
            "Period": tf,
        },
        "Parameters": {
            "BlockLiveAccount": True,
            "InitialCapitalUsd": float(cfg["initial_capital_usd"]),
            "BotLabel": f"PROP_{hypothesis_id}_{tf.upper()}",
            "RiskPercent": float(cfg["risk_per_trade_pct"]),
            "MaxRiskUsd": float(cfg["max_risk_usd"]),
            "MaxDailyLossUsd": float(cfg["max_daily_loss_usd"]),
            "MaxTotalLossUsd": float(cfg["max_total_loss_usd"]),
            "MaxLots": float(cfg["max_lots"]),
            "RewardRiskRatio": float(cfg["reward_risk_ratio"]),
        },
    }


def render_promotion_guide(hypothesis_id: str, cfg: dict[str, Any], row: dict[str, str]) -> str:
    """Render a deployment checklist Markdown report for the promoted preset."""
    return (
        f"# Promotion Package — {hypothesis_id}\n\n"
        f"- **Timestamp:** {datetime.datetime.now().isoformat(timespec='seconds')}\n"
        f"- **Symbol / Timeframe:** {cfg.get('symbol', 'XAUUSD')} / {cfg.get('timeframe', 'm15')}\n"
        f"- **Core Rule:** {row.get('core_rule', '')}\n"
        f"- **Train Sharpe:** {row.get('train_sharpe', '')} | **Holdout Sharpe:** {row.get('holdout_sharpe', '')}\n"
        f"- **Train Max DD:** {row.get('train_max_dd', '')} | **Holdout Max DD:** {row.get('holdout_max_dd', '')}\n\n"
        f"## Guarded Parameters (Verified by risk.py)\n"
        f"- `BlockLiveAccount`: `true` (mandatory Demo / Free Trial soak test first)\n"
        f"- `InitialCapitalUsd`: `{cfg['initial_capital_usd']}`\n"
        f"- `RiskPercent`: `{cfg['risk_per_trade_pct']}%` (cap `${cfg['max_risk_usd']}`)\n"
        f"- `MaxDailyLossUsd`: `${cfg['max_daily_loss_usd']}`\n"
        f"- `MaxTotalLossUsd`: `${cfg['max_total_loss_usd']}`\n"
        f"- `MaxLots`: `{cfg['max_lots']}`\n"
        f"- `RewardRiskRatio`: `{cfg['reward_risk_ratio']}R`\n"
    )


def promote(
    config_path: Path,
    hypotheses_csv: Path,
    out_dir: Path,
    log_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Validate and optionally write the promoted preset + checklist."""
    if not config_path.exists():
        raise FileNotFoundError(f"Promotion config not found: {config_path}")
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    hypothesis_id = str(cfg.get("id", "")).strip()
    if not re.match(r"^H-\d{3,}$", hypothesis_id):
        raise PromotionBlocked(f"Invalid hypothesis ID {hypothesis_id!r}; expected format H-001.")

    row = verify_holdout_approval(hypothesis_id, hypotheses_csv)
    try:
        validate_bot_config(cfg)
    except OrderRejected as exc:
        raise PromotionBlocked(f"Kill switch rejected promotion: {exc}") from exc

    preset = build_cbotset(cfg, hypothesis_id)
    if dry_run:
        return {"dry_run": True, "hypothesis_id": hypothesis_id, "preset": preset}

    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{hypothesis_id}_{cfg.get('symbol', 'XAUUSD')}_{cfg.get('timeframe', 'm15')}"
    preset_file = out_dir / f"{stem}.cbotset"
    guide_file = out_dir / f"{stem}_GUIDE.md"
    preset_file.write_text(json.dumps(preset, indent=2), encoding="utf-8")
    guide_file.write_text(render_promotion_guide(hypothesis_id, cfg, row), encoding="utf-8")

    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log:
            log.write(
                f"{datetime.datetime.now().isoformat(timespec='seconds')} | PROMOTED {hypothesis_id} | "
                f"{preset_file.name} | risk={cfg['risk_per_trade_pct']}% | "
                f"daily=${cfg['max_daily_loss_usd']} | total=${cfg['max_total_loss_usd']}\n"
            )

    return {
        "dry_run": False,
        "hypothesis_id": hypothesis_id,
        "preset_file": str(preset_file),
        "guide_file": str(guide_file),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Human-only promotion gate for approved strategies.")
    parser.add_argument("config", help="Path to candidate promotion JSON")
    parser.add_argument("--hypotheses", default="hypotheses.csv", help="Path to hypotheses.csv")
    parser.add_argument("--out-dir", default="promoted_presets", help="Output directory for .cbotset presets")
    parser.add_argument("--log", default="logs/promotions.log", help="Audit log path")
    parser.add_argument("--dry-run", action="store_true", help="Validate without writing output files")
    args = parser.parse_args(argv)

    try:
        result = promote(
            config_path=Path(args.config),
            hypotheses_csv=Path(args.hypotheses),
            out_dir=Path(args.out_dir),
            log_path=Path(args.log),
            dry_run=args.dry_run,
        )
    except (FileNotFoundError, PromotionBlocked) as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
