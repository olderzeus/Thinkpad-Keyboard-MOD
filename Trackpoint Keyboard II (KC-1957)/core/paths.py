"""工程路径定位 —— 不依赖 Qt，可被 UI 与测试共用。

项目布局：
    kc1957-desktop/
    ├─ boards/               板定义 .cfg（含 *_1957.cfg）
    ├─ profiles/            方案 JSON
    ├─ assets/logical_layouts/  键名 CSV
    ├─ app/                  PySide6 UI
    └─ core/                 纯 Python 引擎
"""

from __future__ import annotations

from pathlib import Path

# app/.. => 项目根
PROJECT_ROOT = Path(__file__).resolve().parents[1]

BOARDS_DIR = PROJECT_ROOT / "boards"
PROFILES_DIR = PROJECT_ROOT / "profiles"
LAYOUTS_DIR = PROJECT_ROOT / "assets" / "logical_layouts"


def board_path(filename: str) -> Path:
    return BOARDS_DIR / filename


def layout_path(name: str) -> Path:
    """键名表路径：name 不带扩展名时补 .csv。"""
    if not name.lower().endswith(".csv"):
        name = name + ".csv"
    return LAYOUTS_DIR / name


def available_layouts() -> list:
    """可用键名表（logical_layouts）名称列表（按字母序，不含扩展名）。"""
    return sorted(p.stem for p in LAYOUTS_DIR.glob("*.csv"))


def profile_path(filename: str) -> Path:
    return PROFILES_DIR / filename
