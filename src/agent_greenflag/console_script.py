"""Where the installed `greenflag` console script lives, for code that runs it as a subprocess."""

from __future__ import annotations

import sys
from pathlib import Path

CONSOLE_SCRIPT = Path(sys.executable).with_name("greenflag")
