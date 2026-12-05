"""门 E 诊断洞例程：只记录、不改门控行为的运行时可观测性补丁。

目的：连续四轮盲改（洞区→前置分支→r2→r2修复）都被实机推翻后，用数据定位
"按住 Q 时 W 短按偶发漏门控"的根因。诊断洞在现版门控逻辑**完全不变**的基础上，
在返回前把关键状态写进 RAM 环形缓冲，刷机按键后用 J-Link 读回。

V4 记录格式（每条 8 字节，顺序写入）：
- [0] 当前键值 = `*0x200020F5`（`*DAT_0001eccc`，经媒体替换前的键码）
- [1] 组合态 r5（1=检测到任一 Fn 源按下，含 GPIO/矩阵 Q）
- [2] 门控返回 r2（1=写普通键，0=吞键/走特判）—— 与原厂 `cbnz r2` 一致
- [3] row0 位图低字节（`local_64[0]`，Q 地址 0x02 → bit2）
- [4] 进入洞时的行号（调用点 r5，`0x1ECA2` 行循环计数器，15→0）
- [5] 当前行位图低字节（`local_64[行号]`）
- [6] r11 低字节（原厂逐行 OR 累积位图，`0x1E418` 清零 / `0x1E6E0` 累积）
- [7] row1 位图低字节（`local_64[1]`，W 地址 0x12 → bit2）

V3（4 字节/槽、128 槽）读回已定位到「W 帧 row0 位图 bit2 消失」；V4 只扩记录字段，
门控逻辑、组合态写入、hook 与门 E V4 逐字节一致，仍不改行为。

站点：与 `gate_e_ble` 完全相同（洞 0x2E000、配置表 0x2E100、hook 0x1EB6C），
仅洞代码由 120 B 扩到 184 B（仍 < 0x100，不与配置表重叠）。
RAM 环形缓冲：0x20003940..0x20003D40（128×8 B），写索引 0x20003D40（1 B，
0..127 循环）。**选区经运行时全片扫描确认**（`tools/diag_ram_fine.py` →
`logs/gateE/RAM_FINE.txt`）：0x20003940..0x20003D80 是 1088 B 连续全零且
两次读回静止的最大块。此前的 0x20005400（蓝牙栈活跃缓冲）和 0x20000A20
（后段有固件固有数据）均已弃用。写索引读回后 `ands #0x7F` 强制回绕，
避免上电随机初值越界。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_e_ble

# ---- 站点常量（与 gate_e_ble 共用） ----
CAVE_BASE = gate_e_ble.CAVE_BASE
CFG_BASE = gate_e_ble.CFG_BASE
HOOK_ADDR = gate_e_ble.HOOK_ADDR
HOOK_SIZE = gate_e_ble.HOOK_SIZE
FN_STATE_RAM = gate_e_ble.FN_STATE_RAM
P0IN = gate_e_ble.P0IN
END_MARK = gate_e_ble.END_MARK
GPIO_MARK = gate_e_ble.GPIO_MARK
FRAME_DELTA = gate_e_ble.FRAME_DELTA
HOOK_EXPECT = gate_e_ble.HOOK_EXPECT
PROTECTED_START = gate_e_ble.PROTECTED_START

# ---- 诊断 RAM ----
CURKEY_RAM = 0x200020F5
RING_BASE = 0x20003940
RING_IDX = 0x20003D40
RING_SLOTS = 128
RECORD_SIZE = 8
RING_IDX_MASK = 0x7F
RING_SIZE = RING_SLOTS * RECORD_SIZE  # 1024 B


class GateDiagError(ValueError):
    """诊断补丁结构性错误。"""


@dataclass(frozen=True)
class DiagPlan:
    """诊断补丁计划。"""
    sources: Tuple[int, ...]
    code: bytes
    config: bytes
    hook: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "BLE 诊断洞例程"),
            (CFG_BASE, self.config, "BLE Fn 来源配置表"),
            (HOOK_ADDR, self.hook, "BLE 普通键门控 hook"),
        )


# 洞例程汇编：前段与 gate_e_ble._CAVE_ASM 逻辑完全等价，末尾追加记录段。
# 记录段只在门控 r2 计算完成后写 RAM，不改动 r2 / 组合态 / 返回路径。
_DIAG_ASM = f"""
push {{r0, r1, r3, r4, r5, r6, ip, lr}}
str r5, [sp]                     @ save incoming row index
mov ip, sp
add.w ip, ip, #{FRAME_DELTA}
movs r5, #0
movs r6, #0
movw r1, #{CFG_BASE & 0xffff}
movt r1, #{CFG_BASE >> 16}
diag_cfg_loop:
ldrb r0, [r1]
cmp r0, #0x{END_MARK:02x}
beq diag_map_done
cmp r0, #0x{GPIO_MARK:02x}
bne diag_map_key
movs r6, #1
b diag_cfg_next
diag_map_key:
mov r3, r0
lsrs r3, r3, #4
ands r0, r0, #0xf
ldr.w r4, [ip, r3, lsl #2]
movs r2, #1
lsls r2, r2, r0
ands r4, r4, r2
beq diag_cfg_next
movs r5, #1
b diag_map_done
diag_cfg_next:
adds r1, #1
b diag_cfg_loop
diag_map_done:
cmp r6, #0
beq diag_write_state
movw r0, #{P0IN & 0xffff}
movt r0, #{P0IN >> 16}
ldr r0, [r0]
lsrs r0, r0, #6
ands r0, r0, #1
cmp r0, #0
bne diag_write_state
movs r5, #1
diag_write_state:
movw r0, #{FN_STATE_RAM & 0xffff}
movt r0, #{FN_STATE_RAM >> 16}
strb r5, [r0]
movs r2, #0
ldrb r0, [r8]
cmp r0, #0x10
bge diag_return
cmp r5, #0
bne diag_return
movs r2, #1
diag_return:
movw r0, #{CURKEY_RAM & 0xffff}
movt r0, #{CURKEY_RAM >> 16}
ldrb r6, [r0]
ldr r4, [ip]                     @ row0 bitmap
ldr r3, [sp]                     @ incoming row index
movw r1, #{RING_IDX & 0xffff}
movt r1, #{RING_IDX >> 16}
ldrb r0, [r1]
ands r0, #0x7f
lsls r0, r0, #3
movw r1, #{RING_BASE & 0xffff}
movt r1, #{RING_BASE >> 16}
add r1, r0
strb r6, [r1]                    @ [0] curkey
strb r5, [r1, #1]                @ [1] combo state
strb r2, [r1, #2]                @ [2] gate return
strb r4, [r1, #3]                @ [3] row0 bitmap
strb r3, [r1, #4]                @ [4] row index
lsls r3, r3, #2
add r3, ip
ldr r3, [r3]
strb r3, [r1, #5]                @ [5] current-row bitmap
mov r3, r11
strb r3, [r1, #6]                @ [6] r11 low byte (row OR accumulator)
ldr r3, [ip, #4]
strb r3, [r1, #7]                @ [7] row1 bitmap
movw r1, #{RING_IDX & 0xffff}
movt r1, #{RING_IDX >> 16}
ldrb r0, [r1]
adds r0, #1
ands r0, #0x7f
strb r0, [r1]
pop {{r0, r1, r3, r4, r5, r6, ip, pc}}
"""


def _assemble() -> Tuple[bytes, bytes]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_DIAG_ASM, CAVE_BASE)
    except Exception as exc:
        raise GateDiagError(f"诊断洞例程汇编失败：{exc}") from exc
    code = bytes(enc)
    if CAVE_BASE + len(code) > CFG_BASE:
        raise GateDiagError(
            f"诊断洞例程 0x{CAVE_BASE+len(code):X} 与配置表 0x{CFG_BASE:X} 重叠")
    hook_bl, _ = ks.asm(f"bl 0x{CAVE_BASE:X}", HOOK_ADDR)
    nops, _ = ks.asm("nop; " * 13, HOOK_ADDR + 4)
    hook = bytes(hook_bl) + bytes(nops)
    if len(hook) != HOOK_SIZE:
        raise GateDiagError(f"hook 区长度异常：{len(hook)} ≠ {HOOK_SIZE}")
    return code, hook


def build(board, profile) -> Tuple[Optional[DiagPlan], List[str]]:
    """按 profile 生成诊断补丁；复用 gate_e_ble 的 sources 解析与校验口径。"""
    try:
        sources = gate_e_ble.parse_fn_sources(profile, board)
    except gate_e_ble.GateEError as exc:
        return None, [str(exc)]

    code, hook = _assemble()
    config = bytearray([END_MARK] * gate_e_ble.CFG_MAX)
    for i, item in enumerate(sources):
        config[i] = item
    return DiagPlan(sources, code, config, hook), []


def apply(orig: bytes, plan: DiagPlan) -> bytes:
    """把诊断补丁写入固件副本，返回新字节串；不修改入参。"""
    need = max(CFG_BASE + len(plan.config), CAVE_BASE + len(plan.code),
               HOOK_ADDR + len(plan.hook))
    if len(orig) < need:
        raise GateDiagError(f"固件过小（{len(orig)} B），无法覆盖 0x{need:X}")
    out = bytearray(orig)
    if bytes(out[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise GateDiagError(
            f"门控点 0x{HOOK_ADDR:X} 前置字节不匹配，拒绝改写")
    if any(b != 0xFF for b in out[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise GateDiagError(f"代码洞 0x{CAVE_BASE:X} 非全 FF，拒绝改写")
    if any(b != 0xFF for b in out[CFG_BASE:CFG_BASE + len(plan.config)]):
        raise GateDiagError(f"配置表区 0x{CFG_BASE:X} 非全 FF，拒绝改写")
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: DiagPlan,
           *, extra_allowed: Tuple[Tuple[int, int], ...] = ()) -> List[str]:
    """逐字节校验：三区一致、白名单外零改动、保护区零触碰。"""
    issues: List[str] = []
    if len(orig) != len(patched):
        return [f"长度变化 {len(orig)} → {len(patched)}"]
    allowed = [(off, off + len(data)) for off, data, _ in plan.regions()]
    allowed.extend((a, b) for a, b in extra_allowed)

    def is_allowed(pos: int) -> bool:
        return any(lo <= pos < hi for lo, hi in allowed)

    outside = [i for i, (a, b) in enumerate(zip(orig, patched))
               if a != b and not is_allowed(i)]
    if outside:
        sample = ", ".join(f"0x{i:X}" for i in outside[:8])
        issues.append(f"白名单外改动 {len(outside)} 处（如 {sample}）")
    for off, data, label in plan.regions():
        if bytes(patched[off:off + len(data)]) != data:
            issues.append(f"{label} @0x{off:X} 与生成值不一致")
    if len(patched) > PROTECTED_START and patched[PROTECTED_START:] != orig[PROTECTED_START:]:
        issues.append(f"保护区 0x{PROTECTED_START:X}..EOF 被改动")

    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    first = list(md.disasm(bytes(patched[HOOK_ADDR:HOOK_ADDR + 4]), HOOK_ADDR))
    got = first[0].op_str.lstrip("#").lower() if first else "（无指令）"
    if not first or first[0].mnemonic != "bl" or got != f"0x{CAVE_BASE:x}":
        issues.append(f"hook BL 回读异常（应 bl #{CAVE_BASE:X}，实际 {got}）")

    # 诊断洞不变式：push/pop 不含 r2（返回值不被恢复）
    ins = list(md.disasm(plan.code, CAVE_BASE))
    push = next((i for i in ins if i.mnemonic.startswith("push")), None)
    pop = next((i for i in ins if i.mnemonic.startswith("pop")), None)
    if push is None or "r2" in push.op_str:
        issues.append("诊断洞 push 含 r2 或缺失，返回值会被破坏")
    if pop is None or "r2" in pop.op_str:
        issues.append("诊断洞 pop 含 r2 或缺失，返回值会被破坏")
    return issues


def report_lines(plan: DiagPlan) -> List[str]:
    src = ", ".join("GPIO" if s == GPIO_MARK else f"0x{s:02X}" for s in plan.sources)
    return [
        f"诊断洞（只记录不改行为），Fn 来源 OR：{src or '（空）'}",
        f"洞例程 @0x{CAVE_BASE:X}..0x{CAVE_BASE+len(plan.code):X}（{len(plan.code)} B）",
        f"环形缓冲 @0x{RING_BASE:X}..0x{RING_BASE+RING_SIZE:X}（{RING_SLOTS}×8 B），"
        f"写索引 @0x{RING_IDX:X}（0..0x{RING_IDX_MASK:X} 回绕）",
        f"每条记录：[curkey(0x{CURKEY_RAM:X}), r5组合态, r2门控, row0位图, "
        "行号, 当前行位图, r11低字节, row1位图]",
        "门控逻辑/组合态写入/hook 与门 E V4 完全一致；仅末尾追加 RAM 写。",
        f"按键后须用 J-Link savebin 读回 0x{RING_BASE:X}..0x{RING_IDX+1:X} 并解析。",
    ]
