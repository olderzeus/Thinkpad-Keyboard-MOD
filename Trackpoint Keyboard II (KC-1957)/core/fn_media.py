"""媒体功能槽定义 —— 15 槽统一编码 0xF0–0xFE（2026-12-02 新口径）。

== 新口径（覆盖旧的 12 原厂 F 键 + 5 播放控制）==
原 12 槽里的 F7/F8（Win+P 投影 / Win+A 操作中心）**不再实现**，腾出的位置
连同原 F9–F12 一起重定义为 10 个媒体功能槽，再加 5 个播放控制槽，共 15 槽：

    0xF0 静音        0xF1 音量−      0xF2 音量+      0xF3 麦克风开关
    0xF4 亮度−       0xF5 亮度+      0xF6 设置/返回  0xF7 蓝牙/主页
    0xF8 键盘/搜索   0xF9 收藏/列表  0xFA 播放器     0xFB 上一轨
    0xFC 下一轨      0xFD 播放/暂停  0xFE 停止

括号里"对应当前 Fxx 媒体键"说明底层复用哪个原厂功能（F7/F8 已摘除）：
    0xF6←原 F9 后退   0xF7←原 F10 主页   0xF8←原 F11 搜索   0xF9←原 F12
这些键在 Windows / Android 上语义不同，故按平台双名称显示。

**配置先行**：15 槽全部按统一槽号写入固件；当前仅 0xF0/0xF1/0xF2/0xF4/0xF5
（原 F1/F2/F3/F5/F6）有可兑现的原厂 dst，其余槽 dst=0 保留数据，HOOK 能力
后续逐步补齐，不按当前能力裁剪配置。

槽码与固件标记同为单字节 0xF0+n；0xFF 保留给 Fn 层键，不占用。
0x0100–0x0104 / 0x00E2 等旧写法只作读入兼容，不生成、不在界面显示。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

SLOT_CODE_BASE = 0xF0
MARKER_BASE = 0xF0
SLOT_COUNT = 15
MARKER_MIN = 0xF0
MARKER_MAX = 0xFE
SLOT_HEX_DIGITS = 2
# 主口径媒体槽数（15 槽统一走同一条落表/界面路径）。旧的「原厂 F 键 / 播放
# 控制」两段划分已取消，此常量保留名称供历史调用点使用，值改为 15。
FKEY_SLOT_COUNT = SLOT_COUNT

# --- 旧格式读入兼容常量（不生成、不在界面显示） ---------------------------
LEGACY_SLOT_CODE_BASE = 0x00F0
LEGACY_CONSUMER_CODE_BASE = 0x0100
LEGACY_CONSUMER_MARKER_BASE = 0xE8
# 历史常量别名：仅供废弃的 fwstage3/fwmod/gen_stage3_caves 导入与单测使用，
# 新链路不引用。它们描述的是已废止的 0xE8–0xEC / A2–A6 编码。
CONSUMER_SLOT_CODE_BASE = LEGACY_CONSUMER_CODE_BASE
CONSUMER_MARKER_BASE = LEGACY_CONSUMER_MARKER_BASE
CONSUMER_SLOT_COUNT = 5
CONSUMER_MARKER_MIN = 0xE8
CONSUMER_MARKER_MAX = 0xEC
G24_CODE_BASE = 0xA2
G24_DECODE_DELTA = 0x46

FKEY_BASE = 0x3A
# 统一 marker - delta = fkey 的旧公式只对 slot 0–5 成立；新口径按显式表取。
DECODE_DELTA = 0xB6            # 历史常量，仅 slot 0–5 有效，勿用于全表


@dataclass(frozen=True)
class MediaSlot:
    """一个可选的媒体功能槽。"""

    n: int                       # 0..14
    code: int                    # 方案层槽码 = 固件字节 = 0xF0+n
    marker: int                  # 固件 1 字节私有标记（与 code 同值）
    label: str                   # 完整功能名
    usage: Optional[int]         # 标准 Consumer usage（部分为 None）
    needs_driver: bool           # 是否依赖主机厂商驱动 / 平台语义
    fkey: Optional[int]          # 底层复用的原厂 F 键码；新功能槽为 None
    legacy_name: str             # 对应的原功能说明
    kind: str = "fkey"           # 统一媒体槽（沿用主口径字段名，全部 15 槽同值）


# (n, 功能名, usage, needs_driver, 原厂 F 键码 or None, 原功能说明)
_MEDIA_DEFS: Tuple[Tuple[int, str, Optional[int], bool, Optional[int], str], ...] = (
    (0,  "静音", 0x00E2, False, 0x3A, "原 F1 静音"),
    (1,  "音量-", 0x00EA, False, 0x3B, "原 F2 音量−"),
    (2,  "音量+", 0x00E9, False, 0x3C, "原 F3 音量+"),
    (3,  "麦克风", None, True, 0x3D, "原 F4 麦克风静音"),
    (4,  "亮度-", 0x0070, False, 0x3E, "原 F5 亮度−"),
    (5,  "亮度+", 0x006F, False, 0x3F, "原 F6 亮度+"),
    (6,  "设置", 0x0224, True, 0x42,
     "原 F9 浏览器后退"),
    (7,  "蓝牙", 0x0223, True, 0x43,
     "原 F10 浏览器主页"),
    (8,  "键盘", 0x0221, True, 0x44,
     "原 F11 浏览器搜索"),
    (9,  "收藏", None, True, 0x45,
     "原 F12 ThinkVantage"),
    (10, "播放器", None, False, None, "新增播放控制"),
    (11, "上一轨", 0x00B6, False, None, "新增播放控制"),
    (12, "下一轨", 0x00B5, False, None, "新增播放控制"),
    (13, "播放/暂停", 0x00CD, False, None, "新增播放控制"),
    (14, "停止", 0x00B7, False, None, "新增播放控制"),
)

MEDIA_SLOTS: Tuple[MediaSlot, ...] = tuple(
    MediaSlot(n=n, code=SLOT_CODE_BASE + n, marker=MARKER_BASE + n,
              label=label, usage=usage, needs_driver=needs_driver,
              fkey=fkey, legacy_name=legacy)
    for n, label, usage, needs_driver, fkey, legacy in _MEDIA_DEFS
)

# Consumer usage → 槽号（旧方案读入别名）
USAGE_ALIASES: Dict[int, int] = {
    s.usage: s.n for s in MEDIA_SLOTS if s.usage is not None
}

# 旧 4 位播放控制码 0x0100–0x0104 → 新槽（历史方案读入兼容）
_LEGACY_CONSUMER_TO_SLOT: Dict[int, int] = {
    0x0100: 12,   # 下一曲 → 下一轨
    0x0101: 11,   # 上一曲 → 上一轨
    0x0102: 14,   # 停止   → 停止
    0x0104: 13,   # 播放/暂停 → 播放/暂停
}

# 界面/键帽统一短名（15 槽，顺序与 MEDIA_SLOTS 一致）
_SHORT_LABELS: Tuple[str, ...] = (
    "静音", "音量−", "音量+", "麦克风开关", "亮度−", "亮度+",
    "设置/返回", "蓝牙/主页", "键盘/搜索", "收藏/列表",
    "播放器", "上一轨", "下一轨", "播放/暂停", "停止",
)
_KEYCAP_NAMES: Tuple[str, ...] = _SHORT_LABELS

_BY_CODE: Dict[int, MediaSlot] = {s.code: s for s in MEDIA_SLOTS}
_BY_MARKER: Dict[int, MediaSlot] = {s.marker: s for s in MEDIA_SLOTS}


def slot_hex(n: int) -> str:
    """方案层槽码字符串（2 位），如 ``0xF0`` / ``0xFE``。"""
    if not 0 <= n < SLOT_COUNT:
        raise ValueError(f"媒体槽号越界：{n}")
    return f"0x{MEDIA_SLOTS[n].code:02X}"


def slot_by_code(code: int) -> Optional[MediaSlot]:
    return _BY_CODE.get(code)


def slot_by_marker(marker: int) -> Optional[MediaSlot]:
    """把固件 1 字节标记反查成槽；非标记返回 None。"""
    return _BY_MARKER.get(marker)


def marker_for_slot(n: int) -> int:
    if not 0 <= n < SLOT_COUNT:
        raise ValueError(f"媒体槽号越界：{n}")
    return MEDIA_SLOTS[n].marker


def fkey_for_slot(n: int) -> Optional[int]:
    """底层复用的原厂 F 键码；新功能槽（n≥10）返回 None。"""
    if not 0 <= n < SLOT_COUNT:
        raise ValueError(f"媒体槽号越界：{n}")
    return MEDIA_SLOTS[n].fkey


def ble_code_for_marker(marker: int) -> Optional[int]:
    """旧播放控制的 BLE 内部码已不再使用，返回 None。"""
    return None


def g24_code_for_marker(marker: int) -> Optional[int]:
    """旧播放控制的 2.4G 内部码已不再使用，返回 None。"""
    return None


def _parse_hex(raw) -> Optional[Tuple[int, int]]:
    if isinstance(raw, int):
        return (raw, 2 if raw <= 0xFF else 4) if 0 <= raw <= 0xFFFF else None
    s = str(raw).strip()
    if not s:
        return None
    body = s[2:] if s.lower().startswith("0x") else s
    if not body or len(body) > 4:
        return None
    try:
        value = int(body, 16)
    except ValueError:
        return None
    return value, len(body)


def parse_media_target(raw) -> Optional[MediaSlot]:
    """把方案层目标解析成媒体槽。

    主口径为单字节 ``0xF0–0xFE``（15 槽）。兼容读入旧 4 位槽码
    ``0x00F0–0x00FE``、旧播放控制码 ``0x0100–0x0104`` 与 Consumer usage
    别名；旧写法统一映射到新 15 槽，主口径输出 2 位。
    """
    parsed = _parse_hex(raw)
    if parsed is None:
        return None
    value, digits = parsed
    if digits <= 2:
        return _BY_CODE.get(value)
    slot = _BY_CODE.get(value)
    if slot is not None:
        return slot
    if LEGACY_SLOT_CODE_BASE <= value < LEGACY_SLOT_CODE_BASE + SLOT_COUNT:
        return MEDIA_SLOTS[value - LEGACY_SLOT_CODE_BASE]
    legacy_slot = _LEGACY_CONSUMER_TO_SLOT.get(value)
    if legacy_slot is not None:
        return MEDIA_SLOTS[legacy_slot]
    n = USAGE_ALIASES.get(value)
    return MEDIA_SLOTS[n] if n is not None else None


def is_consumer_usage(raw) -> bool:
    """该 4 位码是否是不受支持的 Consumer 用法（用于报告措辞）。"""
    parsed = _parse_hex(raw)
    if parsed is None:
        return False
    value, digits = parsed
    return digits > 2 and value not in _BY_CODE and value not in USAGE_ALIASES \
        and value not in _LEGACY_CONSUMER_TO_SLOT


def is_media_marker(marker: int) -> bool:
    return marker in _BY_MARKER


def is_consumer_marker(marker: int) -> bool:
    return MARKER_MIN <= marker <= MARKER_MAX


def media_options() -> List[Tuple[str, str]]:
    """下拉/表格用的选项：``(hexstr, 显示文本)``（主口径 2 位，15 槽）。"""
    return [(f"0x{s.code:02X}", short_label(s.n)) for s in MEDIA_SLOTS]


def short_label(n: int) -> str:
    if not 0 <= n < SLOT_COUNT:
        raise ValueError(f"媒体槽号越界：{n}")
    return _SHORT_LABELS[n]


def grid_label(n: int) -> str:
    if not 0 <= n < SLOT_COUNT:
        raise ValueError(f"媒体槽号越界：{n}")
    return _SHORT_LABELS[n]


def media_name(code: int) -> Optional[str]:
    s = _BY_CODE.get(code)
    return short_label(s.n) if s is not None else None


def keycap_name(code: int) -> Optional[str]:
    s = _BY_CODE.get(code)
    return _KEYCAP_NAMES[s.n] if s is not None else None


def media_tooltip(slot: MediaSlot) -> str:
    usage = (f"标准 Consumer 0x{slot.usage:04X}" if slot.usage is not None
             else "厂商/平台驱动通道")
    driver = "（需主机/平台驱动，Windows 与 Android 语义可能不同）" if slot.needs_driver else ""
    head = (f"{short_label(slot.n)}：{slot.label}{driver}\n"
            f"方案槽码 0x{slot.code:02X} → 固件字节 0x{slot.marker:02X}")
    if slot.fkey is not None:
        return head + f" → 底层复用 {slot.legacy_name}（原厂 F 键 0x{slot.fkey:02X}）→ {usage}"
    return head + f"\n新增播放控制槽（{slot.legacy_name}）→ {usage}"


def describe(slot: MediaSlot) -> str:
    usage = (f" → Consumer 0x{slot.usage:04X}" if slot.usage is not None
             else " → 厂商/平台通道")
    fkey = (f"，{slot.legacy_name}（F 键 0x{slot.fkey:02X}）" if slot.fkey is not None
            else f"，{slot.legacy_name}")
    return (f"0x{slot.code:02X} = {slot.label}：槽号 0x{slot.marker:02X}{fkey}{usage}")


__all__ = [
    "SLOT_CODE_BASE", "MARKER_BASE", "SLOT_COUNT", "MARKER_MIN", "MARKER_MAX",
    "SLOT_HEX_DIGITS", "FKEY_SLOT_COUNT", "FKEY_BASE", "DECODE_DELTA",
    "LEGACY_SLOT_CODE_BASE", "LEGACY_CONSUMER_CODE_BASE",
    "LEGACY_CONSUMER_MARKER_BASE",
    "CONSUMER_SLOT_CODE_BASE", "CONSUMER_MARKER_BASE", "CONSUMER_SLOT_COUNT",
    "CONSUMER_MARKER_MIN", "CONSUMER_MARKER_MAX", "G24_CODE_BASE", "G24_DECODE_DELTA",
    "MediaSlot", "MEDIA_SLOTS", "USAGE_ALIASES",
    "slot_hex", "slot_by_code", "slot_by_marker", "marker_for_slot",
    "fkey_for_slot", "ble_code_for_marker", "g24_code_for_marker",
    "parse_media_target", "is_consumer_usage", "is_media_marker",
    "is_consumer_marker", "media_options", "short_label", "grid_label",
    "media_name", "keycap_name", "media_tooltip", "describe",
]
