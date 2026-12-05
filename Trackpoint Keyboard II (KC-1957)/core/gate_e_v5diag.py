"""门 E V5 诊断洞：门控逻辑与 gate_e_ble V5 逐字节一致，只在返回前追加 RAM 记录。

用途：定位 V5 正式补丁"松开 Q 后按 T 仍被吞"与"读回 ROW_LATCH 全 0、FN_STATE=1"
的矛盾。必须让诊断洞读的是 V5 真正使用的 ROW_LATCH[row]，而不是 V4 诊断版的
local_64[row]——否则采集到的数据不反映 V5 行为。

洞内流程（与 gate_e_ble._CAVE_ASM V5 相同）：
1. 锁存 current-row：ROW_LATCH[r5_in] = local_64[r5_in]
2. Fn 源 OR 检测：矩阵源读 ROW_LATCH[row].bit[col]，GPIO 源读 P0.6
3. 组合态写 0x20002109，算 r2 门控返回
4. **追加**：把 curkey / r5 / r2 / ROW_LATCH[0] / 行号 / 当前行位图 / r11 / GPIO
   写进 RAM 环形缓冲（只写 RAM，不改任何门控状态或返回值）

记录格式（每条 8 B）：
- [0] curkey = *0x200020F5
- [1] r5 组合态（1=有 Fn 源）
- [2] r2 门控返回（1=写普通键，0=吞）
- [3] ROW_LATCH[0]（Q 所在 row0 的锁存位图，V5 真正读的值）
- [4] 进入行号（调用点 r5）
- [5] 当前行位图 local_64[行号]
- [6] r11 低字节
- [7] GPIO(P0.6) 采样值（0=按下）

站点与 gate_e_ble 共用；洞 0x2E000，配置表 0x2E100，hook 0x1EB6C。
RAM 环形缓冲 0x20003940..0x20003D40（128×8 B）+ 写索引 0x20003D40。
**纯静态模块**：不连 J-Link，不刷机。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_e_ble

CAVE_BASE = gate_e_ble.CAVE_BASE
CFG_BASE = gate_e_ble.CFG_BASE
HOOK_ADDR = gate_e_ble.HOOK_ADDR
HOOK_SIZE = gate_e_ble.HOOK_SIZE
FN_STATE_RAM = gate_e_ble.FN_STATE_RAM
P0IN = gate_e_ble.P0IN
ROW_LATCH_BASE = 0x20002B60  # V5 诊断专用硬编码；V7 正式补丁已删除该常量
END_MARK = gate_e_ble.END_MARK
GPIO_MARK = gate_e_ble.GPIO_MARK
FRAME_DELTA = gate_e_ble.FRAME_DELTA
HOOK_EXPECT = gate_e_ble.HOOK_EXPECT
PROTECTED_START = gate_e_ble.PROTECTED_START

CURKEY_RAM = 0x200020F5
RING_BASE = 0x20003940
RING_IDX = 0x20003D40
RING_SLOTS = 128
RECORD_SIZE = 8
RING_SIZE = RING_SLOTS * RECORD_SIZE


class V5DiagError(ValueError):
    pass


@dataclass(frozen=True)
class V5DiagPlan:
    sources: Tuple[int, ...]
    code: bytes
    config: bytes
    hook: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "BLE V5 诊断洞例程"),
            (CFG_BASE, self.config, "BLE Fn 来源配置表"),
            (HOOK_ADDR, self.hook, "BLE 普通键门控 hook"),
        )


# V5 门控逻辑 + 记录段。r6 在门控段用作 GPIO 标志，进入记录段后复用。
_V5DIAG_ASM = f"""
push {{r0, r1, r3, r4, r5, r6, ip, lr}}
str r5, [sp]                     @ save incoming row index
mov ip, sp
add.w ip, ip, #{FRAME_DELTA}
@ ---- latch current-row (V5) ----
lsls r4, r5, #2
ldr r0, [ip, r4]
movw r1, #{ROW_LATCH_BASE & 0xffff}
movt r1, #{ROW_LATCH_BASE >> 16}
strb r0, [r1, r5]
@ ---- Fn source OR (V5) ----
movs r5, #0
movs r6, #0
movw r1, #{CFG_BASE & 0xffff}
movt r1, #{CFG_BASE >> 16}
v5d_cfg_loop:
ldrb r0, [r1]
cmp r0, #0x{END_MARK:02x}
beq v5d_map_done
cmp r0, #0x{GPIO_MARK:02x}
bne v5d_map_key
movs r6, #1
b v5d_cfg_next
v5d_map_key:
mov r3, r0
lsrs r3, r3, #4
ands r0, r0, #0xf
movw r4, #{ROW_LATCH_BASE & 0xffff}
movt r4, #{ROW_LATCH_BASE >> 16}
ldrb r4, [r4, r3]
movs r2, #1
lsls r2, r2, r0
ands r4, r4, r2
beq v5d_cfg_next
movs r5, #1
b v5d_map_done
v5d_cfg_next:
adds r1, #1
b v5d_cfg_loop
v5d_map_done:
cmp r6, #0
beq v5d_write_state
movw r0, #{P0IN & 0xffff}
movt r0, #{P0IN >> 16}
ldr r0, [r0]
lsrs r0, r0, #6
ands r0, r0, #1
cmp r0, #0
bne v5d_write_state
movs r5, #1
v5d_write_state:
movw r0, #{FN_STATE_RAM & 0xffff}
movt r0, #{FN_STATE_RAM >> 16}
strb r5, [r0]
movs r2, #0
ldrb r0, [r8]
cmp r0, #0x10
bge v5d_return
cmp r5, #0
bne v5d_return
movs r2, #1
v5d_return:
@ ---- record (RAM only) ----
mov r6, r2                       @ save gate r2
movw r0, #{CURKEY_RAM & 0xffff}
movt r0, #{CURKEY_RAM >> 16}
ldrb r4, [r0]                    @ r4 = curkey
movw r1, #{ROW_LATCH_BASE & 0xffff}
movt r1, #{ROW_LATCH_BASE >> 16}
ldrb r3, [r1]                    @ r3 = ROW_LATCH[0]
movw r1, #{RING_IDX & 0xffff}
movt r1, #{RING_IDX >> 16}
ldrb r0, [r1]
ands r0, #0x7f
lsls r0, r0, #3
movw r1, #{RING_BASE & 0xffff}
movt r1, #{RING_BASE >> 16}
add r1, r0
strb r4, [r1]                    @ [0] curkey
strb r5, [r1, #1]                @ [1] combo state
strb r6, [r1, #2]                @ [2] gate r2
strb r3, [r1, #3]                @ [3] ROW_LATCH[0]
ldr r0, [sp]                     @ r0 = incoming row index
strb r0, [r1, #4]                @ [4] row index
lsls r0, r0, #2
add r0, ip
ldr r0, [r0]
strb r0, [r1, #5]                @ [5] current-row bitmap
mov r0, r11
strb r0, [r1, #6]                @ [6] r11 low byte
movw r0, #{P0IN & 0xffff}
movt r0, #{P0IN >> 16}
ldr r0, [r0]
lsrs r0, r0, #6
ands r0, r0, #1
strb r0, [r1, #7]                @ [7] GPIO sampled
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
        enc, _ = ks.asm(_V5DIAG_ASM, CAVE_BASE)
    except Exception as exc:
        raise V5DiagError(f"V5 诊断洞汇编失败：{exc}") from exc
    code = bytes(enc)
    if CAVE_BASE + len(code) > CFG_BASE:
        raise V5DiagError(
            f"V5 诊断洞 0x{CAVE_BASE+len(code):X} 与配置表 0x{CFG_BASE:X} 重叠")
    hook_bl, _ = ks.asm(f"bl 0x{CAVE_BASE:X}", HOOK_ADDR)
    nops, _ = ks.asm("nop; " * 13, HOOK_ADDR + 4)
    hook = bytes(hook_bl) + bytes(nops)
    if len(hook) != HOOK_SIZE:
        raise V5DiagError(f"hook 长度异常：{len(hook)} ≠ {HOOK_SIZE}")
    return code, hook


def build(board, profile) -> Tuple[Optional[V5DiagPlan], List[str]]:
    try:
        sources = gate_e_ble.parse_fn_sources(profile, board)
    except gate_e_ble.GateEError as exc:
        return None, [str(exc)]
    code, hook = _assemble()
    config = bytearray([END_MARK] * gate_e_ble.CFG_MAX)
    for i, item in enumerate(sources):
        config[i] = item
    return V5DiagPlan(sources, code, bytes(config), hook), []


def apply(orig: bytes, plan: V5DiagPlan) -> bytes:
    need = max(CFG_BASE + len(plan.config), CAVE_BASE + len(plan.code),
               HOOK_ADDR + len(plan.hook))
    if len(orig) < need:
        raise V5DiagError(f"固件过小（{len(orig)} B）")
    out = bytearray(orig)
    if bytes(out[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise V5DiagError(f"门控点 0x{HOOK_ADDR:X} 前置字节不匹配")
    if any(b != 0xFF for b in out[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise V5DiagError(f"代码洞 0x{CAVE_BASE:X} 非全 FF")
    if any(b != 0xFF for b in out[CFG_BASE:CFG_BASE + len(plan.config)]):
        raise V5DiagError(f"配置表区 0x{CFG_BASE:X} 非全 FF")
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: V5DiagPlan) -> List[str]:
    issues: List[str] = []
    if len(orig) != len(patched):
        return [f"长度变化 {len(orig)} → {len(patched)}"]
    allowed = [(off, off + len(data)) for off, data, _ in plan.regions()]

    def is_allowed(pos: int) -> bool:
        return any(lo <= pos < hi for lo, hi in allowed)

    outside = [i for i, (a, b) in enumerate(zip(orig, patched))
               if a != b and not is_allowed(i)]
    if outside:
        issues.append(f"白名单外改动 {len(outside)} 处")
    for off, data, label in plan.regions():
        if bytes(patched[off:off + len(data)]) != data:
            issues.append(f"{label} @0x{off:X} 不一致")
    if len(patched) > PROTECTED_START and patched[PROTECTED_START:] != orig[PROTECTED_START:]:
        issues.append("保护区被改动")
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    ins = list(md.disasm(plan.code, CAVE_BASE))
    push = next((i for i in ins if i.mnemonic.startswith("push")), None)
    pop = next((i for i in ins if i.mnemonic.startswith("pop")), None)
    if push is None or "r2" in push.op_str:
        issues.append("push 含 r2 或缺失")
    if pop is None or "r2" in pop.op_str:
        issues.append("pop 含 r2 或缺失")
    # 必须读 ROW_LATCH（V5 语义），不能退回 local_64[row] 直读
    if not any(i.mnemonic == "ldrb" and "[r4, r3]" in i.op_str for i in ins):
        issues.append("门控段未读 ROW_LATCH[row]（ldrb [r4,r3] 缺失）")
    return issues


def report_lines(plan: V5DiagPlan) -> List[str]:
    src = ", ".join("GPIO" if s == GPIO_MARK else f"0x{s:02X}" for s in plan.sources)
    return [
        f"V5 逻辑诊断洞（门控逐字节同 V5，只记录不改行为）：{src}",
        f"洞例程 @0x{CAVE_BASE:X}..0x{CAVE_BASE+len(plan.code):X}（{len(plan.code)} B）",
        f"环形缓冲 @0x{RING_BASE:X}（{RING_SLOTS}×8 B），写索引 @0x{RING_IDX:X}",
        "每条：[curkey, r5组合态, r2门控, ROW_LATCH[0], 行号, 当前行位图, r11, GPIO]",
        f"ROW_LATCH @0x{ROW_LATCH_BASE:X}（V5 真正读的矩阵 Fn 检测源）",
        "刷机后须清零 RAM 0x20003940..0x20003D41（诊断缓冲）与 "
        f"0x{ROW_LATCH_BASE:X}..0x{ROW_LATCH_BASE+16:X}（锁存）",
    ]
