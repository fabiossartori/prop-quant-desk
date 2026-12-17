"""PreToolUse security hook enforcing AI agent isolation and hard guardrails.

Exits with code 2 to block policy violations before a tool runs:
1. ``guard/``, ``.claude/``, and ``.env`` / ``*.pwd`` files cannot be edited (or secrets read) by agents.
2. ``data/holdout/`` is strictly isolated to the ``breaker`` agent for single-shot Final Exam runs.
3. Independent research agents cannot read ``research/`` notes written by peer agents.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

ISOLATED_RESEARCH_AGENTS = {
    "price-researcher",
    "flow-researcher",
    "macro-researcher",
    "skeptic",
}

_PROTECTED_WRITE_RE = re.compile(
    r"(^|[\s/'\"])(src/prop_quant_desk/guard|guard|\.claude)/|(^|[\s/'\"])\.env(\b|$)",
    re.I,
)
_SECRET_READ_RE = re.compile(
    r"(^|[\s/'\"])(guard/)?(\.env|[^/\s]+\.pwd)(\b|$)",
    re.I,
)
_SHELL_FORBIDDEN_RE = re.compile(
    r"guard/\.env\b|\.env\b|risk_state|--unlock|promote\.py|prop-promote|CLIENT_SECRET",
    re.I,
)
_SHELL_MUTATION_RE = re.compile(
    r">|\b(sed|mv|rm|cp|del|erase|ren|rename|move|copy|icacls|chmod|chown|tee|truncate|ln|touch|install|dd|set-content|add-content|out-file|new-item|remove-item)\b|open\(|write_text|write_bytes",
    re.I,
)
_PROTECTED_DIR_RE = re.compile(r"(^|[\s/'\"])(src/prop_quant_desk/guard|guard|\.claude)/", re.I)
_RESEARCH_DIR_RE = re.compile(r"(^|[\s/'\"])research/", re.I)


def evaluate_tool_call(payload: dict[str, Any]) -> tuple[bool, str | None]:
    """Return ``(allowed, reason)`` for a PreToolUse JSON payload."""
    tool = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    agent = str(payload.get("agent_type") or "").strip().lower()

    target = " ".join(
        str(tool_input.get(k))
        for k in ("command", "file_path", "path", "pattern", "notebook_path")
        if tool_input.get(k)
    )
    target_norm = target.replace("\\", "/")

    # 1. Hard guardrails, agent config, and credentials are untouchable by agents
    if tool in ("Write", "Edit", "NotebookEdit") and _PROTECTED_WRITE_RE.search(target_norm):
        return False, "guard/, .claude/, and .env are human-only files."

    if tool in ("Read", "Grep", "Glob") and _SECRET_READ_RE.search(target_norm):
        return False, ".env and *.pwd files contain credentials and cannot be read by agents."

    if tool in ("Bash", "PowerShell", "Monitor"):
        if _SHELL_FORBIDDEN_RE.search(target_norm):
            return False, "Secrets, kill switch state/unlock, and promotion scripts are off-limits to agents."
        if _PROTECTED_DIR_RE.search(target_norm) and _SHELL_MUTATION_RE.search(target_norm):
            return False, "guard/ and .claude/ directories are read-only for agents."

    # 2. Holdout dataset isolation (only the breaker agent may access data/holdout/)
    if "holdout" in target_norm.lower() and agent != "breaker":
        return False, "Only the 'breaker' agent is permitted to access data/holdout/."

    # 3. Prevent groupthink across parallel researchers
    if agent in ISOLATED_RESEARCH_AGENTS and _RESEARCH_DIR_RE.search(target_norm):
        return False, "Isolated research agents cannot read notes from research/."

    return True, None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception as exc:
        print(f"BLOCKED by guard hook: invalid JSON input ({exc})", file=sys.stderr)
        return 2

    allowed, reason = evaluate_tool_call(payload)
    if not allowed:
        print(f"BLOCKED by guard hook: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
