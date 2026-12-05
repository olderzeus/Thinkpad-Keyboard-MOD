"""HID 键码 / 报告解析 —— 纯 Python，零 Qt、零第三方依赖。

用途：把 Windows Raw Input 键盘事件里的 **PS/2 Set 1 scan code** 还原成
固件键码表使用的 **HID Usage ID(0x00–0xFF)**，并按当前按住的键组装
标准 8 字节 Boot Keyboard 报告（可直接与固件 ``0x2000158C`` 报告缓冲对照）。

固件侧口径（见 docs/FIRMWARE_MOD_FLOW.md）：

* 键码表 ``0x2CBF0`` / ``0x4A6FA`` 存的就是 HID Usage ID；
* 报告 ``[0]`` = modifier 位图，``[1]`` 保留，``[2..7]`` = 最多 6 个键码。

Windows 不会把键盘原始 HID report 交给普通进程（系统独占），因此用
Raw Input 取键盘事件，再由本模块把 scan code 反查回 HID CODE。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, Iterable, Optional, Tuple

from core.key_names import CONSUMER_USAGES

# -- Raw Input RAWKEYBOARD.Flags 位 -----------------------------------------
RI_KEY_BREAK = 0x01   # 1 = 释放
RI_KEY_E0 = 0x02      # 1 = 前面有 E0 扩展前缀
RI_KEY_E1 = 0x04      # 1 = 前面有 E1 扩展前缀

# -- HID modifier 位（Usage 0xE0..0xE7 -> report[0] 的位） ------------------
MODIFIER_BITS: Dict[int, int] = {
    0xE0: 0x01,  # LeftControl
    0xE1: 0x02,  # LeftShift
    0xE2: 0x04,  # LeftAlt
    0xE3: 0x08,  # Left GUI / Win
    0xE4: 0x10,  # RightControl
    0xE5: 0x20,  # RightShift
    0xE6: 0x40,  # RightAlt
    0xE7: 0x80,  # Right GUI / Win
}

HID_ERROR_ROLL_OVER = 0x01

# Windows 把部分 Consumer 用法翻译成系统虚拟键后，会额外投递一条
# RAWKEYBOARD 事件（MakeCode=0、E0 前缀、VKey=VK_VOLUME_* / VK_MEDIA_*）。
# 它没有对应的 HID Usage ID，不是固件上报的第二个键码。
# 2026-11-15 蓝牙模式实机导出 hid_codes.csv 确认：音量±/静音各伴生一条，
# 亮度（0x006F/0x0070）没有（Windows 无对应 VK）。
MEDIA_VKEY_RANGE = range(0xAD, 0xB8)   # VK_VOLUME_MUTE .. VK_LAUNCH_APP2

# -- PS/2 Set 1 scan code (无前缀) -> HID Usage ID ---------------------------
SCAN_TO_HID: Dict[int, int] = {
    0x01: 0x29,  # Escape
    0x02: 0x1E, 0x03: 0x1F, 0x04: 0x20, 0x05: 0x21, 0x06: 0x22,
    0x07: 0x23, 0x08: 0x24, 0x09: 0x25, 0x0A: 0x26, 0x0B: 0x27,
    0x0C: 0x2D, 0x0D: 0x2E, 0x0E: 0x2A, 0x0F: 0x2B,  # - = Backspace Tab
    0x10: 0x14, 0x11: 0x1A, 0x12: 0x08, 0x13: 0x15, 0x14: 0x17,
    0x15: 0x1C, 0x16: 0x18, 0x17: 0x0C, 0x18: 0x12, 0x19: 0x13,
    0x1A: 0x2F, 0x1B: 0x30, 0x1C: 0x28, 0x1D: 0xE0,  # [ ] Enter LCtrl
    0x1E: 0x04, 0x1F: 0x16, 0x20: 0x07, 0x21: 0x09, 0x22: 0x0A,
    0x23: 0x0B, 0x24: 0x0D, 0x25: 0x0E, 0x26: 0x0F, 0x27: 0x33,
    0x28: 0x34, 0x29: 0x35, 0x2A: 0xE1, 0x2B: 0x31,
    0x2C: 0x1D, 0x2D: 0x1B, 0x2E: 0x06, 0x2F: 0x19, 0x30: 0x05,
    0x31: 0x11, 0x32: 0x10, 0x33: 0x36, 0x34: 0x37, 0x35: 0x38,
    0x36: 0xE5, 0x37: 0x55, 0x38: 0xE2, 0x39: 0x2C,  # RShift KP* LAlt Space
    0x3A: 0x39,  # CapsLock
    0x3B: 0x3A, 0x3C: 0x3B, 0x3D: 0x3C, 0x3E: 0x3D, 0x3F: 0x3E,
    0x40: 0x3F, 0x41: 0x40, 0x42: 0x41, 0x43: 0x42, 0x44: 0x43,  # F1..F10
    0x45: 0x53, 0x46: 0x47,  # NumLock / ScrollLock
    0x47: 0x5F, 0x48: 0x60, 0x49: 0x61, 0x4A: 0x56,  # KP7 KP8 KP9 KP-
    0x4B: 0x5C, 0x4C: 0x5D, 0x4D: 0x5E, 0x4E: 0x57,  # KP4 KP5 KP6 KP+
    0x4F: 0x59, 0x50: 0x5A, 0x51: 0x5B, 0x52: 0x62, 0x53: 0x63,
    0x54: 0x46,  # PrintScreen（SysRq 的 Set1 0x54）
    0x56: 0x64,  # ISO 额外键 \|（非 US 布局）
    0x57: 0x44, 0x58: 0x45,  # F11 / F12
}

# -- E0 扩展 scan code -> HID Usage ID --------------------------------------
SCAN_E0_TO_HID: Dict[int, int] = {
    0x1C: 0x58,  # KP Enter
    0x1D: 0xE4,  # RightControl
    0x35: 0x54,  # KP /
    0x37: 0x46,  # PrintScreen（E0 37 形式）
    0x38: 0xE6,  # RightAlt
    0x47: 0x4A,  # Home
    0x48: 0x52,  # Up
    0x49: 0x4B,  # PageUp
    0x4B: 0x50,  # Left
    0x4D: 0x4F,  # Right
    0x4F: 0x4D,  # End
    0x50: 0x51,  # Down
    0x51: 0x4E,  # PageDown
    0x52: 0x49,  # Insert
    0x53: 0x4C,  # Delete
    0x5B: 0xE3,  # Left GUI / Win
    0x5C: 0xE7,  # Right GUI / Win
    0x5D: 0x65,  # Application / Menu
    0x5E: 0x66,  # Power
    0x5F: 0x67,  # Sleep
}


def scan_to_hid(make_code: int, flags: int = 0) -> Optional[int]:
    """把 Raw Input 的 ``MakeCode`` + ``Flags`` 转成 HID Usage ID。

    E0 前缀（``RI_KEY_E0``）走扩展表以区分左右 Ctrl/Alt/Win、小键盘 Enter、
    方向键等；E1 前缀（Pause）与多媒体 Vendor 键不在 Keyboard Page 内，
    返回 ``None`` 由上层标注为「未知」。
    """
    if flags & RI_KEY_E1:
        return None
    if flags & RI_KEY_E0:
        return SCAN_E0_TO_HID.get(make_code & 0xFF)
    return SCAN_TO_HID.get(make_code & 0xFF)


def is_modifier(hid: Optional[int]) -> bool:
    return hid in MODIFIER_BITS


def modifier_bit(hid: Optional[int]) -> int:
    return MODIFIER_BITS.get(hid, 0)  # type: ignore[arg-type]


def build_boot_report(held: Iterable[int]) -> Tuple[bytes, bool]:
    """按当前按住的 HID Usage 集合组装 8 字节 Boot Keyboard 报告。

    返回 ``(report, rollover)``；超过 6 个普通键时按 HID 规范把
    ``[2..7]`` 全部填 ``0x01``（ErrorRollOver），``rollover=True``。
    """
    keys = sorted(set(int(k) for k in held))
    mods = 0
    plain: list[int] = []
    for k in keys:
        bit = MODIFIER_BITS.get(k)
        if bit:
            mods |= bit
        else:
            plain.append(k)
    rollover = len(plain) > 6
    body = [HID_ERROR_ROLL_OVER] * 6 if rollover else plain + [0x00] * (6 - len(plain))
    return bytes([mods & 0xFF, 0x00] + [b & 0xFF for b in body]), rollover


@dataclass(frozen=True)
class HidEvent:
    """一条可展示 / 可导出的键盘事件（已还原成 HID CODE）。"""

    time: str
    device: str
    direction: str          # "DOWN" / "UP"
    make_code: int
    flags: int
    vkey: int
    hid: Optional[int]
    name: str
    raw_hex: str = ""      # Consumer 事件专用：原始报告字节；键盘事件为空

    @property
    def hid_text(self) -> str:
        return "--" if self.hid is None else f"0x{self.hid:02X}"

    @property
    def prefix(self) -> str:
        if self.flags & RI_KEY_E1:
            return "E1"
        if self.flags & RI_KEY_E0:
            return "E0"
        return "--"

    def as_row(self) -> Tuple[str, ...]:
        return (
            self.time, self.device, self.direction,
            f"0x{self.make_code:02X}", self.prefix, self.hid_text,
            self.name, f"0x{self.vkey:02X}", f"0x{self.flags:02X}",
            self.raw_hex,
        )


def default_name(hid: Optional[int]) -> str:
    """无 KeyNameTable 时的名称回退。"""
    return "未知 HID" if hid is None else f"(0x{hid:02X})"


def parse_raw_keyboard(raw: dict,
                      name_fn: Optional[Callable[[Optional[int]], str]] = None,
                      now: Optional[datetime] = None) -> HidEvent:
    """把 :mod:`core.hid_rawinput` 给出的原始字典转成 :class:`HidEvent`。

    ``name_fn`` 由 UI 注入（一般是 ``KeyNameTable.name`` 的包装）；不传时
    用 ``default_name``。``now`` 供单测固定时间。
    """
    flags = int(raw.get("flags", 0))
    make_code = int(raw.get("make_code", 0))
    vkey = int(raw.get("vkey", 0))
    hid = scan_to_hid(make_code, flags)
    name = (name_fn or default_name)(hid)
    if (hid is None and make_code == 0
            and (flags & RI_KEY_E0) and vkey in MEDIA_VKEY_RANGE):
        # 系统翻译的媒体 VK：明确标注，避免被误读成「又丢了一个 HID CODE」。
        name = f"系统媒体 VK 0x{vkey:02X}（非 HID CODE）"
    ts = now or datetime.now()
    stamp = ts.strftime("%H:%M:%S.") + f"{ts.microsecond // 1000:03d}"
    return HidEvent(
        time=stamp,
        device=str(raw.get("device", "?")),
        direction="UP" if flags & RI_KEY_BREAK else "DOWN",
        make_code=make_code,
        flags=flags,
        vkey=vkey,
        hid=hid,
        name=name,
    )


# -- Consumer Control 页（0x0C）-----------------------------------------------
# 固件 @0x44648/0x4464C 把 16 位 usage 写进 [r2,#9]/[r2,#0xA]，与 6-key 数组
# 分离，并由 @0x44640 置独立报告标志（见 docs/HID_SUPPORT.md §6.2）。Windows
# 对这条 TLC 给的是 RIM_TYPEHID 原始报告，不是 RAWKEYBOARD scan code。
# 由于普通进程拿不到 Report Descriptor，这里用「多布局打分」做启发式识别：
# 16 位 LE（固件口径优先）、跳过 Report ID 的 16 位 LE、8 位 usage 数组。
# 无论能否解出用法，UI 都会显示原始报告 hex，不丢信息。

CONSUMER_USAGE_NAMES: Dict[int, str] = dict(CONSUMER_USAGES)
CONSUMER_USAGE_NAMES.update({
    0x30: "电源 Power", 0x31: "复位 Reset", 0x32: "睡眠 Sleep",
    0xB0: "播放 Play", 0xB1: "暂停 Pause", 0xB2: "录音 Record",
    0xB3: "快进 Fast Forward", 0xB4: "倒带 Rewind",
    0x183: "Consumer 配置 AL Consumer Control",
    0x182: "邮件阅读器 AL Email Reader",
    0x22B: "浏览器收藏/历史 AL Bookmarks",
})
KNOWN_CONSUMER_USAGES = frozenset(CONSUMER_USAGE_NAMES)

# (布局名, 起始偏移, 每字段字节数)；顺序即同分时的优先级
_CONSUMER_LAYOUTS = (("16LE", 0, 2), ("16LE@1", 1, 2), ("8", 0, 1), ("8@1", 1, 1))


def consumer_usage_name(usage: int) -> str:
    return CONSUMER_USAGE_NAMES.get(usage, f"未知用法 (0x{usage:04X})")


def _plausible_consumer(value: int) -> bool:
    """排除 Report ID / 填充字节：只留 Consumer 页常见用法区间。"""
    if value in KNOWN_CONSUMER_USAGES:
        return True
    return (0x30 <= value <= 0xEF) or (0x100 <= value <= 0x2FF)


@dataclass(frozen=True)
class ConsumerReport:
    """一份原始 Consumer 报告的解析结果。"""

    raw: bytes
    usages: Tuple[int, ...]
    layout: str            # 16LE / 16LE@1 / 8 / 8@1 / raw


def parse_consumer_report(raw: bytes,
                          hint_layout: Optional[str] = None) -> ConsumerReport:
    """启发式解析一份 Consumer 输入报告，返回其中的 16 位 usage 集合。

    对四种布局分别打分（已知用法权重更高），取最高分；同分时优先
    ``16LE``（固件把 usage 低/高字节写进相邻两字节，见 §6.2）。
    全零 / 解不出的报告返回 ``usages=()``，原始字节仍保留在 ``raw``。

    ``hint_layout`` 是同一设备上一份有效报告的布局：实机（2026-11-15 蓝牙
    ``hid_codes.csv``）松开报告为 ``10 00 00``，除了 Report ID 全零，四种
    布局都得 0 分。此时沿用上一份布局，避免 DOWN 显示 ``16LE@1``、UP 却
    显示 ``raw`` 被误读成解析失败。
    """
    data = bytes(raw or b"")
    best_rank = (0, -99)
    best_layout, best_usages = "raw", ()
    for idx, (name, off, width) in enumerate(_CONSUMER_LAYOUTS):
        vals = []
        for i in range(off, len(data) - width + 1, width):
            value = int.from_bytes(data[i:i + width], "little")
            if value and _plausible_consumer(value):
                vals.append(value)
        uniq = tuple(dict.fromkeys(vals))
        score = sum(3 if v in KNOWN_CONSUMER_USAGES else 1 for v in uniq)
        rank = (score, -idx)
        if score and rank > best_rank:
            best_rank, best_layout, best_usages = rank, name, uniq
    if (best_layout == "raw" and hint_layout and hint_layout != "raw"
            and len(data) >= 2 and not any(data[1:])):
        best_layout = hint_layout           # 松开 / 空报告沿用上次布局
    return ConsumerReport(raw=data, usages=best_usages, layout=best_layout)


@dataclass(frozen=True)
class ConsumerEvent:
    """一条可展示 / 可导出的 Consumer 报告事件（与键盘事件列结构一致）。"""

    time: str
    device: str
    direction: str          # "DOWN" / "UP" / "REPORT"
    usages: Tuple[int, ...]
    raw: bytes
    layout: str
    usage_page: int = 0x0C

    @property
    def primary(self) -> Optional[int]:
        return self.usages[0] if self.usages else None

    @property
    def hid_text(self) -> str:
        p = self.primary
        return "--" if p is None else f"0x{p:04X}"

    @property
    def name(self) -> str:
        if not self.usages:
            return "无用法（松开 / 空报告）"
        return "、".join(consumer_usage_name(u) for u in self.usages)

    @property
    def raw_hex(self) -> str:
        return " ".join(f"{b:02X}" for b in self.raw)

    def as_row(self) -> Tuple[str, ...]:
        return (
            self.time, self.device, self.direction,
            "RAW", f"0x{self.usage_page:02X}", self.hid_text,
            self.name, f"0x{self.usage_page:02X}", self.layout, self.raw_hex,
        )


def consumer_events_from_raw(
        raw: dict,
        held: Optional[set] = None,
        now: Optional[datetime] = None,
        hint_layout: Optional[str] = None) -> Tuple[list, set]:
    """把 ``RawInputReader.read()`` 的 ``kind="hid"`` 字典转成事件列表。

    按报告里的 usage 集合与 ``held`` 做差，得到 DOWN / UP；每条报告至少
    产生一行（差集为空时标 ``REPORT``），保证原始字节一定可见。
    ``hint_layout`` 由 UI 传入上次事件的布局，用于松开报告（见
    :func:`parse_consumer_report`）。返回 ``(events, 新的 held 集合)``。
    """
    current = set(held or ())
    ts = now or datetime.now()
    stamp = ts.strftime("%H:%M:%S.") + f"{ts.microsecond // 1000:03d}"
    device = str(raw.get("device", "?"))
    page = int(raw.get("usage_page", 0x0C) or 0x0C)
    events: list = []
    layout = hint_layout
    for chunk in raw.get("reports") or ():
        parsed = parse_consumer_report(bytes(chunk), layout)
        if parsed.layout != "raw":
            layout = parsed.layout
        new = set(parsed.usages)
        down, up = sorted(new - current), sorted(current - new)
        current = new
        pairs = [(u, "DOWN") for u in down] + [(u, "UP") for u in up]
        if not pairs:
            pairs = [(None, "REPORT")]
        for usage, direction in pairs:
            events.append(ConsumerEvent(
                time=stamp, device=device, direction=direction,
                usages=() if usage is None else (usage,),
                raw=parsed.raw, layout=parsed.layout, usage_page=page,
            ))
    return events, current
