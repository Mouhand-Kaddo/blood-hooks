import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(os.environ.get("BLOOD_HOOKS_BIN", ROOT / "blood-hooks")).resolve()
