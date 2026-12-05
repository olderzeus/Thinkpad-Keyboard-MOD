"""按键设置对话框 —— 点击键帽弹出，承载 KeyInspector 的编辑界面。

- 复用 `app.key_inspector.KeyInspector` 的全部编辑逻辑；
- 对话框信息字体较当前增大一倍（FONT_FACTOR=2）；
- OK 保留改动，Cancel / 关闭 还原到打开前的状态（快照回滚）。
"""

from __future__ import annotations

from typing import Optional

from PySide6 import QtWidgets

from core.board import KeyCell
from core.key_names import KeyNameTable
from core.layout import key_ref
from core.profile import Profile

from app.key_inspector import KeyInspector

FONT_FACTOR = 1.5  # 字体较当前增大（1.5 倍）


class KeySettingsDialog(QtWidgets.QDialog):
    """单个按键的设置弹窗。"""

    def __init__(self, cell: KeyCell, profile: Profile,
                 names: KeyNameTable, parent: Optional[QtWidgets.QWidget] = None,
                 board=None):
        super().__init__(parent)
        self._cell = cell
        self._profile = profile
        self._ref = key_ref(cell)
        self.setWindowTitle(
            f"按键设置 — {names.name(cell.key_id)} (0x{cell.key_id:02X})")

        # 取消时回滚用的快照
        self._snap_l0 = profile.remap.layer0.get(self._ref)
        self._snap_fn = profile.remap.fn_hotkey.get(self._ref)
        self.modified = False

        key_ids = None
        if board is not None:
            key_ids = {c.key_id for c in board.present_keys()
                       if c.key_id is not None}
        self.inspector = KeyInspector(self)
        self.inspector.show_key(cell, profile, names, key_ids)
        self._scale_fonts(self.inspector)
        self.inspector.remap_changed.connect(self._on_changed)
        self.inspector.global_changed.connect(self._on_changed)

        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.inspector)

        btns = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel,
            self)
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        bf = btns.font()
        bf.setPointSize(max(9, int(round(bf.pointSize() * FONT_FACTOR))))
        btns.setFont(bf)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(scroll, 1)
        lay.addWidget(btns)
        self.resize(720, 800)

    # -- 字体放大一倍 -------------------------------------------------------
    def _scale_fonts(self, ins: KeyInspector) -> None:
        f = ins.font()
        f.setPointSize(max(9, int(round(f.pointSize() * FONT_FACTOR))))
        ins.setFont(f)
        tf = ins.lbl_title.font()
        tf.setPointSize(max(12, int(round(tf.pointSize() * FONT_FACTOR))))
        ins.lbl_title.setFont(tf)
        ss = ins.lbl_fn_hint.styleSheet().replace(
            "font-size:10px;", f"font-size:{int(round(10 * FONT_FACTOR))}px;")
        ins.lbl_fn_hint.setStyleSheet(ss)

    def _on_changed(self, *_args) -> None:
        self.modified = True

    # -- 结果处理 -----------------------------------------------------------
    def done(self, r: int) -> None:  # noqa: N802 (Qt 覆写)
        if r != QtWidgets.QDialog.Accepted:
            self._restore()
        super().done(r)

    def _restore(self) -> None:
        p, ref = self._profile, self._ref
        if self._snap_l0 is None:
            p.remap.layer0.pop(ref, None)
        else:
            p.remap.layer0[ref] = self._snap_l0
        if self._snap_fn is None:
            p.remap.fn_hotkey.pop(ref, None)
        else:
            p.remap.fn_hotkey[ref] = self._snap_fn
