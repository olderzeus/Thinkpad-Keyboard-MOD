"""Fn 第二层热键（fn_hotkey）钩子 —— 按 Fn 状态切换键码表。

> **阶段 1/2（2026-11-14）**：生成流程已切到 `core/fwmod.py`，阶段 2 的
> 「Fn/LCtrl 位置 hook」在 `core/fwstage2.py`，**与本模块的 Fn 层 hook 无关**；
> 新生成流程不调用本模块。保留 M2 现状实现，待阶段 3 按 256 B Fn 层块
> + 双模式 mods 整体重写。
> 下面的描述代表 M2 遗留实现，不是当前生成流程的输出。

## 设计（纯数据 + 四处 4 字节跳转）

原厂固件在**两条独立扫描链**里，每扫到一个按键就从「键码表」取该键码：

- BLE 链（3 处，形态相同）::

      1E5FA: add.w r0, r7, r5, lsl #3   ; r0 = index = row*8 + col
      1E5FE: ldr   r1, [pc, #0x2a4]     ; r1 = 0x2CBF0（BLE 键码表）
      1E600: ldrb  r0, [r1, r0]         ; r0 = keycode
      1E602: ldr   r1, [pc, #0x2a4]     ; r1 = 目标变量地址
      1E604: strb  r0, [r1]

- 2.4G 链（1 处）::

      41276: ldr.w r8, [pc, #0x334]     ; r8 = 0x4A77A
      4127A: add.w ip, r2, r4, lsl #3   ; ip = index = row*8 + col
      4127E: sub.w r8, r8, #0x80        ; r8 = 0x4A6FA（2.4G 键码表）
      41282: ldrb.w sl, [r8, ip]

因此只要把「取表基址」那 4 个字节换成 `bl <cave>`，由 cave 按 Fn 状态
（读去抖后的 0x20001E0F（Fn 状态字节，1=按下））返回不同的表基址，就得到一整层
**第二张 128 字节键码表**，无需改动其他任何逻辑。

第二层表默认与第一层**逐字节相同**，仅对用户配置了 `fn_hotkey` 的键写入
目标键码 —— 这样未配置的键（尤其 F1–F12）保持原厂 Fn 媒体行为不变。

## 兼容边界

- 支持：目标为标准键盘页键码（`0x04–0xE7`，含 Fn/修饰键）。
- 支持：`mods` 组合键 —— **M2 现状仅 2.4G 链**。做法是在同一 cave 里按修饰位图把
  修饰键码（`0xE0+bit`）**追加进扫描数组**（`sp+0x10`，计数 `r5`）；固件本来
  就把数组里的 `0xE0–0xE7` 提取成报告 modifier 字节 `report[0]`，且数组
  每周期重建，所以按下/松开自动成对、不会latch。BT 链的注入**尚未实现**
  （该键在 BT 下仍输出目标键，只是丢掉修饰键），但并非原理限制：报告组装
  `0x23AC6–0x23AE4` 原生 OR 累加修饰位，新方案要求双模式生效（见
  `docs/FIRMWARE_MOD_FLOW.md` §6.4）。
- 不支持：Consumer/多媒体目标（如 `0x00E2` 静音）——需走另一条 Consumer
  分派链。这些条目会被明确报告为「未生效」。

## 安全性

- 前置检查：4 个站点字节必须与预期完全一致（已打过补丁的固件会被拒绝）；
  cave / 表区必须是 0xFF 空闲区。
- 后置检查：所有改动落在 [CAVE_BLE, FN_MODS_G24+128) 与 4 个站点内。

## Flash 布局（均在空闲区 0x4A9A4..0x76FFF 内）

| 地址 | 用途 | 长度 |
|---|---|---|
| `0x4AA00` | BLE cave（只选表） | 38 B |
| `0x4AA40` | 2.4G cave（选表 + 展开修饰键） | 88 B |
| `0x4AAA0` | BLE 第二层键码表 | 128 B |
| `0x4AB20` | 2.4G 第二层键码表 | 128 B |
| `0x4ABA0` | 2.4G 修饰位表 | 128 B |
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from core.fwmap import BLE_TABLE, G24_TABLE, COLS, ROWS, FwError

# ---------------------------------------------------------------------------
# 布局
# ---------------------------------------------------------------------------
CAVE_BLE = 0x4AA00
CAVE_G24 = 0x4AA40
FN_TABLE_BLE = 0x4AAA0
FN_TABLE_G24 = 0x4AB20
FN_MODS_G24 = 0x4ABA0
FN_TABLE_LEN = 128

FN_STATE = 0x20001E0F          # 0x20001E0F（Fn 状态字节，1=按下），P0.6 去抖机写入
REPORT_BASE = 0x2000158C       # HID 报告： [0]=modifier、[2..7]=键码、[0x14]=键数
KEY_ARRAY_OFF = 0x10           # 扫描函数内的键码数组（sp 相对）
KEY_ARRAY_CAP = 0x10

SITES_BLE = (0x1E5FE, 0x1E6FC, 0x1ED50)
SITE_G24 = 0x41276

# 修饰键名 → HID 修饰键码偏移（0xE0 + bit）。固件把扫描数组里的 0xE0–0xE7
# 提取成 report[0] 的对应位，因此「追加修饰键码条目」即等价于按下该修饰键。
MOD_BITS = {"Ctrl": 0x01, "Shift": 0x02, "Alt": 0x04, "Win": 0x08}

# 不可拥有第二层的源键（按「第一层有效值」判，与 core/layout.py 保持一致）
#   Fn：层键本身；修饰键：是「扩展修饰源」，定义第二层会与扩展语义冲突；
#   Esc/Del/F1–F12：其 Fn 语义被系统媒体层占用。
FORBIDDEN_SOURCES = (frozenset({0xAF, 0x29, 0x4C})
                     | frozenset(range(0xE0, 0xE8))
                     | frozenset(range(0x3A, 0x46)))

# 由 tools/build_cave.py 生成并经 capstone 反汇编核对
CAVE_BLE_HEX = ("88b441f60f63c2f200031b7823b14af6a021c0f2040103e0"
                "4cf6f031c0f20201085c88bc7047")
CAVE_G24_HEX = ("8bb441f60f63c2f200031b78ebb102ebc40c4af6a031c0f2040111f80c30"
                "7bb113f0010f08d005f10101102904d200f1e00104af795501350130"
                "5b080828efd34af6a037c0f2040703e04af27a77c0f20407b8468bbc7047")

# 站点原始字节（用于前置校验）
SITE_G24_ORIG = bytes.fromhex("dff83483")      # ldr.w r8,[pc,#0x334]
SITE_G24_NEXT = bytes.fromhex("a8f18008")      # sub.w r8,r8,#0x80（站点 +8）
SITE_BLE_TAIL = bytes.fromhex("085c")          # ldrb r0,[r1,r0]

# 允许写入的连续区间（后置校验用）
PATCH_REGION = (CAVE_BLE, FN_MODS_G24 + FN_TABLE_LEN)


@dataclass(frozen=True)
class HookChange:
    """一处要写入的字节段。"""

    offset: int
    old: bytes
    new: bytes
    label: str


@dataclass
class HookPlan:
    """fn_hotkey 钩子的完整计划。"""

    changes: List[HookChange]
    configured: List[Tuple[int, int]]   # [(key_id, new_code)] 已写入第二层的键
    skipped: List[str]                  # 未生效条目（附原因）
    combo_keys: List[int] = field(default_factory=list)  # 带修饰键的键

    @property
    def active(self) -> bool:
        return bool(self.changes)


# ---------------------------------------------------------------------------
# BL 编码（Thumb-2）
# ---------------------------------------------------------------------------
def encode_bl(frm: int, to: int) -> bytes:
    """编码 `bl` ：返回 4 字节（小端）。frm 为 bl 指令自身地址。"""
    off = to - (frm + 4)
    if not (-(1 << 24) <= off < (1 << 24)):
        raise FwError(f"bl 目标超出 ±16MB: 0x{frm:X} → 0x{to:X}")
    if off & 1:
        raise FwError("bl 目标必须 2 字节对齐")
    s = (off >> 24) & 1
    i1 = (off >> 23) & 1
    i2 = (off >> 22) & 1
    imm10 = (off >> 12) & 0x3FF
    imm11 = (off >> 1) & 0x7FF
    j1 = (1 - i1) ^ s
    j2 = (1 - i2) ^ s
    hw1 = 0xF000 | (s << 10) | imm10
    hw2 = 0xD000 | (j1 << 13) | (j2 << 11) | imm11
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


# ---------------------------------------------------------------------------
# 空闲区
# ---------------------------------------------------------------------------
def find_free_space(fw: bytes, need: int = 256,
                    start: int = 0) -> List[Tuple[int, int]]:
    """返回 >=need 字节的 0xFF 连续空闲区 [(offset, length)]（按地址升序）。"""
    out: List[Tuple[int, int]] = []
    n = len(fw)
    i = start
    while i < n:
        if fw[i] == 0xFF:
            j = i
            while j < n and fw[j] == 0xFF:
                j += 1
            if j - i >= need:
                out.append((i, j - i))
            i = j
        else:
            i += 1
    return out


def _ldr_t1_value(fw: bytes, addr: int) -> Optional[int]:
    """若 addr 处是 T1 `ldr Rt,[pc,#imm]`，返回它**加载的 32 位值**。

    注意返回值是字面量池里存的值（即指令执行后 Rt 的内容），不是池地址。
    """
    if addr + 2 > len(fw):
        return None
    hw = int.from_bytes(fw[addr:addr + 2], "little")
    if (hw & 0xF800) != 0x4800:
        return None
    imm = hw & 0xFF
    pool = ((addr + 4) & ~3) + imm * 4
    if pool + 4 > len(fw):
        return None
    return int.from_bytes(fw[pool:pool + 4], "little")


# ---------------------------------------------------------------------------
# 前置校验
# ---------------------------------------------------------------------------
def verify_sites(fw: bytes) -> List[str]:
    """校验 4 个注入站点与 cave/表区空闲状态。

    返回问题列表（空表示可打补丁）。对已打过补丁的固件会失败。
    """
    errs: List[str] = []

    # BLE 三站点：ldr 字面量必须指向 BLE 表，且紧跟 ldrb r0,[r1,r0]
    for site in SITES_BLE:
        val = _ldr_t1_value(fw, site)
        if val is None:
            errs.append(f"BLE 站点 0x{site:05X}：不是 ldr 字面量指令")
            continue
        if val != BLE_TABLE:
            errs.append(
                f"BLE 站点 0x{site:05X}：预期 ldr r1,=0x{BLE_TABLE:05X}，"
                f"实际 0x{val:05X}")
            continue
        if fw[site + 2:site + 4] != SITE_BLE_TAIL:
            errs.append(
                f"BLE 站点 0x{site:05X}：后续指令不是 ldrb r0,[r1,r0]")

    # 2.4G 站点
    if fw[SITE_G24:SITE_G24 + 4] != SITE_G24_ORIG:
        errs.append(f"2.4G 站点 0x{SITE_G24:05X}：字节不符（可能已打补丁）")
    else:
        hw = int.from_bytes(fw[SITE_G24:SITE_G24 + 2], "little")
        imm = int.from_bytes(fw[SITE_G24 + 2:SITE_G24 + 4], "little") & 0x0FFF
        lit = ((SITE_G24 + 4) & ~3) + imm
        val = int.from_bytes(fw[lit:lit + 4], "little")
        if val != G24_TABLE + 0x80:
            errs.append(
                f"2.4G 站点字面量 0x{val:05X} != 0x{G24_TABLE + 0x80:05X}")
        if fw[SITE_G24 + 8:SITE_G24 + 12] != SITE_G24_NEXT:
            errs.append(f"2.4G 站点 0x{SITE_G24 + 8:05X}：预期 sub.w r8,r8,#0x80")

    # cave / 表区必须空闲
    for name, addr, length in (
        ("BLE cave", CAVE_BLE, len(CAVE_BLE_HEX) // 2),
        ("2.4G cave", CAVE_G24, len(CAVE_G24_HEX) // 2),
        ("BLE 第二层表", FN_TABLE_BLE, FN_TABLE_LEN),
        ("2.4G 第二层表", FN_TABLE_G24, FN_TABLE_LEN),
        ("2.4G 修饰表", FN_MODS_G24, FN_TABLE_LEN),
    ):
        blk = fw[addr:addr + length]
        if len(blk) != length:
            errs.append(f"{name} @0x{addr:05X}：超出固件长度")
        elif blk != b"\xff" * length:
            errs.append(f"{name} @0x{addr:05X}：非空闲区（应为 0xFF）")
    return errs


# ---------------------------------------------------------------------------
# 第二层表
# ---------------------------------------------------------------------------
def _board_cells(board) -> dict:
    """key_id → KeyCell（同一 key_id 取第一个）。"""
    cells = {}
    for c in board.present_keys():
        if c.key_id is not None and c.key_id not in cells:
            cells[c.key_id] = c
    return cells


def _parse_hex(val: str) -> int:
    try:
        return int(val, 16)
    except (TypeError, ValueError):
        raise FwError(f"非法的十六进制键码：{val!r}")


def fn_table(fw: bytes, board, profile, base_table: int):
    """构造第二层键码表（128 B）与修饰位表（128 B）。

    以 `base_table` 处的表为底（Fn 下未配置的键行为不变），逐条写入
    `profile.remap.fn_hotkey` 的目标键码；修饰键单独累加成位图（每单元 1 字节，
    bit0=Ctrl、bit1=Shift、bit2=Alt、bit3=Win，对应修饰键码 0xE0+bit）。

    返回 (键码表, 修饰表, 已写入 [(key_id, target)], 带修饰键的 key_id, 跳过说明)。
    """
    base = bytes(fw[base_table:base_table + FN_TABLE_LEN])
    if len(base) != FN_TABLE_LEN:
        raise FwError("固件长度不足以读取键码表")
    tbl = bytearray(base)
    mods_tbl = bytearray(FN_TABLE_LEN)
    cells = _board_cells(board)
    written: List[Tuple[int, int]] = []
    combo_keys: List[int] = []
    skipped: List[str] = []

    for ref, hk in profile.remap.fn_hotkey.items():
        kid = _parse_hex(ref)
        cell = cells.get(kid)
        if cell is None:
            skipped.append(f"{ref}：盘体无此键")
            continue
        if cell.address is None or cell.address == 0xFF:
            skipped.append(f"{ref}：GPIO 键（address=0xFF），不经过矩阵，"
                           f"不可作第二层对象")
            continue
        # 源键禁止集：按「第一层有效值」判定（与 UI 的置灰口径一致）
        eff = profile.remap.layer0.get(ref)
        eff_code = _parse_hex(eff) if eff else kid
        if eff_code in FORBIDDEN_SOURCES:
            skipped.append(
                f"{ref}：第一层有效值为 0x{eff_code:02X}（Fn/修饰键/Esc/Del/F 键），"
                f"不允许拥有第二层定义")
            continue
        r, c = (cell.address >> 4) & 0x0F, cell.address & 0x0F
        if r >= ROWS or c >= COLS:
            skipped.append(f"{ref}：矩阵坐标越界 (r{r}c{c})")
            continue
        if not hk.target:
            skipped.append(f"{ref}：只有修饰键、没有目标键"
                           f"（固件每个物理键只产出一个键码）")
            continue
        raw = hk.target.strip()
        digits = raw[2:] if raw.lower().startswith("0x") else raw
        if len(digits) > 2:
            # 16 位写法（如 0x00E2 静音）走 Consumer 分派链，本钩子不覆盖
            skipped.append(
                f"{ref}：目标 {hk.target} 属 Consumer/多媒体（16 位），暂不支持")
            continue
        target = _parse_hex(raw)
        if target == 0xAF:
            skipped.append(f"{ref}：目标 0xAF 是 Fn（层键），不是可上报键码")
            continue
        if target > 0xE7:
            skipped.append(
                f"{ref}：目标 0x{target:02X} 超出标准键盘页上限 0xE7")
            continue
        idx = r * COLS + c
        tbl[idx] = target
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
        mods_tbl[idx] = bits
        if bits:
            combo_keys.append(kid)
        written.append((kid, target))
    return bytes(tbl), bytes(mods_tbl), written, combo_keys, skipped


def fn_mods_supported() -> str:
    """修饰键（mods）当前生效的传输模式说明。"""
    return "2.4G"


# ---------------------------------------------------------------------------
# 计划 / 应用
# ---------------------------------------------------------------------------
def plan_fn_hook(fw: bytes, board, profile) -> HookPlan:
    """计算 fn_hotkey 钩子的全部字节改动（不写入）。"""
    if not profile.remap.fn_hotkey:
        return HookPlan([], [], [])

    errs = verify_sites(fw)
    if errs:
        raise FwError("固件不满足 fn 钩子前置条件：\n  " + "\n  ".join(errs))

    # 先算两张第二层表：若没有任何键能生效，则整体放弃（不写无用 cave）
    tbl_ble, _mods_ble, written, _ck_ble, skipped = fn_table(
        fw, board, profile, BLE_TABLE)
    tbl_g24, mods_g24, written_g24, combo_keys, skipped_g24 = fn_table(
        fw, board, profile, G24_TABLE)
    if written != written_g24:
        raise FwError("BLE 与 2.4G 第二层表写入结果不一致")

    # 合并跳过说明（两表重复，去重保序）
    seen, merged = set(), []
    for s in skipped + skipped_g24:
        if s not in seen:
            seen.add(s)
            merged.append(s)

    if not written:
        return HookPlan([], [], merged)

    changes: List[HookChange] = []

    # 1) 两处 cave
    for addr, hexstr, name in ((CAVE_BLE, CAVE_BLE_HEX, "BLE cave"),
                               (CAVE_G24, CAVE_G24_HEX, "2.4G cave")):
        new = bytes.fromhex(hexstr)
        changes.append(HookChange(addr, fw[addr:addr + len(new)], new, name))

    # 2) 四个站点 → bl
    for site in SITES_BLE:
        new = encode_bl(site, CAVE_BLE)
        changes.append(HookChange(site, fw[site:site + 4], new,
                                  f"BLE 站点 0x{site:05X}"))
    new = encode_bl(SITE_G24, CAVE_G24)
    changes.append(HookChange(SITE_G24, fw[SITE_G24:SITE_G24 + 4], new,
                              f"2.4G 站点 0x{SITE_G24:05X}"))

    # 3) 两张第二层表
    changes.append(HookChange(FN_TABLE_BLE,
                              fw[FN_TABLE_BLE:FN_TABLE_BLE + FN_TABLE_LEN],
                              tbl_ble, "BLE 第二层表"))
    changes.append(HookChange(FN_TABLE_G24,
                              fw[FN_TABLE_G24:FN_TABLE_G24 + FN_TABLE_LEN],
                              tbl_g24, "2.4G 第二层表"))
    # 4) 修饰位表（仅 2.4G 钩子使用）
    changes.append(HookChange(FN_MODS_G24,
                              fw[FN_MODS_G24:FN_MODS_G24 + FN_TABLE_LEN],
                              mods_g24, "2.4G 修饰表"))
    return HookPlan(changes, written, merged, combo_keys)


def apply_fn_hook(fw: bytearray, board, profile) -> HookPlan:
    """把 fn_hotkey 钩子写入固件（原地），返回计划。"""
    plan = plan_fn_hook(fw, board, profile)
    for ch in plan.changes:
        fw[ch.offset:ch.offset + len(ch.new)] = ch.new
    return plan


def diff_report(orig: bytes, patched: bytes) -> List[Tuple[int, int]]:
    """把差异压缩为 [(start, end)] 区间（闭区间）。"""
    out: List[Tuple[int, int]] = []
    n = min(len(orig), len(patched))
    i = 0
    while i < n:
        if orig[i] != patched[i]:
            j = i
            while j + 1 < n and orig[j + 1] != patched[j + 1]:
                j += 1
            out.append((i, j))
            i = j + 1
        else:
            i += 1
    return out
