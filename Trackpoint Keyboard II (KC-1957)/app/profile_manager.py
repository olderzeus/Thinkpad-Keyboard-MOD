"""方案管理器 —— 维护当前 Profile 实例、文件路径与 dirty 状态。

UI 在「改键」「保存」时通过本管理器读写，避免把状态散落到主窗口各处。
（M1 仅做方案存取，不含固件改写；改写在 M2。）
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6 import QtCore

from core.profile import Profile, ProfileError


class ProfileManager(QtCore.QObject):
    """包裹当前 Profile + 元数据。"""

    # 方案被替换/重新加载（UI 应据此刷新检视面板与键盘高亮）
    changed = QtCore.Signal()
    # dirty 状态变化（UI 刷新状态栏的 * 标记）
    dirty_changed = QtCore.Signal(bool)
    # 加载/保存出错
    error = QtCore.Signal(str)

    def __init__(self, parent: Optional[QtCore.QObject] = None):
        super().__init__(parent)
        self.profile: Optional[Profile] = None
        self.path: Optional[str] = None
        self._dirty = False

    # -- 生命周期 -----------------------------------------------------------
    def new(self, board_ref: str, name: str = "未命名方案") -> None:
        self.profile = Profile.create_default(name, board_ref)
        self.path = None
        self._set_dirty(False)
        self.changed.emit()

    def load(self, path: str) -> None:
        try:
            self.profile = Profile.load(path)
        except ProfileError as exc:
            self.error.emit(f"方案加载失败：{exc}")
            return
        self.path = path
        self._set_dirty(False)
        self.changed.emit()

    def save(self, path: Optional[str] = None) -> bool:
        if self.profile is None:
            self.error.emit("没有可保存的方案")
            return False
        if path:
            self.path = path
        if not self.path:
            self.error.emit("请先指定保存路径（另存为）")
            return False
        try:
            self.profile.save(self.path)
        except ProfileError as exc:
            self.error.emit(f"方案保存失败：{exc}")
            return False
        self._set_dirty(False)
        return True

    @property
    def name(self) -> str:
        return self.profile.name if self.profile else ""

    @property
    def board_ref(self) -> str:
        return self.profile.board_ref if self.profile else ""

    @property
    def dirty(self) -> bool:
        return self._dirty

    def mark_dirty(self) -> None:
        self._set_dirty(True)

    def _set_dirty(self, v: bool) -> None:
        if self._dirty != v:
            self._dirty = v
            self.dirty_changed.emit(v)

    @staticmethod
    def default_save_dir() -> str:
        return str(Path(__file__).resolve().parents[1] / "profiles")
