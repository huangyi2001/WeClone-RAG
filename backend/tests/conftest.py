"""pytest 公共配置：把 backend 目录加入 sys.path，保证无需设置 PYTHONPATH 也能导入 app 包。"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
