# Contributing to Prop Quant Desk

Contributions that strengthen backtesting accuracy, guardrail enforcement, agent isolation, or test coverage are welcome.

## Development Setup

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest -v
```

## Guidelines

1. **Preserve conservative assumptions:** Never weaken SL-before-TP intrabar ordering, `t -> t+1` execution causality, or holdout isolation.
2. **Test every guardrail change:** Any change to `backtest.py`, `risk.py`, `promote.py`, or `hook.py` must include unit tests covering both allowed and blocked paths.
3. **Zero secrets or live credentials:** Never commit broker tokens, `.env` files, or proprietary live account IDs.
4. **Small focused PRs:** Keep each PR scoped to one feature, bug fix, or security hardening improvement.
