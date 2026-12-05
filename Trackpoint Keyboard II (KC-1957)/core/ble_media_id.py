"""BLE 自定义媒体专用 ID —— 单一真值源（2026-12-02 根因修复）。

**纯静态模块**：只定义 ID 分配与查表，不改固件、不刷机。

== 为什么要专用 ID ==
原厂 BLE 媒体链有两条互不重叠的编码：

1. 键码表 @0x2CBF0 里 F1–F12 键的落表值是 ``0x3A..0x45``；扫描后由
   替换表 @0x2CC78 翻译成 ``0xF1..0xF5 / 0xD1 / 0x40 / 0xD3..0xD7``，
   写进当前键值 RAM 0x200020F5，再进入 FC@0x200020FC 媒体出口。
   即**原厂 Fn 媒体在 0x200020F5 / FC 里是 0xF1..0xF5**。
2. 旧实现把自定义媒体槽号 ``0xF0+n`` 直接写进键码表，与原厂 (1) 的
   F0 段目标值落在同一数值空间。旧 ``0x1EB28`` 出口洞无差别翻译，
   把原厂 Fn+F1 的 ``0xF1`` 误改成 ``dst[1]=0xF2`` → 音量−；
   旧 ``0x23788`` 边沿洞又让 FE(翻译值) 与 0x200020F5(原始槽号) 不等，
   导致按住媒体键每帧重写 FC → 成对连发。

== 本模块口径（用户 2026-12-02 16:49 定案）==
自定义媒体在 BLE 键码表里使用**独立编码空间 0xB0–0xBE**，与原厂 F0 段
媒体目标、cfg 默认 A4/A3/A2/A6 的 0xF0–0xF3 完全分离：

    配置槽号 0xF0+n  --(落表减 0x40)-->  专用 ID 0xB0+n

落表侧（gate_d_data）减 0x40；扫描侧（gate_ble_early_map）在 0x1E700
与 0x1E8D8 两处把 0xB0+n 查 dst 表翻译回原厂 dst，写进 0x200020F5。
此后整条链与原厂
Fn+F1 同构：原厂媒体语义完整、FC/FE 影子天然一致、连发自动消失。

15 槽各有专用 ID（0xB0..0xBE 一一对应槽 0..14）。dst==0 的槽在洞内
保持 0xB0+n 原样写入 0x200020F5，原厂自然丢弃（配置先行、能力逐步补齐）。

标准 Consumer usage 表用于报告尾部覆写（gate_ble_media_usage）：
    dst 0xF6/0xF7/0xF8（槽 10/11/12）原厂运行时表无标准 usage，需覆写。

== 架构边界 ==
- 不在扫描循环内插洞、不读扫描硬件、不碰门 E 配置表 0x2E100；
- 不写任何诊断 RAM；
- 2.4G 侧保持原样（用户本轮只要求蓝牙侧）。
"""
from __future__ import annotations

from typing import Dict, Optional, Tuple

from core import fn_media

# 原厂 Fn 媒体在 0x200020F5 / FC 里的目标值：专用 ID 必须完整避开
FACTORY_MEDIA_TARGETS: Tuple[int, ...] = (0xF1, 0xF2, 0xF3, 0xF4, 0xF5)

# Fn 标记（保留，不进专用 ID 池）
FN_MARKER = 0xFF

# 专用 ID 池（BLE 键码表独立编码空间）
SPECIAL_ID_MIN = 0xB0
SPECIAL_ID_MAX = 0xBE
SPECIAL_ID_OFFSET = 0xB0           # 配置槽号 0xF0+n -> 专用 ID 0xB0+n（减 0x40）

SLOT_COUNT = fn_media.SLOT_COUNT    # 15 槽

# 槽号 -> 专用 ID（0xB0+n，15 槽全分配）
_SLOT_TO_SPECIAL: Dict[int, int] = {n: SPECIAL_ID_OFFSET + n for n in range(SLOT_COUNT)}

# 标准 Consumer usage（与原厂表 / gate_ble_media_usage 既有口径一致）
_SLT_USAGE: Dict[int, int] = {
    0: 0x00E2,   # 静音
    1: 0x00EA,   # 音量−
    2: 0x00E9,   # 音量+
    # 2026-12-02 补：麦克风照原厂 F4（0x3D→0xD1→D 段 0xBB）在 BLE 洞里
    # 直调 0x1CC24 发 usage 0x00BB；2.4G 侧保持原样不动。
    3: 0x00BB,   # 麦克风开关（原厂 F4）
    4: 0x0070,   # 亮度−
    5: 0x006F,   # 亮度+
    # 2026-12-02 实机定案：槽 6/7/8/9 原发 AL 类 0x0224/0x0223/0x0221/
    # 0x022A，Windows 通用 HID 不识别（实机只见无意义 RAW HID）。改为原厂
    # F9–F12 的 D 段标准 Consumer usage（0x2A400：D4→0xBC / D5→0xB6 /
    # D6→0xB7 / D7→0xB8），与能出功能的 M50（0x00B6）同类。槽号→功能仍
    # 由配置决定，这里只是 BLE 实际发送的 usage 真值。
    6: 0x00BC,   # 原厂 F9  浏览器后退（D4→0xBC）
    7: 0x00B6,   # 原厂 F10 浏览器主页（D5→0xB6）
    8: 0x00B7,   # 原厂 F11 浏览器搜索（D6→0xB7）
    9: 0x00B8,   # 原厂 F12 ThinkVantage（D7→0xB8）
    10: 0x0183,  # 播放器
    11: 0x00B6,  # 上一轨
    12: 0x00B5,  # 下一轨
    13: 0x00CD,  # 播放/暂停（2026-12-02 补）
    14: 0x00B7,  # 停止（2026-12-02 补）
}
_SLOT_USAGE = _SLT_USAGE  # 兼容旧名

# 反查表：专用 ID -> 槽号
_SPECIAL_TO_SLOT: Dict[int, int] = {v: k for k, v in _SLOT_TO_SPECIAL.items()}


class BleMediaIdError(ValueError):
    """专用 ID 分配结构性错误。"""


def implemented_slots() -> Tuple[int, ...]:
    """当前有 dst、因而能兑现媒体的槽号（升序）。"""
    return tuple(sorted(_SLOT_USAGE))


def slot_special_id(slot: int) -> Optional[int]:
    """槽号 -> 专用 ID；越界返回 None。"""
    return _SLOT_TO_SPECIAL.get(slot)


def slot_usage(slot: int) -> Optional[int]:
    """槽号 -> 标准 Consumer usage；未实现返回 None。"""
    return _SLOT_USAGE.get(slot)


def special_to_slot(special_id: int) -> Optional[int]:
    """专用 ID -> 槽号；非专用 ID（含原厂 F1..F5）返回 None。"""
    return _SPECIAL_TO_SLOT.get(special_id)


def special_to_usage(special_id: int) -> Optional[int]:
    """专用 ID -> 标准 Consumer usage；非专用 ID 返回 None。"""
    slot = _SPECIAL_TO_SLOT.get(special_id)
    return _SLOT_USAGE.get(slot) if slot is not None else None


def is_factory_media(id_value: int) -> bool:
    """该值是否为原厂 Fn 媒体目标（HOOK 必须原样放行）。"""
    return id_value in FACTORY_MEDIA_TARGETS


def marker_to_special_ble(marker: int) -> Optional[int]:
    """把门 D 的统一槽号（0xF0+n）转成 BLE 专用 ID（0xB0+n）。

    ``marker`` 来自 ``fn_media.MARKER_BASE + n``。非媒体标记返回 None。
    """
    slot = marker - fn_media.MARKER_BASE
    if not 0 <= slot < SLOT_COUNT:
        return None
    return _SLOT_TO_SPECIAL[slot]


def special_to_dst_index(special_id: int) -> Optional[int]:
    """专用 ID -> dst 表索引（0..14），即 id - 0xB0。"""
    slot = _SPECIAL_TO_SLOT.get(special_id)
    return slot if slot is not None else None


def build_usage_table(size: int = 16) -> bytes:
    """报告覆写用的 usage 表：索引 = special_id & 0xF = 槽号。

    未实现槽项为 0x0000，表示不覆写；原厂 Fn 媒体的 0xF1..F5 不在专用
    ID 空间，天然不会被本表影响。
    """
    table = bytearray(size * 2)
    for slot, usage in _SLOT_USAGE.items():
        idx = slot & 0xF
        if idx * 2 + 1 >= len(table):
            continue
        table[idx * 2] = usage & 0xFF
        table[idx * 2 + 1] = (usage >> 8) & 0xFF
    return bytes(table)


def self_check() -> list[str]:
    """静态自检：专用 ID 池不与原厂目标/Fn 标记冲突，映射唯一且覆盖 15 槽。"""
    errs: list[str] = []
    specials = set(_SLOT_TO_SPECIAL.values())
    if specials & set(FACTORY_MEDIA_TARGETS):
        errs.append("专用 ID 与原厂媒体目标冲突")
    if FN_MARKER in specials:
        errs.append("专用 ID 占用 Fn 标记 0xFF")
    if any(not (SPECIAL_ID_MIN <= v <= SPECIAL_ID_MAX) for v in specials):
        errs.append("专用 ID 越出 B0 段")
    if len(specials) != SLOT_COUNT:
        errs.append("专用 ID 非唯一或未覆盖 15 槽")
    if set(_SLOT_USAGE) - set(_SLOT_TO_SPECIAL):
        errs.append("usage 表槽号超出专用 ID 分配范围")
    for slot in range(SLOT_COUNT):
        if marker_to_special_ble(fn_media.MARKER_BASE + slot) != SPECIAL_ID_OFFSET + slot:
            errs.append(f"槽 {slot} 的专用 ID 映射不等于 0xB0+slot")
    table = build_usage_table()
    for slot, usage in _SLOT_USAGE.items():
        idx = (SPECIAL_ID_OFFSET + slot) & 0xF
        off = idx * 2
        got = table[off] | (table[off + 1] << 8)
        if got != usage:
            errs.append(f"usage 表 idx=0x{idx:X} 期望 0x{usage:04X}，实际 0x{got:04X}")
    return errs


__all__ = [
    "FACTORY_MEDIA_TARGETS", "FN_MARKER", "SPECIAL_ID_MIN", "SPECIAL_ID_MAX",
    "SPECIAL_ID_OFFSET", "SLOT_COUNT", "BleMediaIdError", "implemented_slots",
    "slot_special_id", "slot_usage", "special_to_slot", "special_to_usage",
    "is_factory_media", "marker_to_special_ble", "special_to_dst_index",
    "build_usage_table", "self_check",
]
