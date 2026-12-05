"""阶段 3：Fn 层 256 B 数据区 + 9 站点 / 7 cave —— 纯 Python，零外部依赖。

⚠ **已废弃（2026-11-24）**：Fn 第二层、媒体 / Consumer 链、全部 HOOK / cave
站点与地址结论均基于实机不成立的旧前提，**整体作废，仅作历史存档**。
`fwmod.STAGE` 已改为 1，UI 与刷写流程不再调用本模块。
重新分析时不要引用本文件的任何结论。

设计依据（历史，已作废）：`docs/FIRMWARE_MOD_FLOW.md` §6 / §6.1.1（2026-11-14 末两条强制规则）、
`core/fn_media.py`（2026-11-15 新增「原厂 Fn+F1..F12 多媒体」编码规则）。

## Fn 层 256 B 块（@0x4AC00）
- `+0x00..+0x7F`（128 B）：Fn 层**目标键码表**，索引 = 矩阵 `idx = row*8 + col`。
- `+0x80..+0xFF`（128 B）：Fn 层 **mods 位图**，索引同；低 4 位 = Ctrl/Shift/Alt/Win。

## 四态语义（逐矩阵槽）
| 情形 | 条件 | 键码表单元 | mods 位图 |
|---|---|---|---|
| 媒体目标 | `fn_hotkey` 目标是已支持媒体槽码（`core/fn_media`） | 写私有标记（`0xF0–0xFB` / `0xE8–0xEC`） | `0`（强制） |
| 已定义 | 该键在 `fn_hotkey` 中有普通 HID 条目（且非禁止源键） | 写 `target` | 按 `hk.mods` 置位 |
| 保留集 | 第一层有效码 ∈ `F1–F12(0x3A–0x45)/Esc(0x29)/Del(0x4C)` 且用户未定义 | **写回 layer0 值**（保留原厂 Fn 媒体） | `0` |
| 未定义 | 其余槽（非保留、用户未定义） | `0x00`（规则①：不上报任何 HID 码） | `0` |

> 优先级：媒体目标/已定义 > 保留集 > 未定义。保留集键因属 `FORBIDDEN_SOURCES`，
> `fn_hotkey` 条目被拒绝，不会落入覆盖保留值（规则②）。
> 原厂 12 槽标记 `0xF0–0xFB` 由 HOOK-4 / BLE cave 解码成 `0x3A–0x45`，
> 交给**原厂 Fn+Fx 媒体层**；播放 5 槽标记 `0xE8–0xEC` 在 2.4G 解成
> `0xA2–0xA6`、在 BLE 解成 `D8/D5/D6/D7/DD`。
> **第一层（layer0）也支持全部 17 槽**（`fwmod._parse_layer0_value()` 把方案层
> 槽码/别名解析成单字节标记写入两张矩阵表）；解码**不再以 Fn 按住为门控**。
> 实测原厂两张 layer0 表值域 `0x00–0xE7`，不含这些标记，零副作用。

## Fn 层 cave（机器码见 fwstage3_templates）
- BLE  @0x4AA00：Fn 未按下 → 原厂 BLE 表；Fn 按下 → 读 `0x4AC00` 键码表；
  取码后若落在 `0xF0–0xFB` 则减 `0xB6` 解码为 `0x3A–0x45`。
- 2.4G @0x4AA40：Fn 未按下 → 原厂 2.4G 表；Fn 按下 → 读 `0x4AC80` mods 位图
  展开并追加 `0xE0+bit`，返 `0x4AC00`（站点随后 `sub.w r8,r8,#0x80`）。
- **HOOK-3 @0x4AB00（挂 `0x23AC6`）**：原生 BLE 修饰组装入口，复刻 2 指令、
  Fn 按下时把 `FN_MODS_BY_KEY[r3]` OR 进 BLE 报告 `report[0]`（`[r1]`），
  实现 **BT mods 双模式生效**。2026-11-24 修正：此处 `r0` 是按下键列表序号，
  `r3=TBL_A[r0]` 才是键码；原实现误用 `r0` 查矩阵坐标表 `FN_MODS[0x4AC80]`，
  读到的几乎总是 0，故 BLE 热键修饰始终无效。`0x4AC80` 现在只供 2.4G cave 使用。
- **HOOK-4 @0x4AB40（挂 `0x41282`）**：复刻 `ldrb.w sl,[r8,ip]` 后
  **无条件**把 `0xF0–0xFB` 解码成 `0x3A–0x45`，并把 `0xE8–0xEC` 解成 `0xA2–0xA6`。
- **BLEMED @0x4AB80（挂 `0x1EADC`）**：BLE 播放码 `0xE8–0xEC → D 码`。
- **WRITER @0x4ABC0（挂 `0x2A440`）**：BLE writer 入口 `DD → 0x00CD`。
- **G24KEEP @0x4ABE0（挂 `0x41520`）**：2.4G 状态机保留 `A2–A6`，避免改成 `0xFE`。
- 9 个站点改写为 `bl <cave>`。

⚠ 本阶段 hook 沿用历史 v6/v8 的静态验证路径，**尚未实机验证**。
HOOK-4 / BLE 多媒体解码同样只做了 capstone 反汇编 + 结构校验，实机未验证。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from core import fn_media, fwstage3_templates as T
from core import fwmap
from core.fwmap import matrix_of_address
from core.layout import key_ref, same_as_default_ref

# ---------------------------------------------------------------------------
# 地址常量
# ---------------------------------------------------------------------------
FN_LAYER_BLOCK = 0x4AC00            # 256 B 块基址
FN_TABLE = 0x4AC00                 # 键码表（+0x00..+0x7F）
FN_MODS = 0x4AC80                  # mods 位图（+0x80..+0xFF），2.4G 按矩阵 idx 索引
FN_MODS_BY_KEY = T.FN_MODS_BY_KEY  # 0x4AD00，BLE mods 表（256 B，按键码索引）
TBL_A = T.TBL_A                    # 0x23AC6 RAM 表：TBL_A[r0]=键码，r0=按下键序号
BLOCK_LEN = 256
KEYCODE_LEN = 128
MODS_LEN = 128

CAVES = T.CAVES                    # 8 cave：BLE/G24/HOOK3/HOOK4/BLEMED/WRITER/G24KEEP/MEDIA
SITES = T.SITES                    # 9 站点（MEDIA 由 BLE cave 内部跳转，不占站点）
SITE_SIZE = T.SITE_SIZE
SITE_ORIG = T.SITE_ORIG

# 保留集：原厂已在 Fn 层定义这些键 —— 规则②强制保留原厂行为（不写 0x00）
RESERVED_CODES = frozenset(range(0x3A, 0x46)) | {0x29, 0x4C}   # F1–F12 / Esc / Del

# 禁止作为 fn_hotkey 源键（含保留集 + Fn + 修饰键），与 M2 fwhook.FORBIDDEN_SOURCES 同口径
FORBIDDEN_SOURCES = (RESERVED_CODES
                     | frozenset({0xAF})
                     | frozenset(range(0xE0, 0xE8)))

MOD_BITS = {"Ctrl": 0x01, "Shift": 0x02, "Alt": 0x04, "Win": 0x08}

NOP = b"\x00\xbf"


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Change:
    offset: int
    data: bytes
    label: str


@dataclass
class Stage3Plan:
    block_keycode: bytes = b""
    block_mods: bytes = b""
    block_mods_by_key: bytes = b""  # BLE HOOK-3 用：index = 键码
    changes: List[Change] = field(default_factory=list)
    written: List[Tuple[int, int, int]] = field(default_factory=list)   # (key_id, target, mods_bits)
    # 媒体目标：(key_id, 槽号 n)；具体编码由 fn_media.MEDIA_SLOTS[n] 提供
    media: List[Tuple[int, int]] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.changes)


# ---------------------------------------------------------------------------
# 小工具（避免与 fwmod 循环 import）
# ---------------------------------------------------------------------------
def _parse_layer0_value(raw) -> Optional[int]:
    """把 layer0 值解析成**写入 1 字节矩阵的字节**，与 fwmod 口径一致。

    接受 2 位 HID 码原样，以及 ``fn_media`` 的 17 个媒体槽码
    （``0x00F0–0x00FB`` / ``0x0100–0x0104`` + Consumer 别名）→ 单字节私有标记。
    这样第一层设为媒体的键仍可被正确判定为"非禁止源键"，从而允许定义第二层。
    """
    if isinstance(raw, int):
        return raw if 0 <= raw <= 0xFF else None
    slot = fn_media.parse_media_target(raw)
    if slot is not None:
        return slot.marker
    s = str(raw).strip()
    body = s[2:] if s.lower().startswith("0x") else s
    if not body or len(body) > 2:
        return None
    try:
        value = int(body, 16)
    except ValueError:
        return None
    return value if 0 <= value <= 0xFF else None


def effective_code(cell, profile) -> Optional[int]:
    """该键生效定义键码（cfg key_id 叠加 layer0），非法返回 None。"""
    ref = key_ref(cell)
    raw = profile.remap.layer0.get(ref) if profile is not None else None
    if raw is None:
        return cell.key_id
    value = _parse_layer0_value(raw)
    if value is None:
        return None
    if same_as_default_ref(ref, raw):
        return cell.key_id
    return value


def _parse_hex(val: str) -> Optional[int]:
    try:
        return int(str(val), 16)
    except (TypeError, ValueError):
        return None


def _parse_target(target: str) -> Optional[int]:
    """返回 2 位 hex 目标键码；16 位 Consumer 码 / 非法 → None。"""
    if not target or not target.strip():
        return None
    raw = target.strip()
    body = raw[2:] if raw.lower().startswith("0x") else raw
    if len(body) > 2:
        return None                    # Consumer/多媒体（16 位），暂不支持
    v = _parse_hex(body)
    return v if v is not None and 0 <= v <= 0xFF else None


def _encode_bl(frm: int, to: int) -> bytes:
    """Thumb-2 `bl` 编码（与 core/fwstage2.py 同算法）。"""
    off = to - (frm + 4)
    if not (-(1 << 24) <= off < (1 << 24)):
        raise ValueError(f"bl 目标超出 ±16MB: 0x{frm:X} → 0x{to:X}")
    if off & 1:
        raise ValueError("bl 目标必须 2 字节对齐")
    s = (off >> 24) & 1
    i1 = (off >> 23) & 1
    i2 = (off >> 22) & 1
    hw1 = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    hw2 = 0xD000 | (((1 - i1) ^ s) << 13) | (((1 - i2) ^ s) << 11) | ((off >> 1) & 0x7FF)
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


# ---------------------------------------------------------------------------
# 256 B 块四态生成
# ---------------------------------------------------------------------------
def build_block(board, profile, matrix_plan):
    """构造 Fn 层 256 B 块（键码表 + mods 位图）。

    返回 ``(keycode, mods, written, skipped, media)``；``media`` 是媒体槽
    列表 ``(key_id, n)``，编码细节见 ``fn_media.MEDIA_SLOTS[n]``。

    四态语义见模块 docstring：
    - 默认全 `0x00`（规则①：未定义不上报）；
    - 保留集槽写回 layer0 值（规则②：保留原厂 Fn 媒体）；
    - `fn_hotkey` 的普通 HID 目标 → 写 target + mods；
    - `fn_hotkey` 的原厂多媒体目标 → 写私有标记 0xF0–0xFB，mods 强制 0。
    """
    base = matrix_plan.table          # 128 B，全量生成的 layer0 表
    keycode = bytearray(KEYCODE_LEN)  # 默认 0x00（规则①）
    mods = bytearray(MODS_LEN)
    written: List[Tuple[int, int, int]] = []
    media: List[Tuple[int, int]] = []
    skipped: List[str] = []

    cells = {}
    for c in board.present_keys():
        if c.key_id is not None and c.key_id not in cells:
            cells[c.key_id] = c

    # 第一步：保留集槽写回 layer0 值（规则②）
    for cell in board.present_keys():
        if cell.is_gpio:
            continue
        rc = matrix_of_address(cell.address)
        if rc is None:
            continue
        eff = effective_code(cell, profile)
        if eff is None or eff not in RESERVED_CODES:
            continue
        idx = rc[0] * 8 + rc[1]
        keycode[idx] = base[idx]      # 写回 layer0 值，保留原厂 Fn 媒体

    # 第二步：写入用户定义的 fn_hotkey（已定义覆盖），拒绝禁止源键
    for ref, hk in (profile.remap.fn_hotkey or {}).items():
        kid = _parse_hex(ref)
        cell = cells.get(kid)
        if cell is None:
            skipped.append(f"{ref}：盘体无此键")
            continue
        if cell.is_gpio:
            skipped.append(f"{ref}：GPIO 键（address=0xFF），不经过矩阵，不可作第二层对象")
            continue
        eff = effective_code(cell, profile)
        if eff is None:
            skipped.append(f"{ref}：第一层有效值非法，无法判定禁止集")
            continue
        if eff in FORBIDDEN_SOURCES:
            skipped.append(
                f"{ref}：第一层有效值 0x{eff:02X}（Fn/修饰键/Esc/Del/F 键），"
                f"不允许拥有第二层定义（规则②保留原厂 Fn 行为）")
            continue
        rc = matrix_of_address(cell.address)
        if rc is None:
            skipped.append(f"{ref}：矩阵坐标非法（{cell.address!r}）")
            continue
        idx = rc[0] * 8 + rc[1]

        # 2a) 原厂 Fn+F1..F12 多媒体目标：写私有标记，HOOK-4/BLE cave 运行时解码
        slot = fn_media.parse_media_target(hk.target) if hk.target else None
        if slot is not None:
            keycode[idx] = slot.marker
            mods[idx] = 0            # 媒体键不走键盘页修饰通道，强制清零
            media.append((kid, slot.n))
            if hk.mods:
                skipped.append(
                    f"{ref}：多媒体目标 {hk.target!r} 不与修饰键组合，"
                    f"已忽略 mods={'/'.join(hk.mods)}（Fn 层 mods 位图写 0）")
            continue

        target = _parse_target(hk.target) if hk.target else None
        if target is None:
            if hk.target and fn_media.is_consumer_usage(hk.target):
                skipped.append(
                    f"{ref}：目标 {hk.target!r} 不是已支持的媒体功能，"
                    f"本次支持 17 项（原厂 F1–F12 0x00F0–0x00FB + "
                    f"播放控制 0x0100–0x0104），该条目未生效")
            else:
                skipped.append(
                    f"{ref}：目标 {hk.target!r} 暂不支持"
                    f"（仅 0x00–0xFF 两位键码或媒体槽码 "
                    f"0x00F0–0x00FB / 0x0100–0x0104）")
            continue
        if target == 0xAF:
            skipped.append(f"{ref}：目标 0xAF 是 Fn（层键），不是可上报键码")
            continue
        if target > 0xE7:
            skipped.append(f"{ref}：目标 0x{target:02X} 超出标准键盘页上限 0xE7")
            continue
        bits = 0
        unknown = []
        for m in hk.mods:
            b = MOD_BITS.get(m)
            if b is None:
                unknown.append(m)
            else:
                bits |= b
        if unknown:
            skipped.append(f"{ref}：未知修饰键 {'/'.join(unknown)}（已忽略）")
        keycode[idx] = target
        mods[idx] = bits
        written.append((kid, target, bits))

    return bytes(keycode), bytes(mods), written, skipped, media


# ---------------------------------------------------------------------------
# 前置检查 / 计划 / 写入 / 后置校验
# ---------------------------------------------------------------------------
def _cave_for_site(key: str) -> int:
    """站点 → 目标 cave（9 站点 / 7 cave 的唯一映射口径）。"""
    if key in ("HOOK3", "HOOK4", "BLEMED", "WRITER", "G24KEEP"):
        return CAVES[key]
    if key in ("BLE1", "BLE2", "BLE3"):
        return CAVES["BLE"]
    return CAVES["G24"]              # "G24"


def _cave_blobs() -> Tuple[Tuple[str, bytes], ...]:
    return (("BLE", bytes.fromhex(T.CAVE_BLE_HEX)),
            ("G24", bytes.fromhex(T.CAVE_G24_HEX)),
            ("HOOK3", bytes.fromhex(T.CAVE_HOOK3_HEX)),
            ("HOOK4", bytes.fromhex(T.CAVE_HOOK4_HEX)),
            ("BLEMED", bytes.fromhex(T.CAVE_BLEMED_HEX)),
            ("WRITER", bytes.fromhex(T.CAVE_WRITER_HEX)),
            ("G24KEEP", bytes.fromhex(T.CAVE_G24KEEP_HEX)),
            ("MEDIA", bytes.fromhex(T.CAVE_MEDIA_HEX)))


def precheck(fw: bytes) -> List[str]:
    """写入前结构检查：9 站点原厂字节 + 7 cave 空闲。返回问题列表。"""
    errs: List[str] = []
    for key, site in SITES.items():
        want = bytes.fromhex(SITE_ORIG[site])
        got = bytes(fw[site:site + len(want)])
        if got != want:
            errs.append(
                f"Fn 层站点 {key} @0x{site:X} 已不是原厂字节"
                f"（{got.hex(' ')} ≠ {want.hex(' ')}）：拒绝在该固件上打阶段 3 hook")
    for key, blob in _cave_blobs():
        base = CAVES[key]
        seg = bytes(fw[base:base + len(blob)])
        if seg != b"\xff" * len(blob):
            errs.append(f"Fn 层 cave {key} @0x{base:X} 不是空闲 0xFF 区")
    if bytes(fw[FN_MODS_BY_KEY:FN_MODS_BY_KEY + 256]) != b"\xff" * 256:
        errs.append(f"BLE mods 表 @0x{FN_MODS_BY_KEY:X} 不是空闲 0xFF 区（拒绝二次 MOD）")
    tbl_len = len(T.MEDIA_USAGE_BYTES)
    if bytes(fw[T.MEDIA_TBL:T.MEDIA_TBL + tbl_len]) != b"\xff" * tbl_len:
        errs.append(f"第一层媒体 usage 表 @0x{T.MEDIA_TBL:X} 不是空闲 0xFF 区（拒绝二次 MOD）")
    return errs


def plan(fw: bytes, board, profile, matrix_plan) -> Tuple[Stage3Plan, List[str]]:
    """生成阶段 3 的全部字节改动（不写入）。"""
    errs = precheck(fw)
    if errs:
        return Stage3Plan(), errs

    keycode, mods, written, skipped, media = build_block(board, profile, matrix_plan)

    # BLE HOOK-3 只能拿到「当前键码」（r3=TBL_A[r0]，r0 是按下键序号），
    # 因此 mods 必须另存一份按键码索引的表，不能复用 2.4G 的矩阵坐标表 FN_MODS。
    mods_by_key = bytearray(256)
    conflicts: List[str] = []
    for kid, target, bits in written:
        if not bits or target == 0:
            continue
        old = mods_by_key[target]
        if old and old != bits:
            conflicts.append(f"0x{kid:02X}→0x{target:02X}")
        mods_by_key[target] |= bits

    p = Stage3Plan(block_keycode=keycode, block_mods=mods,
                   block_mods_by_key=bytes(mods_by_key),
                   written=written, skipped=skipped, media=media)

    # 两块 256 B 数据表
    p.changes.append(Change(FN_TABLE, bytes(keycode), "Fn 层键码表（256B 块 +0x00）"))
    p.changes.append(Change(FN_MODS, bytes(mods), "Fn 层 mods 位图（256B 块 +0x80，2.4G）"))
    p.changes.append(Change(FN_MODS_BY_KEY, bytes(mods_by_key),
                            "BLE mods 表（256B，按键码索引，HOOK-3）"))

    # 7 个 cave
    cave_labels = {
        "BLE": "Fn 层选择 cave（BLE，含 F1–F12 标记解码）",
        "G24": "Fn 层选择 cave（2.4G）",
        "HOOK3": "BT mods cave（HOOK-3）",
        "HOOK4": "2.4G 媒体解码 cave（HOOK-4）",
        "BLEMED": "BLE 播放控制码 cave（E8–EC → D 码）",
        "WRITER": "BLE writer cave（DD → 0xCD）",
        "G24KEEP": "2.4G 状态机 cave（保留 A2–A6）",
        "MEDIA": "第一层媒体直出 cave（标记 → Consumer usage）",
    }
    for key, blob in _cave_blobs():
        p.changes.append(Change(CAVES[key], blob,
                                f"{cave_labels[key]} @0x{CAVES[key]:X}"))
    p.changes.append(Change(T.MEDIA_TBL, T.MEDIA_USAGE_BYTES,
                            f"第一层媒体 usage 表 @0x{T.MEDIA_TBL:X}"))

    # 9 个站点 → bl
    for key, site in SITES.items():
        cave = _cave_for_site(key)
        payload = _encode_bl(site, cave) + NOP * ((SITE_SIZE[key] - 4) // 2)
        assert len(payload) == SITE_SIZE[key]
        p.changes.append(Change(site, payload, f"Fn 层站点 {key} → bl 0x{cave:X}"))

    reserved = sum(1 for i in range(KEYCODE_LEN)
                   if keycode[i] == matrix_plan.table[i]
                   and matrix_plan.table[i] in RESERVED_CODES)
    fkey_count = sum(1 for _, n in media if n < fn_media.FKEY_SLOT_COUNT)
    playback_count = len(media) - fkey_count
    p.notes.append(
        f"Fn 层 256B 块四态：已定义 {len(written)} 条、媒体目标 {len(media)} 条"
        f"（原厂 F1–F12 {fkey_count} + 播放控制 {playback_count}）、"
        f"保留原厂 {reserved} 槽（F1–F12/Esc/Del 写回 layer0）、"
        f"其余 {KEYCODE_LEN - len(written) - reserved - len(media)} 槽写 0x00（规则①不上报）")
    for kid, n in media:
        p.notes.append(f"媒体槽（源键 0x{kid:02X}）："
                       + fn_media.describe(fn_media.MEDIA_SLOTS[n]))
    p.notes.append(
        "Fn 层选择 hook：BLE 三站点 + 2.4G 取表一站点 + HOOK-3（0x23AC6 BT mods）"
        "+ HOOK-4（0x41282 2.4G 取码）+ BLEMED（0x1EADC 播放码）"
        "+ WRITER（0x2A440 DD→CD）+ G24KEEP（0x41520 保留 A2–A6）"
        "共 9 站点改 bl → 8 个 cave（MEDIA 由 BLE cave 内部 b 进入，不额外占站点）；"
        "Fn 松开时仍走原厂表，四态只影响 Fn 按住取码")
    p.notes.append(
        "原厂 F1–F12 在 Fn 层仍走私有标记 0xF0–0xFB：BLE cave / HOOK-4 减 0xB6 "
        "解码成 F 键码 0x3A–0x45，交给原厂 Fn+Fx 媒体层；"
        "播放控制 5 键方案码 0x0100–0x0104 → 固件标记 0xE8–0xEC："
        "2.4G 解成 A2–A6 后由 G24KEEP 保留、"
        "BLE 解成 D8/D5/D6/D7/DD 后由 WRITER 补 0xCD；所有媒体槽 mods 强制 0")
    p.notes.append(
        "媒体直出（MEDIA cave @0x4AE00，2026-11-24 第二版）：BLE 取到 0xE8–0xFB 时统一"
        "跳入 MEDIA cave，按 20B 表翻成 Consumer usage 低字节写入 0x20002104、把 "
        "0x20001D93（media flag）置 1，并把 KEY 改成 0xCF —— 0xCF 不落入任何原厂分支"
        "（非 F0/D0、非 0x3A–0x45、非 0xE0–0xE7），因此不写键缓冲，writer 的"
        "「[sp+4..6] 全 0xFF」前置条件得以保持，随后由原厂 0x2A3EC 以 report 5 直出；"
        "第一层与 Fn 层走同一条路，不再依赖 BLEMED 的跨周期时序。"
        "支持 下一曲 0xB5 / 上一曲 0xB6 / 停止 0xB7 / 弹出 0xB8 / 播放暂停 0xCD / "
        "静音 0xE2 / 音量− 0xEA / 音量+ 0xE9 / 亮度− 0x70 / 亮度+ 0x6F；"
        "其余槽（麦克风静音需驱动、F7/F8 系统组合键、浏览器 0x0221–0x0224 超出 1 字节、"
        "ThinkVantage）无 1 字节 usage，回退原「解成 F 键码」路径")
    p.notes.append(
        "BT mods 索引修正：HOOK-3 @0x23AC6 的 r0 是「已按下键列表」序号，"
        "先由 r3=TBL_A[r0] 取键码，再按键码查 0x4AD00 的 256B mods 表；"
        "0x4AC80 矩阵坐标表只供 2.4G cave 使用（原实现用 r0 直查 0x4AC80，热键修饰无效）")
    if conflicts:
        p.notes.append(
            "⚠ BLE mods 表按键码索引，以下源键共用目标键码但修饰不同，"
            "BLE 模式会合并修饰位（2.4G 仍按各自矩阵槽独立） ：" + "、".join(conflicts))
    if skipped:
        p.notes.append(f"未生效 {len(skipped)} 条（已列入报告）")
    p.notes.append(
        "⚠ 阶段 3 hook 沿用历史 v6/v8 静态验证路径，尚未实机验证；"
        "BT mods 已由 HOOK-3（@0x23AC6）实现，与 2.4G mods 共同构成 mods 双模式生效；"
        "HOOK-4 / BLEMED / WRITER / G24KEEP 同样仅完成 capstone 反汇编 + 结构校验，实机未验证")
    return p, []


def apply(patched: bytearray, plan: Stage3Plan) -> None:
    for ch in plan.changes:
        patched[ch.offset:ch.offset + len(ch.data)] = ch.data


def verify(patched: bytes, plan: Stage3Plan) -> List[str]:
    """后置语义复核：站点 bl 目标、cave 字节、256B 块内容。"""
    errs: List[str] = []
    for ch in plan.changes:
        got = bytes(patched[ch.offset:ch.offset + len(ch.data)])
        if got != ch.data:
            errs.append(f"{ch.label} @0x{ch.offset:X} 写入后字节不符")

    for key, site in SITES.items():
        cave = _cave_for_site(key)
        want = _encode_bl(site, cave)
        if bytes(patched[site:site + 4]) != want:
            errs.append(f"Fn 层站点 {key} @0x{site:X} 的 bl 目标不是 0x{cave:X}")
        tail = bytes(patched[site + 4:site + SITE_SIZE[key]])
        if tail != NOP * ((SITE_SIZE[key] - 4) // 2):
            errs.append(f"Fn 层站点 {key} @0x{site:X} 的 nop 填充不完整")

    for key, blob in _cave_blobs():
        base = CAVES[key]
        if bytes(patched[base:base + len(blob)]) != blob:
            errs.append(f"Fn 层 cave {key} @0x{base:X} 字节与模板不一致")

    if bytes(patched[FN_TABLE:FN_TABLE + KEYCODE_LEN]) != plan.block_keycode:
        errs.append("Fn 层键码表与按方案生成的内容不一致")
    if bytes(patched[FN_MODS:FN_MODS + MODS_LEN]) != plan.block_mods:
        errs.append("Fn 层 mods 位图与按方案生成的内容不一致")
    if bytes(patched[FN_MODS_BY_KEY:FN_MODS_BY_KEY + 256]) != plan.block_mods_by_key:
        errs.append("BLE mods 表（按键码索引）与按方案生成的内容不一致")
    # 四态语义（媒体标记 / 保留集写回 layer0 / 未定义 0x00）已在 build_block 内保证，
    # 此处核对「写入字节与 plan 完全一致」以及多媒体标记槽的 mods 强制清零。
    for i, v in enumerate(plan.block_keycode):
        if fn_media.is_consumer_marker(v) and plan.block_mods[i] != 0:
            errs.append(f"多媒体标记 0x{v:02X} 所在槽 r{i // 8}c{i % 8} "
                        f"的 mods 位图未清零")
    return errs


# ---------------------------------------------------------------------------
# 差异白名单（供 fwmod.verify_stage1 使用）
# ---------------------------------------------------------------------------
def writable_regions() -> Tuple[Tuple[int, int, str], ...]:
    out = [
        (SITES["BLE1"], SITE_SIZE["BLE1"], "阶段3 Fn层 BLE 站点1"),
        (SITES["BLE2"], SITE_SIZE["BLE2"], "阶段3 Fn层 BLE 站点2"),
        (SITES["BLE3"], SITE_SIZE["BLE3"], "阶段3 Fn层 BLE 站点3"),
        (SITES["G24"], SITE_SIZE["G24"], "阶段3 Fn层 2.4G 取表站点"),
        (SITES["HOOK3"], SITE_SIZE["HOOK3"], "阶段3 Fn层 HOOK-3 站点（BT mods @0x23AC6）"),
        (SITES["HOOK4"], SITE_SIZE["HOOK4"], "阶段3 Fn层 HOOK-4 站点（2.4G 取码 @0x41282）"),
        (SITES["BLEMED"], SITE_SIZE["BLEMED"], "阶段3 Fn层 BLEMED 站点（播放码 @0x1EADC）"),
        (SITES["WRITER"], SITE_SIZE["WRITER"], "阶段3 Fn层 WRITER 站点（DD→CD @0x2A440）"),
        (SITES["G24KEEP"], SITE_SIZE["G24KEEP"], "阶段3 Fn层 G24KEEP 站点（保留 A2–A6 @0x41520）"),
        (CAVES["BLE"], len(T.CAVE_BLE_HEX) // 2, "阶段3 Fn层 BLE cave（含多媒体解码）"),
        (CAVES["G24"], len(T.CAVE_G24_HEX) // 2, "阶段3 Fn层 2.4G cave"),
        (CAVES["HOOK3"], len(T.CAVE_HOOK3_HEX) // 2, "阶段3 Fn层 HOOK-3 cave（BT mods）"),
        (CAVES["HOOK4"], len(T.CAVE_HOOK4_HEX) // 2, "阶段3 Fn层 HOOK-4 cave（多媒体解码）"),
        (CAVES["BLEMED"], len(T.CAVE_BLEMED_HEX) // 2, "阶段3 Fn层 BLEMED cave（播放码）"),
        (CAVES["WRITER"], len(T.CAVE_WRITER_HEX) // 2, "阶段3 Fn层 WRITER cave（DD→CD）"),
        (CAVES["G24KEEP"], len(T.CAVE_G24KEEP_HEX) // 2, "阶段3 Fn层 G24KEEP cave（保留 A2–A6）"),
        (CAVES["MEDIA"], len(T.CAVE_MEDIA_HEX) // 2, "阶段3 第一层媒体直出 cave"),
        (T.MEDIA_TBL, len(T.MEDIA_USAGE_BYTES), "阶段3 第一层媒体 usage 表"),
        (FN_LAYER_BLOCK, BLOCK_LEN, "阶段3 Fn层 256B 块"),
        (FN_MODS_BY_KEY, 256, "阶段3 BLE mods 表（按键码索引 @0x4AD00）"),
    ]
    return tuple(out)


def original_site_bytes() -> Dict[int, bytes]:
    """二次 MOD 判据：阶段 3 的 9 个站点原厂字节。"""
    return {off: bytes.fromhex(h) for off, h in SITE_ORIG.items()}
