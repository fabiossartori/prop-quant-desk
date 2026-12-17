# Security Policy

## Scope

Security issues in `prop-quant-desk` include:
- Bypasses of the `PreToolUse` agent isolation hook (`src/prop_quant_desk/guard/hook.py`)
- Bypasses of holdout isolation (`data/holdout/`) or read-only guardrail protections
- Bypasses of the Kill Switch (`src/prop_quant_desk/guard/risk.py`) or non-interactive unlock checks
- Promotion gate escapes (`src/prop_quant_desk/guard/promote.py`)
- Silent lookahead leaks in `src/prop_quant_desk/backtest.py`

## Reporting a Vulnerability

Please do **not** open a public issue for a guardrail bypass or security vulnerability.
Instead, report it privately via GitHub Security Advisories on this repository with:
- A minimal reproduction payload or test case
- Expected vs. observed behavior
- Affected version or commit SHA

We aim to acknowledge reports within 72 hours and ship a verified regression test alongside every fix.
