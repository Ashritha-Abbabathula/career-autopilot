"""Run the bot with no window, writing to out/bot.log. Used by the Windows scheduled task (pythonw)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
(ROOT / "out").mkdir(exist_ok=True)
log = open(ROOT / "out" / "bot.log", "a", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr = log

from ca.run import main  # noqa: E402

raise SystemExit(main())
