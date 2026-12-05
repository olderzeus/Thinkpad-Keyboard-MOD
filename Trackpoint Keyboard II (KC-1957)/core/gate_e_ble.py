"""门 E 切片 A（蓝牙侧）—— Fn 来源集合 OR 的帧末采集 + 门控洞（V7）。

**纯静态模块**：只生成字节与做静态校验，不连接 J-Link、不刷机。

证据：
- `logs/gateA/GATE_A_REPORT.md` §4 + `logs/gateE/ASM_EXPORT.txt`（Ghidra 带地址汇编）
- `logs/gateE/decomp_key.txt`（FUN_0001e40c 两遍循环反编译）
- `logs/gateE/PROBE_FRAMEHOOK.txt`（帧末边界 0x1ECC4 字节 / 引用核验）

== V5/V6 失败复盘 → V7 结构（2026-11-30）==

V5 ROW_LATCH 只在门控点（键事件驱动、非每帧）锁存，Fn 释放后到下一个同 row
按键之间没有刷新 → 残留误吞。V6 用帧计数 TTL 老化掩盖，但键盘空闲进深度睡眠、
帧计数冻结，实测 TTL=8≈10 s / TTL=2≈5 s / TTL=1 漏吞 T —— 老化窗口两头不讨好。

根因：**状态采集点选错层级**。门控点 0x1EB6C 是事件驱动，不能当每帧采集点。
== 2026-12-04 11:44：Fn+Esc 回滚到 09:30 版（Android 强制清零）==
用户实机反馈：Android 下 Fn+Esc 仍在切 FnLock（虽然该开关在 Android 无效）。
11:20 曾把门 E 洞的"Android 强制清零 0x20002109"撤销、改为直接写真实 Fn
态（镜像 96F905），实机未达预期。按用户要求回滚到 09:30 版逻辑：
flag==0(Android) 时 `movs r1,#0` 强制清零 0x20002109，让 Fn+Esc 不触发
FnLock 切换；flag!=0(Win) 写真实 Fn 态 r6。用 r1 当值寄存器（此处空闲），
r6 保持真实态，吞键判定 `cmp r6,#0 / bne gate_return` 不受影响 ——
Fn+Esc 仍吞 Esc，不漏键。门 F 洞的 l2_undef_check 撤销保持不动。

注：0x20002109 同时是 Fn+F1..F5 媒体门控，Android 清零会压掉那几组原厂
媒体；这是 09:30 版的既定取舍，本轮按用户回滚要求恢复。

`FUN_0001e40c` 真实结构是"扫描 → 存矩阵 → 再处理"两遍循环：
- 第一遍 0x1E48E..0x1ECA8：逐行扫，写 local_64[r5]（sp+0x1C 起 16 个 word），
  并在同一迭代做键码/媒体/门控/报告；
- 第二遍 0x1ED20..0x1EDB6：入口 0x1ECC4，此时 local_64[0..15] 已是本帧完整矩阵。

V7 方案：
- **帧末洞 @0x1ECC4**（每帧 1 次，无条件执行）：在完整 local_64[0..15] 上遍历
  配置表判位，写 `MATRIX_FN_RAM`（1 B）。因为每帧都刷新，按住 Q 时每帧都采到，
  松开 Q 后下一帧即清 —— 不需要 TTL、帧计数、第二个 hook。
- **门控洞 @0x1EB6C**：读 `MATRIX_FN_RAM`（上一帧末态）**OR 当前行位图
  `local_64[r5]`**（消除 Q 首帧漏出）+ GPIO P0.6 **实时直读**（保持原厂零延迟），
  写组合态 `0x20002109`；复现 `*param_2 < 0x10` 前置分支；r2 返回值语义不变。
- **删除**：ROW_LATCH / ROW_STAMP / FRAME_TICK / AGE_TTL / TICK hook / 33 B RAM 清零。

时序（r5 = 进入门控点时的当前行号，V6 实测准确）：
- 按住 Q 首帧：帧末态仍为 0，但当前行 r5=0、local_64[0] 含 Q 位 → OR 命中 → 吞 Q；
- 按住 Q 期间 T(row3)：上一帧末态=1 → 吞 T；
- 松开 Q 后首帧：当前行位图与帧末态均不含 Q → 放行；下一帧帧末态=0 → 稳定放行。

站点与约束（全部从镜像实测）：
- 门控点 0x1EB6C..0x1EB8A（30 B），`HOOK_EXPECT` 前置校验，保留 0x1EB8A 的 cbnz。
- 帧末点 0x1ECC4（4 B `00 20 05 90`），`FRAME_HOOK_EXPECT` 前置校验，
  洞内补执行 `movs r0,#0; str r0,[sp,#0x14]` 后返回 0x1ECC8。
- 代码洞 0x2E000（门控）/ 0x2E300（帧末），配置表 0x2E100，均在用户指定安全范围
  0x2E000..0x3DFFF，四镜像一致、零 literal / BL 引用；不再用 0x77020。
- **r2 不进 push/pop**：门控洞用 r2 当返回值，恢复会盖掉判断（hid_codes00.csv 实证）。
  push 8 regs = 0x20 B，FRAME_DELTA = 0x1C + 0x20 = 0x3C。

限制与风险（如实说明）：
1. 媒体替换 `FUN_00020a0c` 在 0x1EA28 调用，早于门控点 0x1EB6C；组合态写入后
   下一帧才被媒体门控读到 —— 首帧媒体可能延迟一帧。
2. `0x20002109` 原厂另有多处写入点（0x20C1C/0x20C52/0x242CC/0x2438C/0x26F6A/
   0x26FA2），本模块不改它们；状态切换时可能短暂覆盖组合态。
3. 静态通过 ≠ 实机生效，必须刷机抓包实测。
4. 只做切片 A 普通键门控 + 媒体状态；GPIO→LCtrl（切片 B）与门 F 不在范围。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

# ---------------------------------------------------------------------------
# 站点常量
# ---------------------------------------------------------------------------
CAVE_BASE = 0x2E000             # 门控洞
CFG_BASE = 0x2E100              # 配置表
FRAME_CAVE_BASE = 0x2E300       # 帧末采集洞
CFG_MAX = 32                    # 配置表最多 32 项（含结束符）
HOOK_ADDR = 0x1EB6C
HOOK_SIZE = 30                  # 被替换字节数（BL 4 + NOP 26）
FRAME_HOOK_ADDR = 0x1ECC4
FRAME_HOOK_SIZE = 4
FN_STATE_RAM = 0x20002109       # 组合态（媒体替换门控 + FnLock XOR 共用）
OS_FLAG_RAM = 0x20001D7B        # 0=Android, !=0=Win（仅取证保留；洞已撤销 Android 清零，不再引用）
MATRIX_FN_RAM = 0x20002B60      # 帧末采集的矩阵 Fn 态（1 B，选 896 B 静止块内）
P0IN = 0x50000510

END_MARK = 0xFE
GPIO_MARK = 0xFF
PUSH_DELTA = 0x20               # push 8 regs
BITMAP_DELTA = 0x1C             # local_64 相对原 sp 的偏移
FRAME_DELTA = PUSH_DELTA + BITMAP_DELTA   # 0x3C：洞内 sp → &local_64[0]

PROTECTED_START = 0x78000

# 前置字节校验（不匹配则拒绝改写）
HOOK_EXPECT = bytes.fromhex(
    "98 f8 00 00 10 28 0b da "
    "06 20 00 bf 4f f0 a0 42 11 46 00 bf "
    "d1 f8 10 25 c2 40 02 f0 01 02")
FRAME_HOOK_EXPECT = bytes.fromhex("00 20 05 90")

# 用户指定 cave 安全范围
CAVE_RANGE_FIRST = (0x2E000, 0x3E000)
CAVE_RANGE_SECOND = (0x4B000, 0x6B000)


class GateEError(ValueError):
    """门 E 补丁结构性错误。"""


@dataclass(frozen=True)
class BleFnSourcePlan:
    """生成的补丁计划（V7：门控洞 + 帧末洞，五区）。"""
    sources: Tuple[int, ...]        # 配置表项（不含结束符）
    code: bytes                     # 门控洞机器码
    config: bytes                   # 配置表（含结束符 + 补 FF）
    hook: bytes                     # 门控 hook 区替换字节
    frame_code: bytes               # 帧末采集洞机器码
    frame_hook: bytes               # 帧末 hook 区替换字节
    fn_state: int = FN_STATE_RAM

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "BLE Fn 门控洞"),
            (CFG_BASE, self.config, "BLE Fn 来源配置表"),
            (HOOK_ADDR, self.hook, "BLE 普通键门控 hook"),
            (FRAME_CAVE_BASE, self.frame_code, "BLE 帧末矩阵采集洞"),
            (FRAME_HOOK_ADDR, self.frame_hook, "BLE 帧末采集 hook"),
        )


# ---------------------------------------------------------------------------
# 洞例程汇编源
# ---------------------------------------------------------------------------
# 门控洞：帧末态 OR 当前行位图 OR GPIO 实时 → 写组合态 → 复现前置 → r2 返回值。
# r2 不进 push/pop（返回值）。进入时 r5 = 当前行号，先存到 r3。
_CAVE_ASM = f"""
push {{r0, r1, r3, r4, r5, r6, ip, lr}}
mov ip, sp
add.w ip, ip, #{FRAME_DELTA}
mov r3, r5                          @ r3 = entry row index
@ 1) frame-end sampled matrix fn state (previous frame end)
movw r6, #{MATRIX_FN_RAM & 0xffff}
movt r6, #{MATRIX_FN_RAM >> 16}
ldrb r6, [r6]                       @ r6 = matrix fn (0/1), combo accumulator
@ 2) OR current-row bitmap local_64[r3] (fix Q first-frame leak)
movw r5, #{CFG_BASE & 0xffff}
movt r5, #{CFG_BASE >> 16}
gate_loop:
ldrb r0, [r5]
cmp r0, #0x{END_MARK:02x}
beq gate_matrix_done
cmp r0, #0x{GPIO_MARK:02x}
beq gate_next                       @ GPIO handled below in realtime
mov r4, r0
lsrs r4, r4, #4                     @ r4 = cfg row
cmp r4, r3
bne gate_next                       @ only current row matters
ands r0, r0, #0xf                   @ r0 = col
movs r1, #1
lsls r1, r1, r0                     @ r1 = 1<<col
lsls r4, r3, #2                     @ r4 = row*4
ldr r4, [ip, r4]                    @ local_64[current row]
ands r4, r4, r1
beq gate_next
movs r6, #1                         @ fn source key down on current row
b gate_matrix_done
gate_next:
adds r5, #1
b gate_loop
gate_matrix_done:
@ 3) GPIO P0.6 realtime read (OR, preserve original zero-delay)
cmp r6, #0
bne gate_store_state                @ matrix hit, short circuit
movw r0, #{P0IN & 0xffff}
movt r0, #{P0IN >> 16}
ldr r0, [r0]
lsrs r0, r0, #6
ands r0, r0, #1
cmp r0, #0
bne gate_store_state
movs r6, #1                         @ P0.6 low = GPIO Fn down
gate_store_state:
@ 2026-12-04 11:44 restore byte-for-byte the 09:30 logic for Fn+Esc:
@ r1 starts as the real Fn state (mov r1,r6); if flag==0(Android) r1 is
@ force-cleared so Fn+Esc cannot toggle FnLock; Win keeps the real state.
@ r1 is free here; r6 stays intact for the swallow test below
@ (cmp r6,#0 / bne gate_return) -> no Esc leak. This exact instruction
@ sequence matches the 09:30 image (092B582B) bytes at 0x2E064..0x2E07F.
mov r1, r6                          @ r1 = real Fn state (Win default)
movw r0, #{OS_FLAG_RAM & 0xffff}
movt r0, #{OS_FLAG_RAM >> 16}
ldrb r0, [r0]
cmp r0, #0
bne gate_store_write                @ Win: keep real Fn state in r1
movs r1, #0                         @ Android: clear combo state, no FnLock
gate_store_write:
movw r0, #{FN_STATE_RAM & 0xffff}
movt r0, #{FN_STATE_RAM >> 16}
strb r1, [r0]                       @ write 0x20002109
@ 4) reproduce *param_2 < 0x10 precheck, set gate return in r2
movs r2, #0                         @ r2=0 -> 0x1EB8C Fn path (swallow)
ldrb r0, [r8]
cmp r0, #0x10
bge gate_return
cmp r6, #0
bne gate_return                     @ Fn down -> swallow
movs r2, #1                         @ no Fn and <0x10 -> write normal key
gate_return:
pop {{r0, r1, r3, r4, r5, r6, ip, pc}}
"""

# 帧末洞 @0x1ECC4：每帧 1 次，在完整 local_64[0..15] 上遍历配置表，写 MATRIX_FN_RAM。
# push 8 regs = 0x20；ip 先还原原 sp 补执行 str，再指向 &local_64[0]。
_FRAME_ASM = f"""
push {{r0, r1, r3, r4, r5, r6, ip, lr}}
mov ip, sp
add.w ip, ip, #{PUSH_DELTA}         @ ip = entry sp
movs r0, #0
str r0, [ip, #0x14]                 @ replay movs r0,#0; str r0,[sp,#0x14]
add.w ip, ip, #{BITMAP_DELTA}       @ ip = &local_64[0]
movs r5, #0                         @ r5 = matrix fn flag (0/1)
movw r1, #{CFG_BASE & 0xffff}
movt r1, #{CFG_BASE >> 16}
frame_loop:
ldrb r0, [r1]
cmp r0, #0x{END_MARK:02x}
beq frame_done
cmp r0, #0x{GPIO_MARK:02x}
beq frame_next                      @ GPIO not sampled here, read realtime in gate
mov r4, r0
lsrs r4, r4, #4                     @ row
ands r0, r0, #0xf                   @ col
lsls r4, r4, #2                     @ row*4
ldr r4, [ip, r4]                    @ local_64[row]
movs r3, #1
lsls r3, r3, r0                     @ 1<<col
ands r4, r4, r3
beq frame_next
movs r5, #1
b frame_done
frame_next:
adds r1, #1
b frame_loop
frame_done:
movw r0, #{MATRIX_FN_RAM & 0xffff}
movt r0, #{MATRIX_FN_RAM >> 16}
strb r5, [r0]
pop {{r0, r1, r3, r4, r5, r6, ip, pc}}
"""


def _assemble() -> Tuple[bytes, bytes, bytes, bytes]:
    """返回 (门控洞代码, 门控 hook, 帧末洞代码, 帧末 hook)。"""
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_CAVE_ASM, CAVE_BASE)
        fenc, _ = ks.asm(_FRAME_ASM, FRAME_CAVE_BASE)
    except Exception as exc:
        raise GateEError(f"洞例程汇编失败：{exc}") from exc
    code = bytes(enc)
    frame_code = bytes(fenc)

    hook_bl, _ = ks.asm(f"bl 0x{CAVE_BASE:X}", HOOK_ADDR)
    nops, _ = ks.asm("nop; " * 13, HOOK_ADDR + 4)
    hook = bytes(hook_bl) + bytes(nops)
    if len(hook) != HOOK_SIZE:
        raise GateEError(f"门控 hook 区长度异常：{len(hook)} ≠ {HOOK_SIZE}")

    frame_hook, _ = ks.asm(f"bl 0x{FRAME_CAVE_BASE:X}", FRAME_HOOK_ADDR)
    if len(bytes(frame_hook)) != FRAME_HOOK_SIZE:
        raise GateEError(
            f"帧末 hook 长度异常：{len(bytes(frame_hook))} ≠ {FRAME_HOOK_SIZE}")

    # 洞区布局检查：主洞不越配置表；帧末洞不与配置表重叠、不越安全范围末端
    if CFG_BASE < CAVE_BASE + len(code):
        raise GateEError("门控洞越过配置表")
    if FRAME_CAVE_BASE < CFG_BASE + CFG_MAX:
        raise GateEError("帧末洞与配置表重叠")
    for base, size, label in ((CAVE_BASE, len(code), "门控洞"),
                              (FRAME_CAVE_BASE, len(frame_code), "帧末洞")):
        in_first = CAVE_RANGE_FIRST[0] <= base and base + size <= CAVE_RANGE_FIRST[1]
        in_second = CAVE_RANGE_SECOND[0] <= base and base + size <= CAVE_RANGE_SECOND[1]
        if not (in_first or in_second):
            raise GateEError(f"{label} @0x{base:X}（{size} B）不在用户指定安全范围")
    return code, hook, frame_code, bytes(frame_hook)


# ---------------------------------------------------------------------------
# 输入解析
# ---------------------------------------------------------------------------
def parse_fn_sources(profile, board, profile_name: str = "") -> Tuple[int, ...]:
    """从**方案 JSON 的 layer0 生效 key_id** 推导 Fn 来源配置表项。

    2026-12-01 21:xx 用户最终口径：不再有 ``routing.fn_sources`` 结构。
    每个 key_address 的生效 key_id=0xFF 即 Fn 源（矩阵取电气地址，GPIO 取
    0xFF 哨兵）；GPIO 有无由 cfg 判定。解析集中在 :mod:`core.fn_config`。
    """
    from core import fn_config
    try:
        return fn_config.sources(profile, board)
    except fn_config.FnSourceError as exc:
        raise GateEError(str(exc)) from exc


def build(board, profile) -> Tuple[Optional[BleFnSourcePlan], List[str]]:
    """按**方案 JSON 的 layer0 生效定义**生成 BLE Fn 来源补丁。

    2026-12-01 21:xx：Fn 来源 = 方案里生效 key_id=0xFF 的键，不再读
    ``routing.fn_sources``；cfg 只提供默认布局与 GPIO 存在性判定。
    """
    try:
        sources = parse_fn_sources(profile, board)
    except GateEError as exc:
        return None, [str(exc)]

    code, hook, frame_code, frame_hook = _assemble()
    if CFG_BASE < CAVE_BASE + len(code):
        return None, [f"配置表 0x{CFG_BASE:X} 与门控洞（结束 0x{CAVE_BASE+len(code):X}）重叠"]
    if FRAME_CAVE_BASE < CFG_BASE + CFG_MAX:
        return None, ["帧末洞与配置表重叠"]

    config = bytearray([END_MARK] * CFG_MAX)
    for i, item in enumerate(sources):
        config[i] = item
    config = bytes(config)

    return BleFnSourcePlan(sources, code, config, hook, frame_code, frame_hook), []


# ---------------------------------------------------------------------------
# 写入与静态校验
# ---------------------------------------------------------------------------
def apply(orig: bytes, plan: BleFnSourcePlan) -> bytes:
    """把补丁写入固件副本，返回新字节串；不修改入参。"""
    need = max(CFG_BASE + len(plan.config),
               CAVE_BASE + len(plan.code),
               HOOK_ADDR + len(plan.hook),
               FRAME_CAVE_BASE + len(plan.frame_code),
               FRAME_HOOK_ADDR + len(plan.frame_hook))
    if len(orig) < need:
        raise GateEError(f"固件过小（{len(orig)} B），无法覆盖 0x{need:X}")
    out = bytearray(orig)
    if bytes(out[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise GateEError(
            f"门控点 0x{HOOK_ADDR:X} 前置字节不匹配，拒绝改写"
            f"（实际 {out[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE].hex(' ')}）")
    if bytes(out[FRAME_HOOK_ADDR:FRAME_HOOK_ADDR + FRAME_HOOK_SIZE]) != FRAME_HOOK_EXPECT:
        raise GateEError(
            f"帧末点 0x{FRAME_HOOK_ADDR:X} 前置字节不匹配，拒绝改写"
            f"（实际 {out[FRAME_HOOK_ADDR:FRAME_HOOK_ADDR+FRAME_HOOK_SIZE].hex(' ')}）")
    for base, data, label in (
            (CAVE_BASE, plan.code, "门控洞"),
            (FRAME_CAVE_BASE, plan.frame_code, "帧末洞"),
            (CFG_BASE, plan.config, "配置表区")):
        if any(b != 0xFF for b in out[base:base + len(data)]):
            raise GateEError(f"{label} 0x{base:X} 非全 FF，拒绝改写")
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: BleFnSourcePlan,
           *, extra_allowed: Tuple[Tuple[int, int], ...] = ()) -> List[str]:
    """逐字节校验：五区一致、白名单外零改动、保护区零触碰、两个 hook 回读。"""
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
    for addr, expect, cave, label in (
            (HOOK_ADDR, plan.hook, CAVE_BASE, "门控 hook"),
            (FRAME_HOOK_ADDR, plan.frame_hook, FRAME_CAVE_BASE, "帧末 hook")):
        first = list(md.disasm(bytes(patched[addr:addr + 4]), addr))
        got = first[0].op_str if first else "（无指令）"
        target_ok = got.lstrip("#").lower() == f"0x{cave:x}"
        if not first or first[0].mnemonic != "bl" or not target_ok:
            issues.append(f"{label} BL 回读异常（应为 bl #{cave:X}，实际 {got}）")
    return issues


def report_lines(plan: BleFnSourcePlan) -> List[str]:
    src = ", ".join("GPIO" if s == GPIO_MARK else f"0x{s:02X}" for s in plan.sources)
    return [
        f"BLE Fn 来源（集合 OR）：{src or '（空，第二层整层不生效）'}",
        f"配置表 @0x{CFG_BASE:X}：{plan.config.hex(' ')}",
        f"门控洞 @0x{CAVE_BASE:X}..0x{CAVE_BASE+len(plan.code):X}（{len(plan.code)} B）",
        f"门控 hook @0x{HOOK_ADDR:X}：{plan.hook.hex(' ')}",
        f"帧末洞 @0x{FRAME_CAVE_BASE:X}..0x{FRAME_CAVE_BASE+len(plan.frame_code):X}"
        f"（{len(plan.frame_code)} B）",
        f"帧末 hook @0x{FRAME_HOOK_ADDR:X}：{plan.frame_hook.hex(' ')}",
        f"帧末每帧在完整 local_64[0..15] 上判位 → MATRIX_FN_RAM@0x{MATRIX_FN_RAM:X}",
        "门控洞 = MATRIX_FN_RAM OR 当前行位图 local_64[r5] OR GPIO P0.6 实时直读",
        f"组合态写入 RAM 0x{FN_STATE_RAM:X}（媒体替换门控 + FnLock XOR 共用）",
        "V7 无 TTL / 帧计数 / 第二 hook；刷机后只需清零 MATRIX_FN_RAM 1 B",
        "注意：媒体替换调用点 0x1EA28 早于门控点 0x1EB6C，首帧媒体可能延迟一帧",
        "注意：0x20002109 另有原厂多处写入点，本补丁未改，状态可能被覆盖",
        "本补丁只做切片 A 普通键门控 + 媒体状态；GPIO→LCtrl（切片 B）与门 F 不在范围",
    ]
