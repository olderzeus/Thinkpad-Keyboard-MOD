"""Fn 来源的**唯一真值**（2026-12-01 21:xx 用户最终口径，取代 fn_sources 方案）。

单一规则（用户明确，不再有 ``routing.fn_sources`` 这套结构）
-------------------------------------------------------------
- ``.cfg`` 是**出厂默认布局**：``key_address=0xFF`` 表示该键在独立 GPIO；
  ``key_id=0xFF`` 表示该键**默认**是 Fn；``key_id=0xF0..0xFB`` 表示默认媒体键。
- ``.json`` 方案是**最终定义**。每个 ``key_address`` 的**生效 key_id** =
  layer0 里对该键的定义（若有）否则 cfg 默认 key_id。
  - 某键生效 key_id == ``0xFF``（Fn）→ 该键是 Fn 源；
  - GPIO（key_address=0xFF）生效 key_id == ``0xE0`` → GPIO 被定义为 LCtrl；
    生效 key_id == ``0xFF`` → GPIO 是 Fn。
- GPIO 是否存在由 cfg 判定（cfg 里有没有 ``key_address=0xFF`` 的键），
  不读 json 的任何附加字段。
- 矩阵 Fn 的位置由 json 中生效 key_id=0xFF 的键得出；多源并行 OR，可空。
- 空 Fn 源 = 第二层整层不生效（第一层照常）。

固件侧 BLE 配置表 @0x2E100 与 2.4G FN_SRC_MAP @0x4B300 都从 :func:`sources`
生成，两侧共用同一真值。本模块不连硬件、不改固件，只做 json→配置表项解析。
"""
from __future__ import annotations

from typing import Optional, Tuple

GPIO_MARK = 0xFF          # key_address=0xFF（GPIO）/ Fn 的 key_id
END_MARK = 0xFE           # 配置表结束符，不可作为来源
LCTRL_KEY_ID = 0xE0
FN_KEY_ID = 0xFF
MAX_SOURCES = 31          # gate_e_ble.CFG_MAX(32) 含结束符，最多 31 项


class FnSourceError(ValueError):
    """方案 JSON 中 Fn 来源字段非法。"""


def _code_from_layer0(raw) -> Optional[int]:
    """把 layer0 值解析成 1 字节 key_id；非 1 字节写法返回 None。

    只认 2 位 hex（含 ``0xFF`` Fn / ``0xE0`` LCtrl / ``0xF0`` 媒体等）。
    旧的 4 位媒体槽码（``0x00F0``）不属于 key_id，返回 None，由调用方
    回落到 cfg 默认 key_id。
    """
    if raw is None:
        return None
    if isinstance(raw, int):
        return raw if 0 <= raw <= 0xFF else None
    s = str(raw).strip()
    body = s[2:] if s.lower().startswith("0x") else s
    if not body or len(body) > 2:
        return None
    try:
        return int(body, 16)
    except ValueError:
        return None


def effective_key_id(cell, profile) -> Optional[int]:
    """某键的**生效 key_id**：layer0 定义优先，否则 cfg 默认 key_id。"""
    if cell is None:
        return None
    if cell.address is None:
        return getattr(cell, "key_id", None)
    ref = f"0x{cell.address:02X}"
    raw = (profile.remap.layer0.get(ref)
           if profile is not None and getattr(profile, "remap", None) else None)
    value = _code_from_layer0(raw)
    if value is None:
        return getattr(cell, "key_id", None)
    return value


def sources(profile, board) -> Tuple[int, ...]:
    """从方案 json 的 layer0 生效 key_id 推导 Fn 来源（固件配置表项）。

    - 矩阵 Fn 键 → 电气地址 ``(row<<4)|col``；
    - GPIO Fn 键（key_address=0xFF）→ 哨兵 ``0xFF``；
    - GPIO 是否存在完全由 cfg 决定（遍历 board 的 present_keys）。

    ``profile=None`` 时按 cfg 默认布局推导（新建方案未保存的情形）。
    """
    if board is None:
        return ()
    out: list[int] = []
    for cell in board.present_keys():
        if effective_key_id(cell, profile) != FN_KEY_ID:
            continue
        if cell.is_gpio:
            item = GPIO_MARK
        else:
            addr = cell.address
            if addr is None or addr == END_MARK or addr > 0xF7 or (addr & 0x0F) > 7:
                raise FnSourceError(
                    f"Fn 源键 r{cell.row}c{cell.col} 的矩阵地址 0x{addr:02X} 非法")
            item = addr
        if item not in out:
            out.append(item)
    if len(out) > MAX_SOURCES:
        raise FnSourceError(f"Fn 来源过多（{len(out)} > {MAX_SOURCES}）")
    return tuple(out)


def matrix_addresses(profile, board=None) -> Tuple[int, ...]:
    """只返回矩阵 Fn 源电气地址（不含 GPIO 0xFF）。"""
    return tuple(s for s in sources(profile, board) if s != GPIO_MARK)


def matrix_indices(profile, board=None) -> Tuple[int, ...]:
    """矩阵 Fn 源在固件键码表中的 idx（stride=8：row*8+col）。"""
    from core.gate_f_map import address_to_index
    return tuple(address_to_index(a) for a in matrix_addresses(profile, board))


def has_gpio(board) -> bool:
    """cfg 是否定义了 GPIO（key_address=0xFF），与 json 无关。"""
    return board is not None and any(c.is_gpio for c in board.present_keys())


def gpio_role(profile, board) -> Optional[str]:
    """GPIO 的当前角色：``"fn"`` / ``"lctrl"``；cfg 无 GPIO 返回 None。"""
    if board is None:
        return None
    for cell in board.present_keys():
        if cell.is_gpio:
            code = effective_key_id(cell, profile)
            if code == FN_KEY_ID:
                return "fn"
            if code == LCTRL_KEY_ID:
                return "lctrl"
            return "invalid"
    return None


def describe(profile, board=None) -> str:
    """给人看的 Fn 来源摘要（报告/日志用），不写死任何键名。"""
    from core.gate_f_map import address_to_index
    matrix = ", ".join(f"0x{a:02X}(idx={address_to_index(a)})"
                       for a in matrix_addresses(profile, board))
    gpio = "GPIO(0xFF)" if GPIO_MARK in sources(profile, board) else ""
    return " + ".join(x for x in (matrix, gpio) if x) or "（无 Fn 源）"


def cfg_default_sources(board) -> Tuple[int, ...]:
    """从 cfg 的 ``key_id=0xFF`` 推导**默认** Fn 源（仅展示/诊断用）。

    最终真值永远是 :func:`sources`（读 json 的 layer0 生效值）。
    """
    if board is None:
        return ()
    out: list[int] = []
    for cell in board.present_keys():
        if cell.key_id != FN_KEY_ID or cell.address is None:
            continue
        item = GPIO_MARK if cell.is_gpio else int(cell.address)
        if item not in out:
            out.append(item)
    return tuple(out)
