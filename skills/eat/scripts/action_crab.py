"""Invoke the installed plugin's transport without a CLI or a local analysis environment."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from hungry_crab.action_transport import main  # noqa: E402

if __name__ == "__main__":
    main()
