"""键盘渲染视图 —— PySide6。

按 core.layout.compute_layout 的逐行布局，把 BoardDef 渲染成可点击的键盘。

布局要点（对照物理键盘）：
- 每行按键**绝对定位**（core.layout.compute_layout 已给出 x/px）：
  key_width 为键帽宽度，**键间等距 4px、行间等距 4px**（`KEY_GAP_PX` /
  `ROW_GAP_PX`）；每行由**最宽的槽（变长键）**吸收与基准宽的差值，
  各行左边界 x=0 对齐、右边界对齐到同一**公共宽度 W**（= 最宽那一行），从而：
    * 空槽占位的空白宽度被保留，布局工整；
    * 超过 1 个标准宽的按键（如 Space/Enter）其右侧键按完整宽度 + 4px
      顺延，不会重叠；
    * 末行（方向键）与上方各行右边界齐平。
- 每键恒定渲染**四行**，分上下两个半区（2026-11-30 用户口径）：
    ── 上半区：第一层 ──
       行1 默认键名（有 layer0 重映射时转灰）；
       行2 重映射键名（蓝 #60a5fa；无重映射时为**空**，不显示占位符）。
    ── 下半区：Fn 层（更深底 #0b1220）──
       行3 Fn 目标键 / 媒体名（无有效第二层定义时为**空**）；
       行4 修饰块 w/c/a/^（按 cap 宽等比扩宽、左右 stretch 居中，激活反底橙 #f59e0b）。
   第一层有效值命中 F1–F12/Esc/Del/Ctrl/Alt/Win/Shift/Fn 时，Fn 层整块
   置灰：底 #2c323b / 文字 #6b7280，行3「不支持」、行4「第二层」，
   两行均**非加粗**且不叠加额外底色（与第三行同底 #2c323b）。
   四行固定等高，任何内容组合下都保持按键间等高对齐。
- GPIO 键（cfg 中 key_address=0xFF）：外框与上半区保留醒目紫色调 + 亮紫边框，
  与普通矩阵键一眼可区分；Fn 半区仍按上面的深色/禁用色口径。
- 空槽不绘制（仅保留宽度占位）。
"""

from __future__ import annotations

from typing import List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from core import fn_media
from core.board import BoardDef, KeyCell
from core.key_names import KeyNameTable, unsupported_reason
from core.layout import (
    ROW_H,
    ROW_GAP_PX,
    _fn_layer_forbidden,
    board_pixel_width,
    compute_layout,
    effective_layer0,
    is_overridden,
    key_ref,
    keycap_display,
)
from core.profile import Profile

_ACCENT = "#2563eb"      # 蓝：已改键
_SELECT = "#f59e0b"      # 橙：选中
_CAP_BG = "#16212e"      # 键帽衬底（两个方框之间的边框/间隙，比方框暗）
_CAP_BG_SEL = "#1e2c3d"  # 选中态衬底
_CAP_BORDER = "#3a4a60"

# 键帽四行：行1/行2 属第一层半区，行3/行4 属 Fn 层半区。
# 行1 默认键（被 layer0 重映射则转灰）；行2 重映射键名（蓝）。
_L0_AREA_BG = "#27354a"        # 上半区（第一层）
_L0_AREA_BG_SEL = "#31425c"    # 上半区：选中态再提亮
_L0_TEXT = "#eaf1fa"           # 行1：未改键的默认键名
_L0_TEXT_MUTED = "#6b7280"     # 行1：已改键 → 原定义转灰
_REMAP_TEXT = "#60a5fa"        # 行2：重映射键名（用户指定蓝）
_L0_TEXT_OFF = "#64748b"       # 行2：无重映射时的「—」

# 下半区 Fn 层：更深底；行4 的 w/c/a/^ 块按 cap 宽缩放，激活反底橙。
_FN_AREA_BG = "#0b1220"        # Fn 层底色（用户指定）
_FN_AREA_BORDER = "#1f2937"
_FN_TEXT = "#e5e7eb"           # 行3：目标键 / 媒体名
_FN_TEXT_MUTED = "#64748b"     # 行3：无目标时的「—」
_FN_DISABLED_BG = "#2c323b"    # 禁用态 Fn 层底色（用户指定）
_FN_DISABLED_TEXT = "#6b7280"  # 禁用态文字（用户指定）
_FN_DISABLED_BLOCK = "#3b424c" # 禁用态块（用户指定）
_MOD_BLOCK_BG = "#3b424c"      # 未激活的修饰块
_MOD_BLOCK_TEXT = "#94a3b8"
_MOD_ACTIVE_BG = "#f59e0b"     # 激活修饰块：反底橙（用户指定）
_MOD_ACTIVE_TEXT = "#0b1220"   # 激活修饰块：深色字
class _ModBlock(QtWidgets.QLabel):
    """第四行修饰块：可点击，单击即切换该修饰键的开关状态。"""

    clicked = QtCore.Signal(str)

    def __init__(self, name: str, text: str, parent=None):
        super().__init__(text, parent)
        self._mod_name = name
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setToolTip(f"{name}：单击切换开关")

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self.clicked.emit(self._mod_name)
        event.accept()


_MOD_LABELS = (("Win", "w"), ("Ctrl", "c"), ("Alt", "a"), ("Shift", "^"))

# GPIO 键（独立 GPIO、不经过 16×8 矩阵）专用醒目配色。
# 外框和第一层半区保留紫色识别；Fn 半区统一用 #0b1220 / 禁用灰。
_GPIO_BG = "#4a2a63"           # 键帽衬底
_GPIO_BG_SEL = "#5c3578"
_GPIO_BORDER = "#e9d5ff"       # 亮紫边框（2px，最醒目的识别特征）
_GPIO_L0_BG = "#3a2150"        # 第一层半区：暗紫
_GPIO_L0_BG_SEL = "#4a2a64"

# 16×16 表格尺寸（2026-11-15 用户口径：字体 +33%、宽度 +25%）。
# 高度同步放大，避免大字号被 21px 格子裁掉。
_GRID_FONT_BASE_PT = 7.0
GRID_FONT_PT = round(_GRID_FONT_BASE_PT * 1.33, 2)      # 9.31 pt
GRID_CELL_W = 63                                        # 50 × 1.25 = 62.5 → 63
GRID_CELL_H = 26                                        # 21 × 1.25 ≈ 26
GRID_AXIS_W, GRID_AXIS_H = 28, 24                       # 22 / 18 同步放大
_MEDIA_CELL_BG = "#1e3a5f"     # 原厂媒体槽：蓝紫，和普通键码格区分
_MEDIA_CELL_BORDER = "#3b6ea5"


def build_csv_grid(names: KeyNameTable, current_hex: Optional[str],
                   on_pick, grid_parent: Optional[QtWidgets.QWidget] = None,
                   *, allow_fn: bool = True, allow_media: bool = True
                   ) -> QtWidgets.QWidget:
    """把 Layout CSV 的 0x00–0xFF 排成 16×16 矩阵（保留坐标骨架）。

    - 行 = 高半字节、列 = 低半字节；第 0 行/列为 0–F 坐标标签。
    - **只提供能写进固件、且在本工具支持范围内真正生效的码**：其余格子置灰禁用、
      不连接点击，tooltip 给出具体原因（判据见 ``core/key_names.unsupported_reason``）。
    - **媒体格**：``allow_media=True``（默认）提供原厂 F1–F12 媒体槽
      （``0xF0–0xFB`` 共 12 项，门 A/C 已标定可用）。播放控制 5 键
      （``0xE8–0xEC``）属旧作废路径，不提供。
    - ``allow_fn=False``（Fn 第二层）额外禁用 0xAF(Fn)。
    - ``current_hex`` 对应的格子加橙色高亮。
    - 点击有效格子回调 ``on_pick("0xXX")``。

    抽成模块级函数便于 headless 单测（无需弹出模态菜单）。
    """
    host = QtWidgets.QWidget(grid_parent)
    lay = QtWidgets.QGridLayout(host)
    lay.setContentsMargins(4, 4, 4, 4)
    lay.setSpacing(1)

    def axis_label(text: str) -> QtWidgets.QLabel:
        lab = QtWidgets.QLabel(text)
        lab.setAlignment(QtCore.Qt.AlignCenter)
        f = lab.font()
        f.setPointSizeF(GRID_FONT_PT)
        f.setBold(True)
        lab.setFont(f)
        lab.setStyleSheet("color:#94a3b8;")
        lab.setFixedSize(GRID_AXIS_W, GRID_AXIS_H)
        return lab

    lay.addWidget(axis_label(""), 0, 0)
    for c in range(16):
        lay.addWidget(axis_label(f"{c:X}"), 0, c + 1)
    for r in range(16):
        lay.addWidget(axis_label(f"{r:X}0"), r + 1, 0)

    cur = -1
    if current_hex:
        # 4 位槽码 / 8 个 Consumer 别名 → 对应的单字节标记格
        slot = fn_media.parse_media_target(current_hex)
        if slot is not None:
            cur = slot.marker
        else:
            # 仅 2 位键盘页码属于本 16×16 矩阵；其它 16 位码是另一套地址空间
            body = str(current_hex)
            body = body[2:] if body.lower().startswith("0x") else body
            if len(body) <= 2:
                try:
                    cur = int(body, 16)
                except ValueError:
                    cur = -1

    opts = dict(names.csv_options())
    for r in range(16):
        for c in range(16):
            kid = r * 16 + c
            slot = fn_media.slot_by_marker(kid) if allow_media else None
            # 只放行原厂 F1–F12 媒体（12 项）；播放控制 5 键属旧作废路径
            media = slot if (slot is not None and slot.kind == "fkey") else None
            full = opts.get(kid, f"(0x{kid:02X})")
            named = not full.startswith("(")
            short = (full[:5] if len(full) > 5 else full) if named else full
            reason = unsupported_reason(kid, names, allow_fn=allow_fn)
            supported = media is not None or not reason
            btn = QtWidgets.QToolButton(host)
            if media is not None:
                btn.setText(fn_media.grid_label(media.n))
                btn.setToolTip(fn_media.media_tooltip(media))
                pick = fn_media.slot_hex(media.n)   # 主口径 2 位 0xF0..0xFB
            else:
                btn.setText(short)
                btn.setToolTip(
                    (f"{full} (0x{kid:02X})" if named
                     else f"无显示内容 (0x{kid:02X})") if supported
                    else f"固件不支持 (0x{kid:02X})：{reason}")
                pick = f"0x{kid:02X}"
            btn.setFixedSize(GRID_CELL_W, GRID_CELL_H)
            f = btn.font()
            f.setPointSizeF(GRID_FONT_PT)
            btn.setFont(f)
            btn.setEnabled(supported)
            if not supported:
                # 保留格子以便看坐标，但不可点：界面上不再有「选了却生成不了」的项
                btn.setStyleSheet(
                    "QToolButton{background:#111827;color:#4b5563;"
                    "border:1px solid #1f2937;border-radius:2px;}")
            elif kid == cur:
                btn.setStyleSheet(
                    "QToolButton{background:#f59e0b;color:#0b1220;"
                    "border:1px solid #fde68a;border-radius:2px;font-weight:bold;}")
            elif media is not None:
                btn.setStyleSheet(
                    f"QToolButton{{background:{_MEDIA_CELL_BG};color:#dbeafe;"
                    f"border:1px solid {_MEDIA_CELL_BORDER};border-radius:2px;}}"
                    "QToolButton:hover{background:#2c5282;}")
            elif named:
                btn.setStyleSheet(
                    "QToolButton{background:#243042;color:#e2e8f0;"
                    "border:1px solid #334155;border-radius:2px;}"
                    "QToolButton:hover{background:#3b4c66;}")
            else:
                btn.setStyleSheet(
                    "QToolButton{background:#1b2431;color:#94a3b8;"
                    "border:1px solid #2b3746;border-radius:2px;}"
                    "QToolButton:hover{background:#3b4c66;}")
            if supported:
                btn.clicked.connect(lambda _checked=False, v=pick: on_pick(v))
            lay.addWidget(btn, r + 1, c + 1)
    return host


def _visual_width(text: str) -> float:
    """按字符估算显示宽度（半角 1.0，全角/中日韩 1.6）。"""
    return sum(1.6 if ord(ch) > 0x2E80 else 1.0 for ch in text)


def _fit_label(label: QtWidgets.QLabel, text: str, cap_px: int, base_pt: float,
               min_pt: float = 6.0, *, bold: bool = True) -> None:
    """单行文字自适应键宽：先缩字号，仍放不下再右侧省略，避免被裁掉。"""
    avail = max(cap_px - 8, 10)
    vlen = _visual_width(text)
    pt = base_pt
    if vlen > 0:
        while pt > min_pt and vlen * 0.62 * pt > avail:
            pt -= 0.5
    f = label.font()
    f.setBold(bold)
    f.setPointSizeF(max(pt, min_pt))
    label.setFont(f)
    fm = label.fontMetrics()
    if text and fm.horizontalAdvance(text) > avail:
        label.setText(fm.elidedText(text, QtCore.Qt.ElideRight, avail))


def _mod_gap(cap_px: int) -> int:
    """修饰块之间的间距：窄键 1px、普通键 2px、超宽键 3px。与 _mod_metrics 同口径。"""
    return 1 if cap_px < 48 else (2 if cap_px < 120 else 3)


def _mod_metrics(cap_px: int) -> tuple[int, int, float]:
    """修饰块宽/高/字号：**宽度按 cap 宽等比扩宽**，高度固定不变。

    - 宽 ``w``：四块 + 3 个间距铺满 cap 可用宽（左右各留 3px），
      不再设 20px 封顶 —— 超宽键（Space/Shift/Enter）的 w/c/a/^ 随键宽
      等比放大；两侧 stretch 在无剩余空间时自然归零。
    - 高 ``h``：**固定**为 ROW_H 的约 19%（10–14px），不随 cap 变化，
      保证任意宽度按键的第 4 行等高、四行对齐不被破坏。
    - 字号 ``pt``：随 w 适度放大，但受 h 限制（避免超宽键字体溢出裁切）。
    """
    gap = _mod_gap(cap_px)
    avail = max(cap_px - 6, 12)
    w = max(4, (avail - 3 * gap) // 4)   # 等比扩宽，无上限
    h = max(10, min(14, int(round(ROW_H * 0.19))))   # 固定高度 → 四行等高
    pt = max(5.5, min(9.5, w * 0.62, h * 0.72))
    return w, h, pt


class KeyCap(QtWidgets.QFrame):
    """单个键帽：固定四行（行1/2 第一层，行3/4 Fn 层）。

   第一层有效值命中 F1–F12/Esc/Del/Ctrl/Alt/Win/Shift/Fn 时，Fn 半区整块
   置灰，行3/行4 直接显示「不支持」「第二层」（同底、非加粗），并隐藏修饰块。
    """

    clicked = QtCore.Signal(object)  # KeyCell（单击：仅选中）
    right_clicked = QtCore.Signal(object)  # KeyCell（右键）
    double_clicked = QtCore.Signal(object)  # KeyCell（双击：打开设置）
    mod_clicked = QtCore.Signal(object, str)  # (KeyCell, 修饰名) 第四行单击切换

    def __init__(self, info: dict, cap_px: int,
                 parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.cell = info["cell"]
        self._cap_px = cap_px
        self.setFixedSize(cap_px, ROW_H)
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.setObjectName("keycap")
        self._selected = False
        self._overridden = False
        self._remapped = bool(info.get("remapped"))
        self._fn_present = bool(info.get("fn_present"))
        self._fn_disabled = bool(info.get("fn_forbidden"))
        self._active_mods = set() if self._fn_disabled else set(
            info.get("fn_mods") or ())
        self._gpio = bool(self.cell.is_gpio)
        self._upper: Optional[QtWidgets.QFrame] = None
        self._lower: Optional[QtWidgets.QFrame] = None
        self._l0_label: Optional[QtWidgets.QLabel] = None       # 行1：默认键
        self._remap_label: Optional[QtWidgets.QLabel] = None    # 行2：重映射
        self._fn_label: Optional[QtWidgets.QLabel] = None       # 行3：Fn 目标
        self._fn_unsupported: Optional[QtWidgets.QLabel] = None  # 行4：禁用态
        self._mods_host: Optional[QtWidgets.QWidget] = None
        self._mod_blocks: dict[str, QtWidgets.QLabel] = {}
        self._build(info)
        self._apply_style()

    def _build(self, info: dict) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(1)

        remapped = bool(info["remapped"])
        fn_present = bool(info["fn_present"])

        # 行1/行2：第一层半区。行1 固定为默认键（重映射后转灰），
        # 行2 显示重映射键名（蓝）；无重映射时留空（不显示任何占位符）。
        upper = QtWidgets.QFrame(self)
        upper.setObjectName("l0area")
        uv = QtWidgets.QVBoxLayout(upper)
        uv.setContentsMargins(2, 1, 2, 1)
        uv.setSpacing(0)
        l0 = QtWidgets.QLabel(info["default_name"])
        l0.setAlignment(QtCore.Qt.AlignCenter)
        _fit_label(l0, info["default_name"], self._cap_px, 9.5)
        uv.addWidget(l0)
        self._l0_label = l0

        # 无重定义 → 行2 完全留空（空字符串，不显示「—」等任何内容）。
        remap_text = info["remap_name"] if remapped else ""
        remap = QtWidgets.QLabel(remap_text)
        remap.setAlignment(QtCore.Qt.AlignCenter)
        _fit_label(remap, remap_text, self._cap_px, 9.5)
        uv.addWidget(remap)
        self._remap_label = remap
        self._upper = upper

        # 行3/行4：Fn 层半区，恒定创建。禁用态行3「不支持」/行4「第二层」，
        # 无有效第二层定义时行3 留空（不显示「—」）。
        lower = QtWidgets.QFrame(self)
        lower.setObjectName("fnarea")
        fv = QtWidgets.QVBoxLayout(lower)
        fv.setContentsMargins(2, 1, 2, 1)
        fv.setSpacing(0)

        # 禁用态文案（2026-12-07 用户口径）：
        #   GPIO Fn：行3「GPIO」/ 行4「物理开关」
        #   矩阵 Fn：行3「可自定义」/ 行4「矩阵配置」
        #   原厂保留键（F1–F12 / Esc / Del）：行3「原厂」/ 行4 功能名
        #   其余（Alt/Win/Ctrl/Shift 等）：行3「不支持」/ 行4「第二层」
        native = (info.get("fn_native_name") or "") if self._fn_disabled else ""
        factory_key = bool(native) and native != "不支持"
        _cell = info.get("cell")
        _is_fn = bool(getattr(_cell, "is_fn", False))
        _is_gpio = bool(getattr(_cell, "is_gpio", False))
        gpio_fn = _is_fn and _is_gpio
        matrix_fn = _is_fn and not _is_gpio
        if self._fn_disabled:
            if gpio_fn:
                fn_text = "GPIO"
            elif matrix_fn:
                fn_text = "可自定义"
            else:
                fn_text = "原厂" if factory_key else "不支持"
        else:
            fn_text = info["fn_target_name"] if fn_present else ""
        fn_label = QtWidgets.QLabel(fn_text)
        fn_label.setAlignment(QtCore.Qt.AlignCenter)
        _fit_label(fn_label, fn_text, self._cap_px, 9.0, min_pt=6.0,
                   bold=not self._fn_disabled)
        fv.addWidget(fn_label)
        self._fn_label = fn_label

        if self._fn_disabled:
            # 禁用态行4：GPIO/矩阵 Fn 各有专属文案，原厂键显示功能名，
            # 其余（修饰键等）显示「第二层」；不画 w/c/a/^。
            if gpio_fn:
                fourth = "物理开关"
            elif matrix_fn:
                fourth = "矩阵配置"
            elif factory_key:
                fourth = native
            else:
                fourth = "第二层"
            unsupported = QtWidgets.QLabel(fourth)
            unsupported.setAlignment(QtCore.Qt.AlignCenter)
            _fit_label(unsupported, fourth, self._cap_px, 8.0, min_pt=5.5,
                       bold=False)
            fv.addWidget(unsupported)
            self._fn_unsupported = unsupported
            self._mods_host = None
        else:
            # 行4：w/c/a/^ 修饰块；两侧 stretch 让整组居中，块宽按 cap 等比扩宽。
            # 无有效第二层定义时**不留任何内容**（空占位），但保留等高占位
            # QWidget，使四行高度与有定义的键保持严格对齐。
            bw, bh, bpt = _mod_metrics(self._cap_px)
            mods_host = QtWidgets.QWidget(lower)
            if fn_present:
                mods_lay = QtWidgets.QHBoxLayout(mods_host)
                mods_lay.setContentsMargins(0, 0, 0, 0)
                mods_lay.setSpacing(_mod_gap(self._cap_px))
                mods_lay.addStretch(1)
                for name, short in _MOD_LABELS:
                    block = _ModBlock(name, short, mods_host)
                    block.setObjectName(f"mod_{name.lower()}")
                    block.clicked.connect(
                        lambda n, c=self.cell: self.mod_clicked.emit(c, n))
                    block.setAlignment(QtCore.Qt.AlignCenter)
                    block.setFixedSize(bw, bh)
                    f = block.font()
                    f.setBold(True)
                    f.setPointSizeF(bpt)
                    block.setFont(f)
                    mods_lay.addWidget(block)
                    self._mod_blocks[name] = block
                mods_lay.addStretch(1)
            mods_host.setFixedHeight(bh + 2)
            fv.addWidget(mods_host)
            self._mods_host = mods_host
        self._lower = lower

        root.addWidget(upper)
        root.addWidget(lower)

        gpio = self._gpio
        addr = "GPIO（独立引脚，不经过矩阵）" if gpio else f"M{self.cell.address:02X}"
        l0_note = (
            f"第一层：{info['default_name']} → {info['remap_name']}" if remapped
            else f"第一层：{info['default_name']}（未改动）"
        )
        fn_note = "\n第二层：不支持（第一层命中保留/修饰/Fn 键）" if self._fn_disabled else ""
        if not self._fn_disabled and fn_present:
            kind = info.get("fn_kind", "hotkey")
            mods = "+".join(info["fn_mods"]) if info["fn_mods"] else "无修饰"
            fn_note = (f"\n第二层：{kind}　{mods} + "
                       f"{info['fn_target_name'] or '(无目标)'}")
        self.setToolTip(
            f"{info['default_name']}  (0x{self.cell.key_id:02X})\n"
            f"物理：第{self.cell.row}行/第{self.cell.col}列　矩阵地址：{addr}\n"
            f"{l0_note}{fn_note}"
            + ("\n※ 紫色底色 = GPIO 键" if gpio else "")
        )

    def set_selected(self, v: bool) -> None:
        if self._selected != v:
            self._selected = v
            self._apply_style()

    def set_overridden(self, v: bool) -> None:
        if self._overridden != v:
            self._overridden = v
            self._apply_style()

    def _apply_style(self) -> None:
        gpio = self._gpio
        # GPIO 键：亮紫 2px 边框 + 紫色衬底；普通键：常规灰蓝细边。
        border = (f"2px solid {_GPIO_BORDER}" if gpio
                  else f"1px solid {_CAP_BORDER}")
        if gpio:
            bg = _GPIO_BG_SEL if self._selected else _GPIO_BG
        else:
            bg = _CAP_BG_SEL if self._selected else _CAP_BG
        if self._overridden:
            border = f"2px solid {_ACCENT}"
        if self._selected:
            border = f"2px solid {_SELECT}"   # 选中语义优先；GPIO 底色仍为紫色
        self.setStyleSheet(
            f"#keycap{{background:{bg};border:{border};border-radius:5px;}}"
        )

        # 行1：默认键；被重映射则转灰。行2：重映射键名（蓝）。
        l0 = (_GPIO_L0_BG_SEL if self._selected else _GPIO_L0_BG) if gpio else (
            _L0_AREA_BG_SEL if self._selected else _L0_AREA_BG)
        if self._upper is not None:
            remap_border = f"border:1px solid {_ACCENT};" if self._remapped else "border:0px;"
            self._upper.setStyleSheet(
                f"#l0area{{background:{l0};{remap_border}border-radius:3px;}}")
        if self._l0_label is not None:
            self._l0_label.setStyleSheet(
                f"color:{_L0_TEXT_MUTED if self._remapped else _L0_TEXT};")
        if self._remap_label is not None:
            self._remap_label.setStyleSheet(
                f"color:{_REMAP_TEXT if self._remapped else _L0_TEXT_OFF};"
                f"font-weight:{'bold' if self._remapped else 'normal'};")

        # 行3/行4：Fn 层深色；禁用态整块用用户指定的灰三色。
        if self._lower is not None:
            fn_bg = _FN_DISABLED_BG if self._fn_disabled else _FN_AREA_BG
            fn_border = _FN_DISABLED_BLOCK if self._fn_disabled else _FN_AREA_BORDER
            self._lower.setStyleSheet(
                f"#fnarea{{background:{fn_bg};border:1px solid {fn_border};"
                "border-radius:3px;}")
        if self._fn_label is not None:
            self._fn_label.setStyleSheet(
                f"color:{_FN_DISABLED_TEXT if self._fn_disabled else _FN_TEXT};"
                f"font-weight:{'normal' if self._fn_disabled else 'bold'};")
        if self._fn_unsupported is not None:
            # 与行3 同底（不设 background → 继承 #fnarea 的 _FN_DISABLED_BG），
            # 仅文字色与字重与行3 一致；不再叠加 _FN_DISABLED_BLOCK 块底色。
            self._fn_unsupported.setStyleSheet(
                f"color:{_FN_DISABLED_TEXT};font-weight:normal;")
        active = self._active_mods
        for name, block in self._mod_blocks.items():
            if name in active:
                block.setStyleSheet(
                    f"background:{_MOD_ACTIVE_BG};color:{_MOD_ACTIVE_TEXT};"
                    f"border:1px solid {_MOD_ACTIVE_BG};border-radius:2px;")
            else:
                block.setStyleSheet(
                    f"background:{_MOD_BLOCK_BG};color:{_MOD_BLOCK_TEXT};"
                    "border:1px solid #4b5563;border-radius:2px;")

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        self.clicked.emit(self.cell)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event: QtGui.QMouseEvent) -> None:
        self.double_clicked.emit(self.cell)
        event.accept()

    def contextMenuEvent(self, event: QtGui.QContextMenuEvent) -> None:
        self.right_clicked.emit(self.cell)
        event.accept()


class KeyboardView(QtWidgets.QWidget):
    """整个键盘视图（可放入 QScrollArea）。"""

    key_selected = QtCore.Signal(object)   # KeyCell（单击：选中）
    key_activated = QtCore.Signal(object)  # KeyCell（双击：打开设置对话框）
    clear_requested = QtCore.Signal(object)  # KeyCell（右键 → 清空按键设置）
    quick_set = QtCore.Signal(object, str, str)  # (KeyCell, 层, "0xXX")
    mods_toggle = QtCore.Signal(object, str)  # (KeyCell, 修饰名) 第四行开关

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.board: Optional[BoardDef] = None
        self.names: Optional[KeyNameTable] = None
        self.profile: Optional[Profile] = None
        self._caps: List[KeyCap] = []
        self._selected_cell: Optional[KeyCell] = None

        self._root = QtWidgets.QWidget(self)
        self._root_layout = QtWidgets.QVBoxLayout(self._root)
        # 行与行之间等距 4px（与 core.layout.ROW_GAP_PX 同一口径）
        self._root_layout.setSpacing(ROW_GAP_PX)
        self._root_layout.setContentsMargins(8, 8, 8, 8)
        self._root_layout.addStretch(1)

        # 键盘布局居中（水平 + 垂直）
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addStretch(1)
        outer.addWidget(self._root, 0, QtCore.Qt.AlignHCenter)
        outer.addStretch(1)

    # -- 公共 API -----------------------------------------------------------
    def set_board(self, board: BoardDef, names: KeyNameTable) -> None:
        self.board = board
        self.names = names
        self._selected_cell = None
        self._rebuild()

    def set_profile(self, profile: Optional[Profile]) -> None:
        """设置当前方案（用于高亮与四行内容）。"""
        self.profile = profile
        self._rebuild()

    def refresh(self) -> None:
        """依据当前 Profile 重新渲染（含四行内容与高亮）。"""
        self._rebuild()

    def select_cell(self, cell: KeyCell) -> None:
        self._selected_cell = cell
        for cap in self._caps:
            cap.set_selected(cap.cell is cell)

    # -- 内部 ---------------------------------------------------------------
    def _rebuild(self) -> None:
        while self._root_layout.count():
            item = self._root_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._caps = []
        self._root_layout.addStretch(1)

        if self.board is None or self.names is None:
            self._apply_selection()
            return

        rows = compute_layout(self.board)
        total_w = board_pixel_width(self.board)
        self._root.setFixedWidth(total_w + 16)

        for row_entries in rows:
            row_widget = QtWidgets.QWidget(self._root)
            row_widget.setFixedSize(total_w, ROW_H)
            for entry in row_entries:
                if entry["empty"]:
                    continue  # 空槽仅保留宽度（x 已累计），不绘制
                cell: KeyCell = entry["cell"]
                info = keycap_display(cell, self.profile, self.names)
                cap_px = max(entry["px"], 16)
                cap = KeyCap(info, cap_px, row_widget)
                cap.move(entry["x"], 0)  # 绝对定位：按累计 pitch 放置
                cap.set_overridden(is_overridden(cell, self.profile))
                cap.clicked.connect(self._on_cap_clicked)
                cap.double_clicked.connect(self._on_cap_double_clicked)
                cap.right_clicked.connect(self._on_cap_right_clicked)
                cap.mod_clicked.connect(self.mods_toggle.emit)
                self._caps.append(cap)
            self._root_layout.insertWidget(self._root_layout.count() - 1,
                                            row_widget)

        self._apply_selection()

    def _apply_selection(self) -> None:
        for cap in self._caps:
            cap.set_selected(cap.cell is self._selected_cell)

    def _on_cap_clicked(self, cell: KeyCell) -> None:
        """单击：仅选中（不弹窗）。"""
        self.select_cell(cell)
        self.key_selected.emit(cell)

    def _on_cap_double_clicked(self, cell: KeyCell) -> None:
        """双击：打开按键设置。"""
        self.select_cell(cell)
        self.key_activated.emit(cell)

    def build_context_menu(self, cell: KeyCell):
        """构建右键菜单（抽出以便 headless 测试，不调用 exec）。

        结构：设置 / 清空设置 / 分隔 / 「快速设定 第一层」「快速设定 第二层」
        两个子菜单，各承载一张 16×16 矩阵。两张表都是**同一套选单**：
        只提供能写入固件 1 字节槽的码（其余格子置灰禁用），
        ``0xF0–0xFB`` 12 格为「原厂 F1–F12 媒体键」、``0xE8–0xEC`` 5 格为
        「播放控制」，都放在同一张表格里，不再另开独立子菜单。
        返回 ``(menu, act_edit, act_clear)``。
        """
        menu = QtWidgets.QMenu(self)
        act_edit = menu.addAction("设置")
        act_clear = menu.addAction("清空设置")
        menu.addSeparator()
        menus = [menu]

        if self.names is None:      # 未加载盘体时不构建矩阵
            return menu, act_edit, act_clear

        ref = key_ref(cell)
        prof = self.profile
        # 第一层矩阵高亮定位在「当前生效码」：无自定义时落在原定义项目上
        # （与设置界面初始化口径一致），而不是没有任何高亮。
        cur_l0 = effective_layer0(cell, prof) if prof is not None else None
        # 2026-12-05: GPIO 键（含 GPIO Fn）固定为 Fn，快速设定也不允许改键
        gpio_l0_blocked = bool(cell.is_gpio)

        # 两层快速设定：第一层可设 Fn/媒体；第二层排除 Fn，保留媒体。
        cur_fn = None
        fn_forbidden = _fn_layer_forbidden(cell, prof) if prof is not None else False
        if prof is not None and not fn_forbidden:
            fn = prof.remap.fn_hotkey.get(ref)
            cur_fn = fn.target if fn is not None else None
        specs = (
            ("layer0", "快速设定 · 第一层（16×16 选单）", cur_l0,
             gpio_l0_blocked, "GPIO 键固定为 Fn，暂不支持改键"),
            ("fn_layer", "快速设定 · 第二层（16×16 选单）", cur_fn,
             fn_forbidden, "此类键不支持自定义第二层定义"),
        )
        for layer, title, current, disabled, hint in specs:
            sub = menu.addMenu(title)
            menus.append(sub)
            sub.setEnabled(not disabled)
            sub.setToolTip(
                hint if disabled else
                f"点选格子即写入{'第一层' if layer == 'layer0' else '第二层'}设定；"
                "蓝色格 = 原厂 F1–F12 媒体；灰色 = 固件不支持")
            grid = build_csv_grid(
                self.names, current,
                lambda code, l=layer, c=cell, ms=menus:
                    self._on_grid_pick(c, l, code, ms),
                allow_fn=(layer == "layer0"),
            )
            wa = QtWidgets.QWidgetAction(sub)
            wa.setDefaultWidget(grid)
            sub.addAction(wa)
        return menu, act_edit, act_clear

    def _on_grid_pick(self, cell: KeyCell, layer: str, code: str,
                      menus) -> None:
        """矩阵格子被点选：发出快速设定信号并关闭整条菜单链。"""
        self.quick_set.emit(cell, layer, code)
        for m in menus:
            m.close()

    def _on_cap_right_clicked(self, cell: KeyCell) -> None:
        """右键菜单：设置 / 清空设置 / 两层 16×16 快速设定矩阵。"""
        menu, act_edit, act_clear = self.build_context_menu(cell)
        chosen = menu.exec(QtGui.QCursor.pos())
        menu.deleteLater()   # 每次右键重建 512 个格子，用完即释放
        if chosen is act_clear:
            self.clear_requested.emit(cell)
        elif chosen is act_edit:
            self.select_cell(cell)
            self.key_activated.emit(cell)
