# Prop Quant Desk

**Hardened multi-agent quantitative research desk with AI agent guardrails, strict holdout isolation, zero-lookahead bar-by-bar backtesting, and an interactive-only prop-firm kill switch.**

> **Disclaimer:** This repository is research and risk-engineering software for educational and simulation use. It is **not** financial advice, does not execute live orders, and makes no performance guarantees.

## Why This Exists

When using coding agents (OpenAI Codex, Claude Code, Antigravity) for quantitative trading research, the biggest risks are not syntax bugs—they are **silent methodological leaks**:
- Agents peeking at holdout data and overfitting parameters to out-of-sample sets
- Lookahead bias hidden inside vectorized indicator code
- Agents relaxing risk rules or unlocking kill switches to make a strategy "pass"
- Ignoring prop-firm daily drawdown resets (e.g., midnight `Europe/Prague`) or intrabar SL/TP order

`prop-quant-desk` enforces those boundaries **in code and tool hooks**, not only in prompts.

## Architecture

```text
prop-quant-desk/
├── src/prop_quant_desk/
│   ├── backtest.py          # Zero-lookahead bar-by-bar engine (t -> t+1 open, Prague day reset)
│   └── guard/
│       ├── risk.py          # Persistent Kill Switch (human TTY-only --unlock) & bot config validator
│       ├── promote.py       # Single promotion gate (requires holdout survival + risk.py sign-off)
│       └── hook.py          # PreToolUse security hook (holdout isolation + read-only guardrails)
├── .claude/
│   ├── settings.json        # Deny rules + PreToolUse hook wiring
│   ├── hooks/guard.py       # Hook entrypoint
│   └── agents/              # Isolated agent specs (skeptic, breaker, critic)
├── examples/
│   ├── generate_sample_data.py
│   └── ema_breakout_strategy.py
├── tests/
│   └── test_prop_quant_desk.py
└── AGENTS.md                # Operating contract for Codex / coding agents
```

## Key Features

- **Zero-Lookahead Engine (`backtest.py`)**:
  - Signals generated on bar `t` execute on bar `t + 1` open.
  - Mandatory SL and TP; conservative intrabar fill assumption (SL triggers before TP if both touch in the same bar).
  - Prop-firm daily loss tracking anchored to `Europe/Prague` midnight with intrabar floating worst-case equity checks.
  - Built-in stress tests: `--check-lookahead`, doubled execution costs, `--drop-top-n`, and `--param KEY=VALUE` sensitivity sweeps.
- **Hardened Kill Switch (`guard/risk.py`)**:
  - Enforces internal margins below typical prop limits (2.5% daily, 6.0% total, 8.0% peak DD, 0.50% max trade risk).
  - Persists lock state across calendar days and refuses non-TTY `--unlock` calls from automated agents.
- **AI Agent Security Hook (`guard/hook.py`)**:
  - Blocks agents from modifying `guard/` or `.claude/`, reading `.env`/`*.pwd`, or calling `--unlock` / `promote.py`.
  - Restricts `data/holdout/` exclusively to the `breaker` agent and prevents cross-reading across parallel research agents.
- **Promotion Gate (`guard/promote.py`)**:
  - Exports `.cbotset` presets with `BlockLiveAccount = true` only when `hypotheses.csv` proves holdout survival with zero rule breaches.

## Quickstart

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# 1. Generate synthetic 70/30 train/holdout OHLCV data
python examples/generate_sample_data.py

# 2. Verify zero lookahead on the example strategy
prop-backtest --strategy examples/ema_breakout_strategy.py \
              --data data/train/SAMPLE_H1.csv \
              --check-lookahead

# 3. Run normal & doubled-cost backtests + outlier removal
prop-backtest --strategy examples/ema_breakout_strategy.py \
              --data data/train/SAMPLE_H1.csv \
              --cost-per-side 0.35

prop-backtest --strategy examples/ema_breakout_strategy.py \
              --data data/train/SAMPLE_H1.csv \
              --cost-per-side 0.70 \
              --drop-top-n 5

# 4. Run kill switch self-test and full test suite
prop-risk --test
pytest -v
```

## Contributing & Security

- Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.
- Report guardrail bypasses or security issues privately per [SECURITY.md](SECURITY.md).

## License

MIT License — see [LICENSE](LICENSE).
