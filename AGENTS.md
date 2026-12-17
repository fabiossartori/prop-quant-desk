# Prop Quant Desk — Agent Operating Contract

This repository implements a hardened multi-agent quantitative research workflow designed to **falsify weak trading ideas quickly** before any configuration is promoted to a demo or prop-firm environment.

## Non-Negotiable Rules
1. **Human-only execution & promotion:** Agents never send live orders and never run `prop-promote` or `prop-risk --unlock`.
2. **Read-only guardrails:** `src/prop_quant_desk/guard/`, `.claude/`, and `.env` files are strictly off-limits for agent edits.
3. **Holdout isolation:** Research and critic agents work exclusively on `data/train/`. Only the `breaker` agent may touch `data/holdout/`, and at most **once per hypothesis** after explicit human sign-off (`FINAL EXAM`).
4. **Institutional memory:** Every hypothesis gets a sequential ID (`H-001`, `H-002`, ...) logged in `hypotheses.csv` before the first backtest.
5. **Conservative backtesting:** Signals on bar `t` execute on bar `t + 1` open; SL and TP are mandatory; if both hit intrabar, SL executes first; daily loss resets at midnight `Europe/Prague`.

## Pre-Registered Acceptance Gates
- **Train (normal cost):** Sharpe >= `0.70`, Profit Factor >= `1.25`, trades >= `60`, Max DD <= `6.0%`, worst Prague day <= `3.0%`.
- **Train (doubled cost):** Sharpe >= `0.40`, Profit Factor >= `1.10`.
- **Robustness:** Three chronological terciles without prop breach, `+/-20%` parameter perturbation without >50% Sharpe collapse, positive net profit after `--drop-top-n 10`, maximum 3 free parameters.
- **Rewrites:** Maximum 3 single-rule rewrites per hypothesis; on the 4th failure the hypothesis dies permanently.
- **Holdout (single shot):** Sharpe >= `0.40` at doubled cost, >= `50%` of train Sharpe, zero daily/total rule breaches.
