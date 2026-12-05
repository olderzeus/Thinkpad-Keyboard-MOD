"""按键检视器 —— PySide6。

点选键盘上的某个键后，右侧检视面板显示该键信息，并允许编辑它在当前
方案中的两类改键（对应 DESIGN.md §4）：

  (a) 普通层重映射 layer0   —— 该键改为发出另一个 HID 码；
                               设定等于键的原定义视为「不变」，不存条目，
                               下拉初始化定位到当前生效码（无自定义=原定义）
  (b) Fn 热键（第二层）     —— Fn + 此键 发出的「修饰键（0–4 个任意组合）
                               + 目标键」；目标键为媒体槽码时修饰键自动忽略。
                               类型由设定自行判定，不再提供类型选择项。

规则 2.6：第一层（layer0 有效值）为 Esc / Del / F1..F12 的按键，禁止定义
Fn 热键（此类键的 Fn 层是系统媒体键），编辑器置灰并提示。

所有编辑即时写入 ProfileManager 持有的 Profile，并发出 remap_changed(ref)
让主窗口刷新高亮 + 标记 dirty。（M1 只改数据，不碰固件。）
"""

from __future__ import annotations

from typing import List, Optional, Tuple

from PySide6 import QtCore, QtGui, QtWidgets

from app.keyboard_view import build_csv_grid
from core import fn_media
from core.board import KeyCell
from core.key_names import KeyNameTable
from core.layout import (_fn_layer_forbidden, default_code_hex,
                         effective_layer0, key_ref, same_as_default)
from core.profile import FnHotkey, Profile

# "不变" 在 CodeCombo 中的哨兵 data
_UNCHANGED = ""

# Fn 热键编辑器里被禁用的提示
_FORBIDDEN_HINT = ("此类键不允许拥有 Fn 第二层："
                   "Fn 是层键本身；Ctrl/Shift/Alt/Win 是「扩展修饰源」"
                   "（与 Fn 同按时语义固定为并入输出修饰集，若自身再定义第二层会冲突）；"
                   "Esc / Del / F1–F12 的 Fn 层是系统媒体键。")


class CodeCombo(QtWidgets.QWidget):
    """HID / 原厂媒体键选择控件：**点按钮弹出 16×16 表格选单**。

    2026-11-15 用户口径：设置对话框的列表选择要与右键菜单的表格选单一致，
    因此不再用 ``QComboBox`` 长列表，而是复用 ``app.keyboard_view.
    build_csv_grid()`` —— 同一套 16×16 坐标骨架、同一套「固件 1 字节槽」
    判据、同一组媒体格（``0xF0–0xFB`` 原厂 F1–F12 / ``0xE8–0xEC`` 播放控制）。

    对外接口保持不变：``changed`` 信号、``value()``、``set_value()``、
    ``_options``；``allow_custom=True`` 时仍保留手动输入 hex 的能力。
    旧方案里不在候选中的值由 ``set_value()`` 动态补项如实显示。
    """

    changed = QtCore.Signal()

    def __init__(self, options: List[Tuple[str, str]],
                 parent: Optional[QtWidgets.QWidget] = None,
                 allow_custom: bool = True,
                 names: Optional[KeyNameTable] = None,
                 *, allow_fn: bool = True):
        super().__init__(parent)
        self._options = list(options)  # list of (hexstr, label)
        self._allow_custom = allow_custom
        self._names = names
        self._allow_fn = allow_fn
        self._value: Optional[str] = None       # 当前 hex；None = 「不变」
        self._custom = False                    # 是否走手动输入分支
        self._menu: Optional[QtWidgets.QMenu] = None

        self._display = QtWidgets.QLineEdit()
        self._display.setReadOnly(True)
        self._display.setPlaceholderText("点右侧按钮，在 16×16 选单中选取")
        self._edit = QtWidgets.QLineEdit()
        self._edit.setPlaceholderText("0x..")
        self._edit.setMaximumWidth(72)
        self._edit.setEnabled(False)
        self._btn = QtWidgets.QToolButton()
        self._btn.setText("▾ 选单")
        self._btn.setToolTip("弹出与右键菜单一致的 16×16 表格选单")

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._display, 1)
        lay.addWidget(self._edit)
        lay.addWidget(self._btn)
        self._edit.setVisible(allow_custom)
        self._btn.clicked.connect(self._open_grid)
        self._edit.textChanged.connect(self.changed)
        self._refresh_display()

    # -- 表格选单 ----------------------------------------------------------
    def _open_grid(self) -> None:
        if self._names is None or not self.isEnabled():
            return
        menu = QtWidgets.QMenu(self)
        self._menu = menu
        labels = dict(self._options)
        if _UNCHANGED in labels:
            act = menu.addAction(labels[_UNCHANGED])
            act.triggered.connect(lambda _checked=False: self._pick(_UNCHANGED))
            menu.addSeparator()
        grid = build_csv_grid(self._names, self._value,
                              self._pick, allow_fn=self._allow_fn)
        wa = QtWidgets.QWidgetAction(menu)
        wa.setDefaultWidget(grid)
        menu.addAction(wa)
        menu.exec(QtGui.QCursor.pos())
        menu.deleteLater()
        self._menu = None

    def _pick(self, code: str) -> None:
        """表格格子 / 「不变」入口被点选。"""
        if self._menu is not None:
            self._menu.close()
        self._custom = False
        self._value = code or None
        # 候选里没有的码（理论上表格只会给出可写入项）也动态补项，
        # 保证显示与 value() 一致。
        if self._value and self._value not in dict(self._options):
            self._options.append((self._value, f"{self._value}（当前设定）"))
        self._edit.clear()
        self._edit.setEnabled(False)
        self._refresh_display()
        self.changed.emit()

    def _refresh_display(self) -> None:
        labels = dict(self._options)
        if self._custom:
            text = ""
        elif self._value is None:
            text = labels.get(_UNCHANGED, "— 不变 —")
        else:
            text = labels.get(self._value, self._value)
        blocked = QtCore.QSignalBlocker(self._display)
        try:
            self._display.setText(text)
            self._display.setToolTip(text)
        finally:
            blocked.unblock()

    # -- 对外接口 ----------------------------------------------------------
    def value(self) -> Optional[str]:
        if self._custom:
            t = self._edit.text().strip()
            if not t:
                return None
            body = t[2:] if t.lower().startswith("0x") else t
            return "0x" + body.upper() if body else None
        return self._value

    def set_value(self, hex_or_none: Optional[str]) -> None:
        """把控件初始化为给定设定值。

        若该值不在候选列表中（例如旧方案里保存的自定义码），**动态补一个
        同值选项**并如实显示，而不是静默回落「不变」。

        规范化只大写 **hex 主体**、保留小写 ``0x`` 前缀：整体 ``.upper()``
        会把 ``0x00CD`` 变成 ``0X00CD`` 回写 Profile。
        """
        raw = str(hex_or_none or "").strip()
        body = raw[2:] if raw.lower().startswith("0x") else raw
        target = "0x" + body.upper() if body else ""
        # 初始化只是「显示当前设定」，不能触发 changed → 反向写回 Profile。
        blocked_edit = QtCore.QSignalBlocker(self._edit)
        try:
            for hs, _label in self._options:
                if hs.upper() == target.upper():
                    self._value = hs or None
                    self._custom = False
                    self._edit.clear()
                    self._edit.setEnabled(False)
                    self._refresh_display()
                    return
            if self._allow_custom:
                self._custom = True
                self._value = None
                self._edit.setText(target)
                self._edit.setEnabled(True)
                self._refresh_display()
            elif target:
                label = f"{target}（当前设定）"
                self._options.append((target, label))
                self._value = target
                self._custom = False
                self._edit.clear()
                self._refresh_display()
            else:
                self._value = None
                self._custom = False
                self._edit.clear()
                self._refresh_display()
        finally:
            blocked_edit.unblock()


def _csv_options(names: KeyNameTable, *,
                 allow_fn: bool = True) -> List[Tuple[str, str]]:
    """界面候选 = Layout CSV 里**能直接写进固件 1 字节槽**的 2 位键码。

    固件的 layer0 表（@0x2CBF0 / @0x4A6FA）与 Fn 层键码表（@0x4AC00）
    每槽只有 1 字节，因此下列项不再列入候选：

    - 16 位 Consumer 用法码（``0x00CD`` / ``0x0221`` 等，根本写不进去）；
    - ``0x00–0x03`` No Event/Error*、``0xE8–0xFF`` 超界码；
    - CSV 中带 ``*`` 的 HID 保留/特殊项（``*Reserved`` / ``*Execute``…）；
    - 固件内部哨兵区 ``0xA0–0xC8`` / ``0xDB`` / ``0xDF``；
    - Fn 第二层的 ``0xAF``（Fn 是层键，生成期会拒绝）。

    判据的单一事实来源是 :func:`core.key_names.is_supported_code`。
    """
    out = [(_UNCHANGED, "— 不变 —")]
    for kid, label in names.supported_options(allow_fn=allow_fn):
        out.append((f"0x{kid:02X}", f"{label} (0x{kid:02X})"))
    return out


def _fkey_media_options() -> List[Tuple[str, str]]:
    """原厂 F1–F12 媒体候选（12 项，门 A/C 已标定为真实可用）。

    主口径单字节 ``0xF0–0xFB``（2026-12-01 21:xx）；播放控制 5 键属旧作废
    路径，本轮不提供。门 B 设计 §3.2：这 12 项通过「键码指向 0x3A–0x45 +
    复用原厂替换表」落地。
    """
    return [(fn_media.slot_hex(s.n),
             f"{fn_media.short_label(s.n)}（{fn_media.keycap_name(s.code) or s.label}）")
            for s in fn_media.MEDIA_SLOTS if s.kind == "fkey"]


def _hid_options(names: KeyNameTable, key_ids=None) -> List[Tuple[str, str]]:
    """第一层（layer0）目标：可写的 1 字节 HID 码 + 原厂 F1–F12 媒体。"""
    out = _csv_options(names, allow_fn=True)
    out.extend(_fkey_media_options())
    return out


def _all_options(names: KeyNameTable, key_ids=None) -> List[Tuple[str, str]]:
    """第二层目标：可写的 1 字节 HID 码 + 原厂 F1–F12 媒体。

    media 与 hotkey 共用同一组目标候选，区别在 kind（是否注入修饰键）。
    Fn(0xAF) 不作为第二层目标。
    """
    out = _csv_options(names, allow_fn=False)
    out.extend(_fkey_media_options())
    return out


class KeyInspector(QtWidgets.QWidget):
    """右侧检视面板。"""

    remap_changed = QtCore.Signal(str)       # 被改键的 ref
    global_changed = QtCore.Signal()

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        # 整体字体加大一号
        _f = self.font()
        _f.setPointSize(max(8, _f.pointSize() + 1))
        self.setFont(_f)
        self._cell: Optional[KeyCell] = None
        self._profile: Optional[Profile] = None
        self._names: Optional[KeyNameTable] = None
        self._fn_disabled: bool = False

        # 占位 combo（show_key 时会按板的名称表重建）
        self.cb_layer0 = CodeCombo([])
        self.cb_fn = CodeCombo([])
        self.mod_w = QtWidgets.QCheckBox("Win")
        self.mod_c = QtWidgets.QCheckBox("Ctrl")
        self.mod_a = QtWidgets.QCheckBox("Alt")
        self.mod_s = QtWidgets.QCheckBox("Shift")
        self._build_ui()

    # -- UI 构建 ------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(8, 10, 8, 8)
        root.setSpacing(8)
        root.addSpacing(22)  # 顶部留白一行

        self.lbl_title = QtWidgets.QLabel("未选择按键")
        f = self.lbl_title.font()
        f.setBold(True)
        f.setPointSize(14)
        self.lbl_title.setFont(f)
        self.lbl_info = QtWidgets.QLabel("")
        self.lbl_info.setStyleSheet("color:#64748b;")
        self.lbl_info.setWordWrap(True)
        root.addWidget(self.lbl_title)
        root.addWidget(self.lbl_info)

        # (a) 普通层重映射
        g_layer = QtWidgets.QGroupBox("普通层重映射 (layer0)")
        gl = QtWidgets.QVBoxLayout(g_layer)
        self._layer_slot = QtWidgets.QVBoxLayout()
        self._layer_slot.addWidget(self.cb_layer0)
        gl.addLayout(self._layer_slot)
        root.addWidget(g_layer)

        # (b) Fn 第二层
        g_fn = QtWidgets.QGroupBox("Fn + 此键（第二层）")
        gfn = QtWidgets.QVBoxLayout(g_fn)
        self.lbl_fn_hint = QtWidgets.QLabel("")
        self.lbl_fn_hint.setStyleSheet("color:#64748b;font-size:10px;")
        self.lbl_fn_hint.setWordWrap(True)
        gfn.addWidget(self.lbl_fn_hint)

        # 类型由设定自行判定：这里只给出判定结果的只读提示，不提供选择项。
        self.lbl_fn_auto = QtWidgets.QLabel("")
        self.lbl_fn_auto.setStyleSheet("color:#2563eb;font-size:10px;font-weight:bold;")
        self.lbl_fn_auto.setWordWrap(True)
        gfn.addWidget(self.lbl_fn_auto)

        # 修饰键（Ctrl/Alt/Win/Shift，0–4 个任意组合）
        self.mods_box = QtWidgets.QWidget()
        mods_lay = QtWidgets.QHBoxLayout(self.mods_box)
        mods_lay.setContentsMargins(0, 0, 0, 0)
        for m in (self.mod_c, self.mod_a, self.mod_w, self.mod_s):
            mods_lay.addWidget(m)
        gfn.addWidget(self.mods_box)

        self._fn_slot = QtWidgets.QVBoxLayout()
        gfn.addLayout(self._fn_slot)
        root.addWidget(g_fn)
        self.g_fn = g_fn

        # 清除此键的全部自定义（layer0 + Fn 第二层）
        self.btn_clear = QtWidgets.QPushButton("清除此键全部自定义")
        root.addWidget(self.btn_clear)

        root.addStretch(1)

        # 信号连接（稳定控件）
        for m in (self.mod_w, self.mod_c, self.mod_a, self.mod_s):
            m.toggled.connect(lambda _: self._apply_fn())
        self.btn_clear.clicked.connect(self._clear_key)

    # -- 公共 API -----------------------------------------------------------
    def reset(self) -> None:
        """清空选中态（切换板/新建方案时调用）。"""
        self._cell = None
        self._profile = None
        self._names = None
        self._fn_disabled = False
        self.lbl_title.setText("未选择按键")
        self.lbl_info.setText("")

    def show_key(self, cell: KeyCell, profile: Profile,
                 names: KeyNameTable, key_ids=None) -> None:
        self._cell = cell
        self._profile = profile
        self._names = names

        ref = key_ref(cell)
        name = names.name(cell.key_id)
        addr = "GPIO" if cell.is_gpio else f"0x{cell.address:02X}"
        self.lbl_title.setText(f"{name}  (0x{cell.key_id:02X})")
        self.lbl_info.setText(
            f"物理坐标：第 {cell.row} 行 / 第 {cell.col} 列\n"
            f"板矩阵地址：{addr}\n"
            f"方案引用键：{ref}"
        )

        # 两个选单控件都取「能直接写进固件 1 字节槽」的候选（判据集中在
        # core/key_names.is_supported_code）+ 17 项媒体键：
        # 第一层含 Fn(0xAF)，第二层排除 Fn；两者共用 16×16 表格选单。
        self._rebuild_combo_slot(self._layer_slot,
                                 _hid_options(names, key_ids),
                                 self._apply_layer0)
        self._rebuild_combo_slot(self._fn_slot,
                                 _all_options(names, key_ids), self._apply_fn)

        # 第一层初始化定位到**当前生效码**：有有效重映射则定位到该码，
        # 没有（或设定等于原定义）则定位到该键的原定义项目，而不是「— 不变 —」。
        # 这样「显示空 = 不变」的同时，下拉仍如实表明这个键实际发出的码。
        self.cb_layer0.set_value(effective_layer0(cell, profile))

        # GPIO 键不经过矩阵键码表：定义可保存，固件落地需 GPIO 注入路径，
        # 如实提示；界面不限制可选项，由用户自行判定。
        if cell.is_gpio:
            # 2026-12-05 用户决定：GPIO 键固定为 Fn，暂不允许改键。
            # 固件的 GPIO→LCtrl 注入路径（切片 B）尚未实现，先锁死 UI，
            # 避免生成“界面可改、固件不生效”的方案。
            self.cb_layer0.setEnabled(False)
            self.lbl_info.setText(
                self.lbl_info.text()
                + "\nGPIO 键固定为 Fn（暂不支持改键）。"
            )
        else:
            self.cb_layer0.setEnabled(True)

        # Fn 第二层：F1–F12 / Del / Esc 保留原厂（native），
        # Ctrl/Alt/Win/Shift/Fn 不允许定义第二层（禁用整块）。
        forbidden = _fn_layer_forbidden(cell, profile)
        self._fn_disabled = forbidden
        fn = profile.remap.fn_hotkey.get(ref)
        if forbidden:
            self._disable_fn()
        else:
            self._enable_fn()
        # 初始化只是「显示当前设定」：屏蔽信号，避免反向写回 Profile。
        boxes = (self.mod_w, self.mod_c, self.mod_a, self.mod_s)
        blockers = ([QtCore.QSignalBlocker(m) for m in boxes]
                    + [QtCore.QSignalBlocker(self.cb_fn)])
        try:
            for m in boxes:
                m.setChecked(False)
            self.cb_fn.set_value(fn.target if fn is not None else None)
            # 媒体目标忽略修饰键：即使旧方案存了 mods，界面也不回放无效勾选
            if fn is not None and not fn.is_media:
                for m, name in zip(boxes, ("Win", "Ctrl", "Alt", "Shift")):
                    m.setChecked(name in fn.mods)
            self._sync_fn_mode()
        finally:
            for b in blockers:
                b.unblock()


    # -- Fn 编辑器启用/禁用 ------------------------------------------------
    def _disable_fn(self) -> None:
        self.lbl_fn_hint.setText(_FORBIDDEN_HINT)
        self.lbl_fn_hint.setStyleSheet("color:#b45309;font-size:10px;")
        self.lbl_fn_auto.setText("此类键的第二层保留原厂定义，不可自定义。")
        self.cb_fn.setEnabled(False)
        self.mods_box.setEnabled(False)

    def _enable_fn(self) -> None:
        self.lbl_fn_hint.setText(
            "只需填「修饰键 + 目标键」：目标选原厂 F1–F12 媒体槽时自动按媒体处理，"
            "修饰键不生效；其余目标按热键处理，修饰键可任选 0–4 个（不选即单键）。"
            "F1–F12/Esc/Del 与 Ctrl/Alt/Win/Shift/Fn 不支持自定义第二层。"
            "当前仅保存配置，固件行为层实现见 docs/GATE_B_DESIGN.md。"
        )
        self.lbl_fn_hint.setStyleSheet("color:#64748b;font-size:10px;")
        self.cb_fn.setEnabled(True)
        self.mods_box.setEnabled(True)

    def _sync_fn_mode(self) -> None:
        """按目标键自行判定类型：媒体目标忽略修饰键，普通目标修饰键生效。"""
        if self._fn_disabled:
            self.lbl_fn_auto.setText("此类键的第二层保留原厂定义，不可自定义。")
            self.mods_box.setEnabled(False)
            return
        is_media = fn_media.parse_media_target(self.cb_fn.value()) is not None
        self.mods_box.setEnabled(not is_media)
        boxes = (self.mod_w, self.mod_c, self.mod_a, self.mod_s)
        if is_media:
            # 媒体目标即使勾了修饰键也不生效：直接清空，避免配置与显示不一致
            for m in boxes:
                if m.isChecked():
                    b = QtCore.QSignalBlocker(m)
                    m.setChecked(False)
                    b.unblock()
            self.lbl_fn_auto.setText("自动判定：媒体键 —— 修饰键不生效（已忽略）。")
        else:
            n = sum(1 for m in boxes if m.isChecked())
            self.lbl_fn_auto.setText(
                f"自动判定：热键 —— {n} 个修饰键生效（0 个即单键）。")

    def _rebuild_combo_slot(self, slot: QtWidgets.QLayout,
                            options, on_change) -> None:
        # 清空 slot 内现有控件（每次板切换重建）
        is_layer0 = slot is self._layer_slot
        while slot.count():
            item = slot.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        new_combo = CodeCombo(options, allow_custom=False,
                              names=self._names, allow_fn=is_layer0)
        new_combo.changed.connect(on_change)
        slot.addWidget(new_combo)
        # 记下引用（两个 slot 各一个 combo，按身份区分）
        if is_layer0:
            self.cb_layer0 = new_combo
        else:
            self.cb_fn = new_combo

    # -- 应用编辑 -----------------------------------------------------------
    def _ref(self) -> Optional[str]:
        return key_ref(self._cell) if self._cell else None

    def _apply_layer0(self) -> None:
        ref = self._ref()
        if ref is None or self._profile is None:
            return
        if self._cell is not None and self._cell.is_gpio:
            return  # GPIO 固定为 Fn，暂不允许改键
        val = self.cb_layer0.value()
        # 选「— 不变 —」或选回该键原定义，都规范化为「不存条目」，
        # 避免方案里出现「设定 == 原定义」的伪改键。
        if val is None or same_as_default(self._cell, val):
            self._profile.remap.layer0.pop(ref, None)
        else:
            self._profile.remap.layer0[ref] = val
        self.remap_changed.emit(ref)

    def _apply_fn(self) -> None:
        ref = self._ref()
        if ref is None or self._profile is None:
            return
        if self._fn_disabled:
            return  # F1–F12/Esc/Del/Ctrl/Alt/Win/Shift/Fn 禁用编辑
        # 先按目标键判定类型：媒体目标会清空无效勾选
        self._sync_fn_mode()
        mods: List[str] = []
        for box, name in ((self.mod_w, "Win"), (self.mod_c, "Ctrl"),
                          (self.mod_a, "Alt"), (self.mod_s, "Shift")):
            if box.isChecked():
                mods.append(name)
        val = self.cb_fn.value()
        # 没有目标键即视为没有第二层定义（修饰键不能单独构成第二层）
        if not val:
            self._profile.remap.fn_hotkey.pop(ref, None)
        else:
            # 类型由 target 派生，不单独保存；媒体条目的 mods 已清空
            self._profile.remap.fn_hotkey[ref] = FnHotkey(mods=mods, target=val)
        self.remap_changed.emit(ref)

    def _clear_key(self) -> None:
        ref = self._ref()
        if ref is None or self._profile is None:
            return
        self._profile.remap.layer0.pop(ref, None)
        self._profile.remap.fn_hotkey.pop(ref, None)
        self.cb_layer0.set_value(default_code_hex(self._cell)
                                 if self._cell is not None else None)
        if not self._fn_disabled:
            blockers = [QtCore.QSignalBlocker(m)
                        for m in (self.mod_w, self.mod_c, self.mod_a, self.mod_s)]
            blockers.append(QtCore.QSignalBlocker(self.cb_fn))
            try:
                for m in (self.mod_w, self.mod_c, self.mod_a, self.mod_s):
                    m.setChecked(False)
                self.cb_fn.set_value(None)
                self._sync_fn_mode()
            finally:
                for b in blockers:
                    b.unblock()
        self.remap_changed.emit(ref)

