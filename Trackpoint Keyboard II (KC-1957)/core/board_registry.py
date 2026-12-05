"""盘体注册表 —— **完全数据驱动**，不内置任何具体盘体。

设计原则
--------
- 盘体的全部信息（型号、标签、默认键名表、网格、矩阵地址、键宽）都由
  `boards/*.cfg` 按规范描述；本模块只负责**发现与解析**，不做型号判断。
- 因此新增盘体 = 往 `boards/` 放一个符合规范的 `.cfg`，无需改代码。
- 显示名取自 cfg 自身的 `[board_label]`（缺失时退 `[board_name]`，再退文件名）。
  若多个 cfg 的 label 相同，则追加文件名区分，保证下拉项唯一。

两级检查（用户口径，2026-11-14）
--------------------------------
`boards/` 下的每个 `*.cfg` 都会被列出。

1. **加载级（决定能否加载显示）**：只看 cfg 自身的**矩阵信息** ——
   解析成功、三网格对齐、`key_address` 在 16×8 内且不重复
   （`BoardDef.load_errors()`）。键宽等显示问题不参与判定。
2. **MOD 前最终检查（决定能否生成补丁固件）**：Fn/LCtrl 重复、GPIO 身份、
   GPIO 数量等「定义错误」（`BoardDef.mod_errors()`）。
   这类问题**不阻止初始加载显示**，只在执行 MOD 时阻断并提示原因。

**不比较** key_id 是否等于某个"原厂值"，也不判断与某份固件的相似度 ——
整张矩阵都可自定义，`key_id` 只是该盘体的默认值。
只有「解析失败」或「加载级矩阵信息不合规」才拒绝加载。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from core.board import BoardCfgError, BoardDef, parse_cfg
from core.paths import BOARDS_DIR


@dataclass
class BoardEntry:
    """一个可用（或解析失败）的盘体描述。"""

    filename: str
    display: str                       # 下拉里显示的名称（唯一）
    board: Optional[BoardDef] = None   # None = 解析失败
    error: Optional[str] = None        # 解析失败原因

    @property
    def ok(self) -> bool:
        """加载级合规：矩阵信息自洽即可加载显示（不看 MOD 前设计约束）。"""
        return self.board is not None and not self.board.load_errors()

    @property
    def mod_error_count(self) -> int:
        """MOD 前最终检查的错误数（不影响加载显示）。"""
        return len(self.board.mod_errors()) if self.board else 0

    @property
    def name(self) -> str:
        return self.board.board_name if self.board else Path(self.filename).stem

    @property
    def layout(self) -> str:
        return self.board.default_logical_layout if self.board else ""


_cache: Optional[List[BoardEntry]] = None


def _display_of(board: Optional[BoardDef], stem: str) -> str:
    """从 cfg 内容取显示名；取不到就用文件名。"""
    if board is None:
        return stem
    label = (board.board_label or "").strip()
    if not label:
        label = (board.board_name or "").strip()
    return label or stem


def discover(refresh: bool = False) -> List[BoardEntry]:
    """扫描 `boards/*.cfg`，返回全部盘体条目（按文件名排序）。"""
    global _cache
    if _cache is not None and not refresh:
        return _cache

    entries: List[BoardEntry] = []
    for path in sorted(BOARDS_DIR.glob("*.cfg"), key=lambda p: p.name.lower()):
        stem = path.stem
        try:
            board = parse_cfg(str(path))
            entries.append(BoardEntry(path.name, _display_of(board, stem), board))
        except (BoardCfgError, OSError, ValueError) as exc:
            entries.append(BoardEntry(path.name, stem, None, str(exc)))

    # 显示名去重：同名 cfg 追加文件名（否则下拉项会互相覆盖）
    counts: Dict[str, int] = {}
    for e in entries:
        counts[e.display] = counts.get(e.display, 0) + 1
    for e in entries:
        if counts[e.display] > 1 and e.board is not None:
            e.display = f"{e.display}  [{Path(e.filename).stem}]"

    entries.sort(key=lambda e: (e.board is None, e.display.lower()))
    _cache = entries
    return entries


def reload() -> List[BoardEntry]:
    """强制重新扫描（用户往 boards/ 放了新 cfg 后用）。"""
    return discover(refresh=True)


def display_names() -> List[str]:
    return [e.display for e in discover()]


def entry_for(display: str) -> Optional[BoardEntry]:
    for e in discover():
        if e.display == display:
            return e
    return None


def default_display() -> str:
    """默认选项：第一个**加载级合规**的盘体（显示名排序）；没有则退回第一个可解析的。"""
    entries = discover()
    for e in entries:
        if e.ok:
            return e.display
    for e in entries:
        if e.board is not None:
            return e.display
    return ""


def path_for(display: str) -> Path:
    e = entry_for(display)
    if e is None:
        raise KeyError(f"未知盘体：{display!r}")
    return BOARDS_DIR / e.filename


def file_for(display: str) -> str:
    e = entry_for(display)
    if e is None:
        raise KeyError(f"未知盘体：{display!r}")
    return e.filename


def display_for_file(filename: str) -> Optional[str]:
    """反查：文件名 → 显示名（打开方案后同步下拉用）。"""
    for e in discover():
        if e.filename == filename:
            return e.display
    return None


# 旧文件名 → 当前文件名。用户按显示名重命名过盘体文件（例如
# 45N2211_1957.cfg → 45N2211(X220).cfg），旧测试与旧方案的 board_ref
# 仍应解析到同一份 cfg，避免「文件改名 = 全线失效」。
LEGACY_CFG_ALIASES = {
    "45N2211_1957.cfg": "45N2211(X220).cfg",
    "45N2211.cfg": "45N2211(X220).cfg",
    # 0B47190 的 KC-1957 映射版本来是「Fn 在矩阵 0xC4」的那一份（sl410k）；
    # (KC1957) 那份是 Fn 走 GPIO 的变体，语义不同，所以旧名指向 (SL410K)。
    "0B47190_1957.cfg": "0B47190(SL410K).cfg",
    "0B47190.cfg": "0B47190(SL410K).cfg",
}


def resolve_cfg(filename: str) -> Path:
    """把（可能是旧名字的）cfg 文件名解析成当前存在的路径。

    顺序：原名 → ``LEGACY_CFG_ALIASES`` 映射 → 抛 ``KeyError``（附可用文件名清单）。
    """
    name = Path(filename).name
    direct = BOARDS_DIR / name
    if direct.is_file():
        return direct
    alias = LEGACY_CFG_ALIASES.get(name)
    if alias:
        p = BOARDS_DIR / alias
        if p.is_file():
            return p
    available = ", ".join(sorted(x.name for x in BOARDS_DIR.glob("*.cfg")))
    raise KeyError(f"找不到盘体 cfg：{name}（可用：{available}）")
