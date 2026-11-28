"""仓库根 conftest：把仓库根放进 sys.path，让 tests 与 scripts 能 import models。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
