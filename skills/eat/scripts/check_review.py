"""Check the local decisions for a verified Action Crabbing result."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from hungry_crab.action_review import main

if __name__ == "__main__":
    main()
