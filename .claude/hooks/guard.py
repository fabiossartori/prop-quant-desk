"""Claude Code PreToolUse entrypoint forwarding to prop_quant_desk.guard.hook."""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from prop_quant_desk.guard.hook import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
