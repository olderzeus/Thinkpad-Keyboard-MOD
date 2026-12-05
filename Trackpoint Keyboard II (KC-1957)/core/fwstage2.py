"""阶段 2：Fn / LCtrl 位置判定 hook（步骤 4/5）—— 纯 Python，零外部依赖。

⚠ **已废弃（2026-11-24）**：本文件及其下方全部判定树、地址、状态字节、
去抖机与报告链描述，均基于多轮真机验证不成立的旧前提，
**整体作废，仅作历史存档**。`fwmod.STAGE` 已改为 1，默认路径不再调用本模块。
重新分析时不要引用本文件的任何结论。

设计依据（历史，已作废）：`docs/FIRMWARE_MOD_FLOW.md` §4 / §5，
机器码模板来自 `core/fwstage2_templates.py`（构建期用 keystone 对 16×8
全组合编译 + capstone 反汇编核对，运行时按 cfg 的 row/col 回填立即数）。

## 判定树（按**生效定义**，即 cfg `key_id` 叠加 layer0）

硬件只有 1 路 GPIO(P0.6)，所以 GPIO 键生效语义只能是 Fn 或 LCtrl 之一：

| 情形 | Fn | GPIO 键 | 需要的 hook |
|---|---|---|---|
| A 原厂形态 | GPIO | Fn | **零 hook**（原厂 P0.6 → 0x20001E0F（Fn 状态字节，1=按下）路径直接可用） |
| B | 矩阵 | LCtrl | 换源 + A/B/C(Ctrl)/D/E 全部 |
| C | 矩阵 | 0 个 | 换源 + A/B/C(空)/D |
| D 无 Fn（确认后） | 无 | LCtrl | 换源 + C(Ctrl)/D/E |

三条可组合规则：

- `need_detach = not fn_in_gpio`：Fn 不在 GPIO ⇒ 必须断开
  「P0.6 → 0x20001E0F（Fn 状态字节，1=按下）」的写入
  （把去抖状态机池槽改指 `0x20004800`，仅为断开，不作状态源），
  并把 BT 内联 P0.IN 读（D）改读 E0F、把 2.4G 的 P0.6 伪 Fn 键（C）去掉。
- `need_scan = fn_in_matrix`：Fn 落在矩阵 ⇒ A/B 两个扫描 hook，
  按 cfg 的 `fn_row/fn_col` 判位后统一写回 E0F，并清掉该槽位图位。
- `need_ctrl = gpio_is_lctrl`：GPIO 生效为 LCtrl ⇒ C 注入伪键 `0xE0`、
  E 在 BT 报告里注入 modifier bit0。

**Fn 状态源唯一**：所有链只读 `0x20001E0F（Fn 状态字节，1=按下）`；
情形 A 由原厂去抖机写，其余情形由 A/B 写，二者互斥。

⚠ 2026-11-24 实机：v7/v8 把 C/E 改成读「去抖状态 0x20004800」，
该地址实测恒为指针 0x2002753A、从不写 1/0，导致 2.4G 与 BT 的 LCtrl
永不注入。现回退 v6 口径：C/E 直接读 P0.IN bit6；换源池槽仅用于断开
P0.6 → E0F 的写入。整套 Fn/LCtrl 互换仍待真机确认。
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from core import fwstage2_templates as T

FN_STATE = T.FN_STATE                 # 0x20001E0F（Fn 状态字节，1=按下）
DEBOUNCE_STATE = T.DEBOUNCE_STATE     # 0x20004800（P0.6 去抖状态字节，1=按下）

CAVES = T.CAVES
SITES = T.SITES
SITE_SIZE = T.SITE_SIZE
SITE_ORIG = T.SITE_ORIG
POOL_E0F_SLOT = T.POOL_E0F_SLOT

NOP = b"\x00\xbf"


# ---------------------------------------------------------------------------
# 判定结果（由 fwmod.classify_stage2() 构造；本模块不 import fwmod，避免循环）
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Decision:
    fn_in_gpio: bool
    fn_in_matrix: bool
    fn_row: int
    fn_col: int
    gpio_is_lctrl: bool
    gpio_count: int
    summary: Tuple[str, ...] = ()

    @property
    def need_detach(self) -> bool:
        return not self.fn_in_gpio

    @property
    def need_scan(self) -> bool:
        return self.fn_in_matrix

    @property
    def need_ctrl(self) -> bool:
        return self.gpio_is_lctrl

    @property
    def active(self) -> bool:
        return self.need_detach

    @property
    def hooks(self) -> Tuple[str, ...]:
        out: List[str] = []
        if self.need_scan:
            out += ["A", "B"]
        if self.need_detach:
            out += ["C", "D"]
        if self.need_ctrl:
            out += ["E"]
        return tuple(out)


@dataclass(frozen=True)
class Change:
    offset: int
    data: bytes
    label: str


@dataclass
class Stage2Plan:
    decision: Decision
    changes: List[Change] = field(default_factory=list)
    blobs: Dict[str, bytes] = field(default_factory=dict)
    notes: List[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.changes)


# ---------------------------------------------------------------------------
# 机器码组装（模板来自构建期 keystone 编译结果）
# ---------------------------------------------------------------------------
def _encode_bl(frm: int, to: int) -> bytes:
    """Thumb-2 `bl` 编码（与 core/fwhook.py 的 encode_bl 同算法）。"""
    off = to - (frm + 4)
    if not (-(1 << 24) <= off < (1 << 24)):
        raise ValueError(f"bl 目标超出 ±16MB: 0x{frm:X} → 0x{to:X}")
    if off & 1:
        raise ValueError("bl 目标必须 2 字节对齐")
    s = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    hw1 = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    hw2 = 0xD000 | (((1 - i1) ^ s) << 13) | (((1 - i2) ^ s) << 11) | ((off >> 1) & 0x7FF)
    return hw1.to_bytes(2, "little") + hw2.to_bytes(2, "little")


def _apply_patch(base_hex: str, patch: Sequence[Tuple[int, int]],
                 row: int, col: int) -> bytes:
    """按 (row,col) 回填立即数字节 ⇒ 与该 cfg 现场编译逐字节相同。"""
    if not (0 <= row < 16 and 0 <= col < 8):
        raise ValueError(f"矩阵坐标越界: r{row}c{col}")
    b = bytearray(bytes.fromhex(base_hex))
    for off, val in patch[row * 8 + col]:
        b[off] = val
    return bytes(b)


def cave_a(row: int, col: int) -> bytes:
    return _apply_patch(T.BLOB_A_BASE, T.PATCH_A, row, col)


def cave_b(row: int, col: int) -> bytes:
    return _apply_patch(T.BLOB_B_BASE, T.PATCH_B, row, col)


def expected_blobs(decision: Decision) -> Dict[str, bytes]:
    """本次需要的 trampoline 字节（供写入与后置校验共用）。"""
    out: Dict[str, bytes] = {}
    if decision.need_scan:
        out["A"] = cave_a(decision.fn_row, decision.fn_col)
        out["B"] = cave_b(decision.fn_row, decision.fn_col)
    if decision.need_detach:
        out["C"] = bytes.fromhex(T.BLOB_C_CTRL if decision.need_ctrl
                                 else T.BLOB_C_NONE)
        out["D"] = bytes.fromhex(T.BLOB_D)
    if decision.need_ctrl:
        out["E"] = bytes.fromhex(T.BLOB_E)
    return out


# ---------------------------------------------------------------------------
# 前置检查
# ---------------------------------------------------------------------------
def _ldr_t1_value(fw: bytes, addr: int) -> Optional[int]:
    if addr + 2 > len(fw):
        return None
    hw = int.from_bytes(fw[addr:addr + 2], "little")
    if (hw & 0xF800) != 0x4800:
        return None
    pool = ((addr + 4) & ~3) + (hw & 0xFF) * 4
    if pool + 4 > len(fw):
        return None
    return int.from_bytes(fw[pool:pool + 4], "little")


def precheck(fw: bytes, decision: Decision, matrix_plan=None) -> List[str]:
    """写入前的结构/语义检查，返回问题描述列表（空 = 可打补丁）。"""
    errs: List[str] = []
    if not decision.active:
        return errs

    if decision.need_scan and not (0 <= decision.fn_row < 16
                                  and 0 <= decision.fn_col < 8):
        errs.append(f"Fn 槽 r{decision.fn_row}c{decision.fn_col} 越界")
        return errs

    # 站点原厂字节（跨设备实测：KC1957_88 / KC410K_88 / WK8855_88 完全一致）
    for key in decision.hooks:
        site = SITES[key]
        want = bytes.fromhex(SITE_ORIG[site])
        got = bytes(fw[site:site + len(want)])
        if got != want:
            errs.append(
                f"hook {key} @0x{site:X} 已不是原厂字节"
                f"（{got.hex(' ')} ≠ {want.hex(' ')}）：拒绝在该固件上打 hook")

    # 去抖状态机字面量池槽
    want_pool = bytes.fromhex(SITE_ORIG[POOL_E0F_SLOT])
    got_pool = bytes(fw[POOL_E0F_SLOT:POOL_E0F_SLOT + 4])
    if got_pool != want_pool:
        errs.append(
            f"池槽 0x{POOL_E0F_SLOT:X} 不是 0x20001E0F"
            f"（Fn 状态字节变量的 RAM 地址）：{got_pool.hex(' ')}，"
            f"去抖换源前提不成立")

    # trampoline A 硬编码了 ROWPIN，必须与原指令加载的值一致
    if decision.need_scan:
        val = _ldr_t1_value(fw, SITES["A"] + 2)
        if val != T.ROW_PIN_TABLE:
            errs.append(
                f"HOOK_A+2 的字面量池值 = {val and hex(val)}，"
                f"与硬编码 ROWPIN 0x{T.ROW_PIN_TABLE:X} 不符")

    # 洞穴空闲（每个 cave 独立 0x100 段）
    for key, blob in expected_blobs(decision).items():
        base = CAVES[key]
        seg = bytes(fw[base:base + len(blob)])
        if seg != b"\xff" * len(blob):
            errs.append(f"trampoline {key} @0x{base:X} 不是空闲 0xFF 区")
        if len(blob) > 0x100:
            errs.append(f"trampoline {key} 长度 {len(blob)} > 0x100，会与相邻 cave 重叠")

    # Fn 槽掩码必须已由阶段 1 全量打开（BLE 1=有效 / 2.4G 0=有效）
    if decision.need_scan and matrix_plan is not None:
        bit = 1 << decision.fn_col
        r = decision.fn_row
        if not (matrix_plan.ble_mask[r] & bit):
            errs.append(f"BLE 掩码 r{r} 未打开 c{decision.fn_col}，Fn 槽不参与扫描")
        if matrix_plan.g24_mask[r] & bit:
            errs.append(f"2.4G 掩码 r{r} 未打开 c{decision.fn_col}，Fn 槽不参与扫描")
    return errs


# ---------------------------------------------------------------------------
# 计划 / 写入 / 后置校验
# ---------------------------------------------------------------------------
def plan(fw: bytes, decision: Decision, matrix_plan=None) -> Tuple[Stage2Plan, List[str]]:
    """生成阶段 2 的全部字节改动；不写入。"""
    errs = precheck(fw, decision, matrix_plan)
    if errs:
        return Stage2Plan(decision), errs

    p = Stage2Plan(decision)
    blobs = expected_blobs(decision)
    p.blobs = blobs
    for key, blob in blobs.items():
        p.changes.append(Change(CAVES[key], blob, f"trampoline {key}"))

    for key in decision.hooks:
        site, size = SITES[key], SITE_SIZE[key]
        payload = _encode_bl(site, CAVES[key]) + NOP * ((size - 4) // 2)
        assert len(payload) == size
        p.changes.append(Change(site, payload, f"hook {key} → bl 0x{CAVES[key]:X}"))

    if decision.need_detach:
        p.changes.append(Change(
            POOL_E0F_SLOT, struct.pack("<I", DEBOUNCE_STATE),
            "去抖状态机池槽换源 → 0x20004800（P0.6 去抖状态字节，1=按下）"))

    d = decision
    p.notes.append(
        "位置判定：" + "、".join(d.summary) if d.summary else
        "位置判定：Fn 不在 GPIO")
    if not d.active:
        p.notes.append("情形 A（Fn 在 GPIO）：原厂 P0.6 → 0x20001E0F"
                       "（Fn 状态字节，1=按下）路径直接可用，零 hook")
        return p, []

    if d.need_scan:
        p.notes.append(
            f"矩阵 Fn 槽 r{d.fn_row}c{d.fn_col}（idx={d.fn_row * 8 + d.fn_col}）："
            f"row/col 已编进 A/B 的机器码；命中时写 1、未命中写 0 到 "
            f"0x20001E0F（Fn 状态字节，1=按下）")
    if d.need_detach:
        p.notes.append(
            "断开 P0.6 → 0x20001E0F（Fn 状态字节，1=按下）：池槽 "
            f"0x{POOL_E0F_SLOT:X} 改指 0x20004800（仅断开，不作状态源），"
            "C/E 直读 P0.IN bit6，BT 内联 P0.IN 读（D）改读 E0F")
    if d.need_ctrl:
        p.notes.append("GPIO 生效为 LCtrl：2.4G 注入伪键 0xE0（C）、"
                       "BT 报告注入 modifier bit0（E）")
    elif d.need_detach:
        p.notes.append("盘体无 GPIO 键：C 改为空注入（不产生原厂伪 Fn 键 0xDF）")
    p.notes.append("⚠ 阶段 2 的 C/E 已回退 v6 口径直读 P0.IN bit6"
                   "（v7/v8 的去抖状态方案实机证伪）；Fn/LCtrl 互换仍需真机确认")
    return p, []


def apply(patched: bytearray, stage2: Stage2Plan) -> None:
    for ch in stage2.changes:
        patched[ch.offset:ch.offset + len(ch.data)] = ch.data


def verify(patched: bytes, stage2: Stage2Plan) -> List[str]:
    """后置语义复核：站点 bl 目标、cave 字节、字面量池、换源值。"""
    errs: List[str] = []
    d = stage2.decision
    for ch in stage2.changes:
        got = bytes(patched[ch.offset:ch.offset + len(ch.data)])
        if got != ch.data:
            errs.append(f"{ch.label} @0x{ch.offset:X} 写入后字节不符")

    for key in d.hooks:
        site = SITES[key]
        want = _encode_bl(site, CAVES[key])
        if bytes(patched[site:site + 4]) != want:
            errs.append(f"hook {key} @0x{site:X} 的 bl 目标不是 0x{CAVES[key]:X}")
        tail = bytes(patched[site + 4:site + SITE_SIZE[key]])
        if tail != NOP * ((SITE_SIZE[key] - 4) // 2):
            errs.append(f"hook {key} @0x{site:X} 的 nop 填充不完整")

    pools = {
        "A": T.POOL_A, "B": T.POOL_B,
        "C": T.POOL_C_CTRL if d.need_ctrl else T.POOL_C_NONE,
        "D": T.POOL_D, "E": T.POOL_E,
    }
    for key, blob in stage2.blobs.items():
        base = CAVES[key]
        if bytes(patched[base:base + len(blob)]) != blob:
            errs.append(f"trampoline {key} 字节与按 cfg 生成的模板不一致"
                        "（row/col 立即数可能被破坏）")
        pool_off, want_vals = pools[key]
        for i, val in enumerate(want_vals):
            off = base + pool_off + i * 4
            got = struct.unpack("<I", bytes(patched[off:off + 4]))[0]
            if got != val:
                errs.append(f"trampoline {key} 字面量池[{i}] = 0x{got:08X}，"
                            f"期望 0x{val:08X}")

    if d.need_detach:
        got = struct.unpack("<I", bytes(patched[POOL_E0F_SLOT:POOL_E0F_SLOT + 4]))[0]
        if got != DEBOUNCE_STATE:
            errs.append(f"池槽 0x{POOL_E0F_SLOT:X} = 0x{got:08X}，"
                        f"期望 0x{DEBOUNCE_STATE:08X}")
        # 唯一的 Fn 状态写入源：A/B 的池里必须都是 0x20001E0F
        for key in ("A", "B"):
            if key in stage2.blobs:
                pool_off, vals = T.POOL_A if key == "A" else T.POOL_B
                if not vals or any(v != FN_STATE for v in vals
                                   if v != T.ROW_PIN_TABLE):
                    errs.append(f"trampoline {key} 未统一写回 "
                                f"0x20001E0F（Fn 状态字节，1=按下）")
    return errs


# ---------------------------------------------------------------------------
# 差异白名单（供 fwmod.verify_stage1 使用）
# ---------------------------------------------------------------------------
def writable_regions() -> Tuple[Tuple[int, int, str], ...]:
    out = [(SITES[k], SITE_SIZE[k], f"阶段 2 hook {k}") for k in "ABCDE"]
    out.append((POOL_E0F_SLOT, 4, "去抖状态机池槽换源"))
    out.append((0x50000, 0x500, "阶段 2 trampoline 区"))
    return tuple(out)


def original_site_bytes() -> Dict[int, bytes]:
    """二次 MOD 判据：阶段 2 的 5 个 hook 站点 + 池槽原厂字节。"""
    return {off: bytes.fromhex(h) for off, h in SITE_ORIG.items()}
