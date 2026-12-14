# -*- coding: utf-8 -*-
"""启动脚本：python run.py [--debug]

--debug 会在当前终端显示日志；默认静默运行。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.main import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
