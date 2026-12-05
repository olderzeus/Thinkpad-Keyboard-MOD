"""键盘布局计算 —— 纯 Python，无 Qt 依赖（可被 UI 与单元测试共用）。

把 BoardDef 的三网格（key_id / key_address / key_width）转换成「逐行按键 /
空格」的像素布局，供 keyboard_view 渲染。

约定（与 DESIGN.md §3.1 一致）：
- 用 .cfg 网格的 (row, col) 作为**物理布局坐标**（每行 = 一个物理键行，
  列 = 从左到右顺序），不按 key_address 摆位（key_address 只是电气矩阵
  坐标，作为元数据展示，M2 才用到）。
- key_width 单位为 1u = 48（十进制）；像素宽 = round(width * PX_PER_UNIT)。
- 空槽（key_id 为 None）渲染为最小间距的空格（UI 层以虚线占位框显示）。

对齐口径（2026-11-24 用户口径，取代早前「反解空隙 + 均分」）：
- 同一行相邻按键之间**等距 4px**（`KEY_GAP_PX`），行与行之间**等距 4px**
  （`ROW_GAP_PX`，由 keyboard_view 的根布局 spacing 施加）。
- **每行取最宽的槽作为「变长键」**，由它吸收该行与基准宽的差值；
- **以多行中最宽的一行为基准**，各行左边界（x=0）与右边界对齐到同一 `W`。

渲染尺寸（M1.5 调整）：
- 按键显示宽度在 M1 基础上 ×1.5（原 1u≈46px → 现 1u≈69px），以容纳
  每个键帽的文字。

键帽四行口径（2026-11-30 用户确认，取代 2026-11-24 的两框方案）：
- 行1 = 默认键（有重映射时转灰）；行2 = 重映射键名（蓝 #60a5fa）；
- 行3 = Fn 目标键/媒体名；行4 = w/c/a/^ 修饰块（激活反底橙 #f59e0b）；
- 无 layer0 重定义时行2 留空、无有效第二层定义时行3/行4 留空；修饰块按 cap 宽等比扩宽。
- 第一层有效值命中 F1–F12/Esc/Del/Ctrl/Alt/Win/Shift/Fn 时，Fn 半区整块禁用，
  行3「不支持」、行4「第二层」（同底、非加粗）；检视器同步禁编辑。
- 故 ROW_H 从 56 调回 64，容纳四行。
"""

from __future__ import annotations

import re

from typing import Dict, List, Optional

from core import fn_config, fn_media
from core.board import BoardDef, KeyCell
from core.key_names import CONSUMER_USAGES, KeyNameTable
from core.profile import Profile

# 1u（cfg 中 = 48）渲染为约 69 px = 46 × 1.5（按键显示宽度 ×1.5）。
PX_PER_UNIT = 69.0 / 48.0
# 每行物理高度（px）：容纳「默认键 / 重映射 / Fn目标 / 修饰块」四行。
ROW_H = 64


# ---------------------------------------------------------------------------
# Fn 第二热键层禁用规则（DESIGN/用户口径 2.6 + 2026-11-14 补充）
# ---------------------------------------------------------------------------
# 判断口径：按**第一层有效值**（layer0 重映射后的值）判，不按物理键位判。
#
# 禁止拥有第二层的键（三类）：
#   1. Fn(0xFF)                —— 层键本身，Fn+Fn 无意义
#   2. 修饰键 0xE0–0xE7        —— 它们是「扩展修饰源」：与 Fn 同时按下时语义
#                                 固定为「并入输出修饰集」。若它们自身还有第二层，
#                                 同一个组合会出现两种解释（层动作 vs 扩展）。
#                                 含 Shift：Fn+Shift+A 必须唯一解释为「A 的扩展」。
#   3. Esc(0x29) / Del(0x4C) / F1..F12(0x3A–0x45) —— 其 Fn 语义被系统媒体层占用
#
# 推论：物理 LCtrl 若被 layer0 改成 A，它已不再是修饰键，此时**可以**有第二层；
#       反之把 A 改成 LCtrl，它就不能有第二层。
# 2026-11-30 用户口径：Fn 的 key_id 直接定为 0xFF（旧值 0xAF 作废）。
# cfg 中 key_id=0xFF 的键即 Fn 来源，可多个（矩阵 + GPIO 并行 OR），
# 不再需要单独的「Fn 来源」勾选配置。
FN_KEY = 0xFF
MODIFIER_KEYS = frozenset(range(0xE0, 0xE8))
SYSTEM_FN_KEYS = frozenset({0x29, 0x4C}) | frozenset(range(0x3A, 0x46))

FORBIDDEN_FN_CODES = frozenset({FN_KEY}) | MODIFIER_KEYS | SYSTEM_FN_KEYS
FORBIDDEN_FN_HEX = {f"0x{k:02x}" for k in FORBIDDEN_FN_CODES}


def default_code_hex(cell: KeyCell) -> str:
    """该键在盘体 cfg 中的**原定义键码**（与 Layer CSV 选项同形的大写 hex）。"""
    return f"0x{cell.key_id:02X}"


def _value_equals_code(value: Optional[str], code: int) -> bool:
    """layer0 设定值是否等于给定键码（2 位 HID 码，兼容大小写/0x 前缀）。

    4 位 Consumer/媒体码属于另一地址空间，永不等于原定义。
    """
    if not value:
        return False
    s = str(value).strip()
    body = s[2:] if s.lower().startswith("0x") else s
    if len(body) > 2:
        return False
    try:
        return int(body, 16) == code
    except ValueError:
        return False


def same_as_default(cell: KeyCell, value: Optional[str]) -> bool:
    """layer0 设定值是否等于该键原定义 key_id（等于即「不变」）。

    只认 2 位键盘页 HID 码；4 位 Consumer 码属于另一地址空间，永不等于原定义。
    大小写、有无 ``0x`` 前缀均兼容。
    """
    return _value_equals_code(value, cell.key_id)


def same_as_default_ref(ref: str, value: Optional[str],
                        board=None) -> bool:
    """按 Profile 引用键判断 layer0 设定是否等于该键**原定义**。

    2026-11-30 起 Profile 的 ``ref`` 是 ``0x{key_address:02X}``（电气唯一），
    不再是 key_id，因此必须经 ``board`` 反查到 KeyCell 才能拿到原定义 key_id。

    - 传 ``board``：按 key_address 查 cell，用其 key_id 比较（新口径，可靠）；
    - 不传 board：**仅兼容旧调用**——若 ref 恰好等于某 key_id 才视为相等，
      仅供已废弃的 stage3 / 单测使用；新代码一律传 board 或直接用
      ``same_as_default(cell, value)``。
    """
    if not value:
        return False
    if board is not None:
        try:
            addr = int(str(ref), 16)
        except ValueError:
            return False
        cell = next((c for c in board.present_keys()
                     if c.address is not None and c.address == addr), None)
        return False if cell is None else _value_equals_code(value, cell.key_id)
    # 旧口径兼容：ref 即原 definition key_id
    try:
        kid = int(str(ref), 16)
    except ValueError:
        return False
    return _value_equals_code(value, kid)


def drop_noop_layer0(profile: Optional[Profile], board=None):
    """删除方案里「layer0 设定 == 该键原定义」的伪改键条目（即不变）。

    界面写回时已规范化，这里主要兼容**旧方案文件**：在生成补丁前对
    **副本**调用，保证「界面显示不变」与「固件按不变处理」口径一致，
    同时不修改用户保存的方案文件。返回被删除的 ref 列表。

    ``board`` 传入时按新口径（ref=key_address）反查原定义；不传则按旧口径
    （ref=key_id）比较，兼容旧调用。
    """
    if profile is None:
        return []
    removed = []
    for ref, val in list(profile.remap.layer0.items()):
        if same_as_default_ref(ref, val, board):
            del profile.remap.layer0[ref]
            removed.append(ref)
    return removed


def effective_layer0(cell: KeyCell, profile: Optional[Profile]) -> str:
    """当前**实际生效**的第一层键码：有效重映射优先，否则为该键原定义。

    用于设置界面/右键矩阵的初始化定位 —— 没有自定义时不落在「— 不变 —」，
    而是落在原定义项目上，如实反映这个键当前发出的码。
    """
    if profile is not None:
        v = profile.remap.layer0.get(key_ref(cell))
        if v is not None and not same_as_default(cell, v):
            return v
    return default_code_hex(cell)


def _fn_layer_forbidden(cell: KeyCell, profile: Optional[Profile]) -> bool:
    """该键是否禁止定义 Fn 第二层（Fn / 修饰键 / Esc / Del / F1–F12）。"""
    return effective_layer0(cell, profile).lower() in FORBIDDEN_FN_HEX


def _upper_label(name: str) -> str:
    """字母键（单字符 a–z）以大写展示（a→A）；Fn/Esc/空格/数字/符号名原样保留。"""
    return name.upper() if len(name) == 1 and name.isalpha() else name


def resolve_target(hexstr: Optional[str], names: KeyNameTable) -> str:
    """把键码解析为可读名称。

    2026-12-01 21:xx 主口径：媒体槽用**单字节** ``0xF0–0xFB``（2 位 hex）。
    - 2 位 ``0xF0–0xFB`` → 媒体键短名（原厂 F1–F12）；其余 2 位 → 键盘页 HID；
    - 旧 4 位 ``0x00F0–0x00FB`` / ``0x0100–0x0104`` / Consumer 别名：兼容读入，
      统一按媒体短名显示，避免同一功能两种叫法。
    """
    if not hexstr:
        return ""
    s = hexstr.strip()
    body = s[2:] if s.lower().startswith("0x") else s
    try:
        code = int(s, 16)
    except ValueError:
        return hexstr
    if len(body) > 2:  # 旧 4 位：媒体槽码 / Consumer 用法
        slot = fn_media.parse_media_target(hexstr)
        if slot is not None:
            return fn_media.keycap_name(slot.code) or slot.label
        short = fn_media.keycap_name(code)
        if short is not None:
            return short
        for hid, label in CONSUMER_USAGES:
            if hid == code:
                return label
        return names.name(code)
    # 2 位：先判媒体槽 0xF0–0xFB，其余按键盘页 HID
    slot = fn_media.parse_media_target(hexstr)
    if slot is not None:
        return fn_media.keycap_name(slot.code) or slot.label
    return names.name(code)


# ---------------------------------------------------------------------------
# 基础布局
# ---------------------------------------------------------------------------

# 等距口径（像素，2026-11-24 用户口径）：
#   * 同一行内相邻按键之间一律 4px；
#   * 行与行之间一律 4px（app/keyboard_view.py 的根布局 spacing）。
KEY_GAP_PX = 4
ROW_GAP_PX = 4


def _row_slots(board: BoardDef, r: int):
    """返回该行的 (槽宽总和, 槽数)。槽 = 宽度>0 的单元（含非空白空槽占位）。"""
    total = 0
    n = 0
    for c in range(board.cols):
        cell = board.cell_at(r, c)
        w = (cell.width or 0) if cell is not None else 0
        if w > 0:
            total += w
            n += 1
    return total, n


def _row_px_slots(board: BoardDef, r: int, scale: float):
    """该行「有宽度」的槽：[(col, cell_or_None, px)]，按列序。"""
    out = []
    for c in range(board.cols):
        cell = board.cell_at(r, c)
        w = (cell.width or 0) if cell is not None else 0
        if w > 0:
            out.append((c, cell, int(round(w * scale))))
    return out


def _row_natural_px(board: BoardDef, r: int, scale: float) -> int:
    """该行按「键间固定 KEY_GAP_PX」排布后的自然宽度。"""
    slots = _row_px_slots(board, r, scale)
    return (sum(px for _c, _cell, px in slots)
            + KEY_GAP_PX * max(len(slots) - 1, 0))


def compute_layout(board: BoardDef, scale: float = PX_PER_UNIT) -> List[List[Dict]]:
    """返回 rows：每行是 entry 列表（含空槽，渲染时跳过）。

    排版口径（2026-11-24 用户口径）：
      * **每行选最宽的槽作为「变长键」**，由它吸收该行与基准宽的差值；
      * **以多行中最宽的一行为基准**，所有行的左边界（x=0）与右边界对齐到同一
        公共宽度 ``W``；
      * 同一行内相邻按键之间**等距 ``KEY_GAP_PX``(4px)**，行间等距
        ``ROW_GAP_PX``(4px，见 keyboard_view 的根布局)。

    取「最宽的槽」而不是「最宽的实物键」是有意的：某些行的最宽槽是 cfg 里的
    空白占位（如方向键行的 620/124 宽空槽），把差值吸收到空白槽里，实键宽度
    保持统一、位置也不错乱；若该行最宽的是 Space / Enter / Shift 这类长键，
    差值自然落在它们身上，正是这类键盘的常规做法。

    entry = {"cell": KeyCell|None, "px": int, "empty": bool, "x": int}
      - x/px 为像素坐标；空槽（宽度 0）px = 0，仅占一个 x 位置。
    """
    W = board_pixel_width(board, scale)
    rows: List[List[Dict]] = []
    for r in range(board.rows):
        pxs = [px for _c, _cell, px in _row_px_slots(board, r, scale)]
        if pxs:
            # 最宽槽吸收差值（同宽取更靠左的那个），使本行右边界落到 W
            j = max(range(len(pxs)), key=lambda i: (pxs[i], -i))
            pxs[j] += W - _row_natural_px(board, r, scale)
        idx = 0
        x = 0
        entries: List[Dict] = []
        for c in range(board.cols):
            cell = board.cell_at(r, c)
            w = (cell.width or 0) if cell is not None else 0
            if w > 0:
                px = pxs[idx]
                idx += 1
                present = cell is not None and not cell.is_empty
                entries.append({
                    "cell": cell if present else None,
                    "px": px,
                    "empty": not present,
                    "x": x,
                })
                x += px + KEY_GAP_PX
            else:
                entries.append({"cell": None, "px": 0, "empty": True, "x": x})
        rows.append(entries)
    return rows


def board_pixel_width(board: BoardDef, scale: float = PX_PER_UNIT) -> int:
    """公共宽度 ``W``：所有行按 4px 等距排布后最宽那一行的像素宽度。"""
    return max((_row_natural_px(board, r, scale) for r in range(board.rows)),
               default=0)


def key_ref(cell: KeyCell) -> str:
    """键在 Profile.remap 中的引用键：**电气矩阵地址**（唯一）。

    ``key_address`` 是电气唯一识别；``0xFF`` 是 GPIO 保留编码。
    key_id 会重复（本盘 F1=0x3A 同时出现在 A4 与 10），绝不用作引用。
    方案 JSON 只接受 ``0x{key_address:02X}`` 这一种写法，没有兼容迁移。
    """
    return f"0x{cell.address:02X}"


def is_overridden(cell: KeyCell, profile) -> bool:
    """该键是否在当前方案中有任意改键（用于高亮）。

    layer0 设定**等于原定义**时不算改键 —— 它等价于「不变」，不高亮。
    """
    if profile is None:
        return False
    ref = key_ref(cell)
    rm = profile.remap
    l0 = rm.layer0.get(ref)
    l0_active = l0 is not None and not same_as_default(cell, l0)
    fn = rm.fn_hotkey.get(ref)
    return l0_active or (fn is not None and bool(fn.target))


# ---------------------------------------------------------------------------
# 键帽四行渲染数据
# ---------------------------------------------------------------------------

def _default_key_name(key_id: Optional[int], names: KeyNameTable) -> str:
    """cfg 默认 key_id 的键帽显示名。

    ``assets/logical_layouts/*.csv`` 把 ``0xF0–0xFB`` 写成 ``*Reserved``，
    但 X220 cfg 默认就把 A4/A3/A2/A6 定义为这些媒体槽。键帽必须显示真实
    媒体功能名（与 layer0 重映射行一致），不能显示保留键标记。
    """
    if key_id is not None and fn_media.MARKER_MIN <= key_id <= fn_media.MARKER_MAX:
        return fn_media.keycap_name(key_id) or ""
    return names.name(key_id)


_NATIVE_FN_TEXT = {
    0x29: "FnLock 开/关",
    0x4C: "蓝牙配对",
}


def _native_fn_label(cell: KeyCell, profile: Optional[Profile]) -> str:
    """原厂保留键（F1–F12 / Esc / Del）的第二层功能名。

    这些键的第二层由原厂固件实现，界面不允许自定义，之前只显示「不支持」。
    现按实际功能显示：F1–F12 取对应媒体槽名（F7/F8 无媒体功能 →「无媒体」），
    Esc → FnLock 开/关，Del → 蓝牙配对。
    """
    try:
        code = int(effective_layer0(cell, profile), 16)
    except (TypeError, ValueError):
        return "不支持"
    if code in _NATIVE_FN_TEXT:
        return _NATIVE_FN_TEXT[code]
    if 0x3A <= code <= 0x45:
        from core import fn_media
        for slot in fn_media.MEDIA_SLOTS:
            if slot.fkey == code:
                short = re.sub(r"\s+[A-Za-z].*$", "",
                               slot.label.split("（")[0].split("(")[0].strip())
                return short or "多媒体"
        return {0x40: "屏幕投影", 0x41: "通知消息"}.get(code, "多媒体")
    return "不支持"


def keycap_display(cell: KeyCell, profile: Optional[Profile],
                   names: KeyNameTable) -> Dict:
    """计算单个键帽的显示数据，供 keyboard_view.KeyCap 渲染。

    键帽四行（2026-11-30 用户口径）：
    - 行1 默认键名（layer0 有改动时转灰）；行2 重映射键名（蓝）；
    - 行3 Fn 目标键/媒体名；行4 w/c/a/^ 修饰块（由 fn_mods 决定激活）；
    - fn_forbidden 为真时，UI 不再显示目标与修饰块，行3/行4 直接显示
      「不支持」「第二层」（同底、非加粗），检视器同步禁用第二层编辑。

    返回 dict：
      cell             KeyCell
      default_name     str   默认键名（板 key_id）
      remapped         bool  是否存在「有效」layer0 重映射
      remap_name       str   layer0 重映射后的键名（无则 ""）
      fn_forbidden     bool  该键是否禁止定义第二层
      fn_present       bool  是否存在有目标的第二层定义
      fn_kind          str   hotkey/media（目标为空时为 off）
      fn_target_name   str   第二层目标名（无则 ""）
      fn_native_name   str   原厂保留键的第二层功能名（禁用态行3 显示）
      fn_mods          list  第二层修饰键（媒体目标恒为空）
      fn_display       str   下框显示文本（含修饰前缀，无则 ""）
    """
    ref = key_ref(cell)
    default_name = _upper_label(_default_key_name(cell.key_id, names))

    rm = profile.remap if profile is not None else None
    layer0 = rm.layer0.get(ref) if rm is not None else None
    remapped = layer0 is not None and not same_as_default(cell, layer0)
    remap_name = _upper_label(resolve_target(layer0, names)) if remapped else ""

    fn_forbidden = _fn_layer_forbidden(cell, profile)
    fn = rm.fn_hotkey.get(ref) if rm is not None else None
    # 类型由目标判定：没有目标就没有第二层（旧 native/off 占位条目不显示）
    fn_present = fn is not None and bool(fn.target)
    fn_kind = fn.kind if fn is not None else ""
    fn_target_name = ""
    fn_mods: List[str] = []
    fn_display = ""
    if fn_present and fn is not None:
        fn_target_name = _upper_label(resolve_target(fn.target, names))
        if fn.kind == "media":
            # 媒体忽略修饰键，键帽也只显示媒体名
            fn_mods = []
            fn_display = fn_target_name or "媒体"
        else:  # hotkey：0–4 个修饰键 + 目标键
            fn_mods = list(fn.mods)
            mod_short = {"Ctrl": "Ct", "Alt": "Al", "Win": "Wi", "Shift": "Sh"}
            prefix = "+".join(mod_short.get(m, m) for m in fn_mods)
            fn_display = (prefix + "+" + fn_target_name) if prefix else fn_target_name

    native_name = _native_fn_label(cell, profile) if fn_forbidden else ""

    return {
        "cell": cell,
        "default_name": default_name,
        "remapped": remapped,
        "remap_name": remap_name,
        "fn_forbidden": fn_forbidden,
        "fn_present": fn_present,
        "fn_kind": fn_kind,
        "fn_target_name": fn_target_name,
        "fn_mods": fn_mods,
        "fn_display": fn_display,
        "fn_native_name": native_name,
    }
