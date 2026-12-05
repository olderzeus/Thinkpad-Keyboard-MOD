"""BLE 媒体边沿同步层（正式层，2026-12-02 固化）—— 修「按住媒体键成对连发」。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。

== 根因（2026-12-02 三组日志对照 + 反汇编取证）==
用户日志对照：
- BLE 普通键 Z 按住 889ms → 13 DOWN + 1 UP（DOWN 间隔 31ms，首间隔 503ms）
  = Windows typematic，设备只发 1 DOWN，正常；
- BLE 媒体键（layer0 重定义的静音）按住 1026ms → 34 DOWN + 34 UP 成对、
  每对周期 ~30ms = 设备每连接事件重发一次完整按下+松开，异常；
- 2.4G 原厂媒体按住 6469ms → 恰好 1 DOWN + 1 UP，按住期间零连发，正确基准。

反汇编取证（logs/gateF/probe_edge_and_g24.log / find_fe_writer2.log /
find_23bbc_callers.log / dump_report_chain.log）：
- 媒体报告入口 `FUN_0002376c@0x2376C` 在 0x23784..0x2378C 用
  `memcmp(FC=0x200020FC, FE=0x200020FE, 2)` 判「是否新按下」；相等就跳过报告。
  这个函数**只判不写**，不更新 FE 影子。
- FE 影子由原厂 `FUN_00023BBC@0x23BBC`（0x23BCA 循环把 FC[0..1] 拷到 FE[0..1]）
  更新，唯一调用点 `0x242A0`，且有前置 flag 条件（0x2000210A / 0x2000210D）。
- 第一层媒体键（layer0 数字键重定义的 0xF0–0xFE）走 0x1EB28 洞写 FC，
  不经过原厂媒体按下路径，0x210A/0x210D 不会被置 → 0x23BBC 不被调用 →
  FE 永远停在旧值 → 每帧 memcmp 都判为新按下 → 每 30ms 发一对 DOWN/UP。

== 修复逻辑（与 2.4G 原厂「按一次触发一次」对齐）==
hook `0x23788`（原 4 B `ff f7 aa ff` = bl 0x236E0 memcmp）改为 b.w 洞。洞内：

    push {r1,r2,r3,r4,lr}           @ r0 保留（洞入口 r0=FC ptr, r1=FE ptr, r2=2）
    bl 0x236E0                      @ 复现 memcmp(FC,FE,2) -> r0 (0=相等/非0=不等)
    mov r4, r0                      @ 保存判新结果
    cmp r0, #0
    beq edge_done                   @ 相等（影子已同步）→ 不写
    @ 不等（新按下/新松开）→ FE[0..1] = FC[0..1]，建立边沿
    ldr FE/FC 地址；ldrb [FC] → strb [FE]；ldrb [FC,#1] → strb [FE,#1]
  edge_done:
    mov r0, r4                      @ 还原 memcmp 结果给原函数 0x2378C cbz
    pop {r1,r2,r3,r4,lr}
    b.w 0x2378C                     @ 回到原报告分支

关键性质：
- 洞在 `FUN_0002376C` 报告组装阶段，**不在扫描循环内**，符合架构红线；
- 只在 memcmp 判「不等」时写影子，与 0x23BBC 语义一致（幂等，两侧同时写也无妨）；
- memcmp 结果 r0 原样还原，0x2378C 的 cbz 分支行为不变，第二层 A5+Q 放行链不受影响；
- 不改 FC、不改 gate/flag、不写任何诊断 RAM；FC==FE 时完全 no-op。

按住序列：第 1 帧 FC!=FE → 写 FE=FC → 发 1 次报告 → 后续帧 FC==FE → 抑制；
松开帧 FC=0,FE=媒体码 → 不等 → 写 FE=0 → 发 1 次松开 → 后续抑制。成对且不连发。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_f_storage

HOOK_ADDR = 0x23788
HOOK_SIZE = 4
HOOK_EXPECT = bytes.fromhex("ff f7 aa ff")   # bl 0x236E0 (memcmp FC,FE,2)
RETURN_ADDR = 0x2378C
MEMCMP_ADDR = 0x236E0

CAVE_BASE = 0x4C000
CAVE_END = 0x4C080                             # 边沿同步洞上限（第二段空闲区内，0x4C000 全空闲）

MEDIA_REPORT = 0x200020FC                      # FC
MEDIA_SHADOW = 0x200020FE                      # FE（影子）

PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_SECOND_FIRST, gate_f_storage.CAVE_SECOND_END


class GateBleEdgeSyncError(ValueError):
    """BLE 边沿同步洞结构性错误。"""


@dataclass(frozen=True)
class EdgeSyncPlan:
    code: bytes
    hook: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "BLE 媒体边沿同步洞"),
            (HOOK_ADDR, self.hook, "BLE 媒体 memcmp hook"),
        )


# 洞入口 r0=FC ptr, r1=FE ptr, r2=2（均为 memcmp 实参，入口未 push r0）
# r0 必须原样还原给 0x2378C 的 cbz；故 push r1-r4,lr，用 r4 暂存判新结果。
_ASM = f"""
push {{r1, r2, r3, r4, lr}}
bl 0x{MEMCMP_ADDR:X}                    @ r0 = memcmp(FC,FE,2)
mov r4, r0                              @ save new-edge result
cmp r0, #0
beq edge_done                           @ FC==FE: no-op
movw r1, #0x{MEDIA_REPORT & 0xffff:04x}
movt r1, #0x{MEDIA_REPORT >> 16:04x}
movw r2, #0x{MEDIA_SHADOW & 0xffff:04x}
movt r2, #0x{MEDIA_SHADOW >> 16:04x}
ldrb r3, [r1]
strb r3, [r2]
ldrb r3, [r1, #1]
strb r3, [r2, #1]
edge_done:
mov r0, r4                              @ restore memcmp result
pop {{r1, r2, r3, r4, lr}}
b.w 0x{RETURN_ADDR:X}
"""


def build() -> Tuple[EdgeSyncPlan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE_BASE)
        bw, _ = ks.asm(f"b.w 0x{CAVE_BASE:X}", HOOK_ADDR)
    except Exception as exc:  # noqa: BLE001
        return None, [f"边沿同步洞汇编失败：{exc}"]
    code, hook = bytes(enc), bytes(bw)
    errs: List[str] = []
    if len(hook) != HOOK_SIZE:
        errs.append(f"hook 长度异常：{len(hook)} != {HOOK_SIZE}")
    if not (CAVE_BASE + len(code) <= CAVE_END):
        errs.append(f"边沿洞越界：0x{CAVE_BASE+len(code):X} > 0x{CAVE_END:X}")
    if not (CAVE_RANGE[0] <= CAVE_BASE and CAVE_END <= CAVE_RANGE[1]):
        errs.append(f"边沿洞不在用户给定第二段 0x{CAVE_RANGE[0]:X}..0x{CAVE_RANGE[1]:X} 内")
    errs.extend(check_epilogue(code))
    if errs:
        return None, errs
    return EdgeSyncPlan(code, hook), []


def check_epilogue(code: bytes) -> List[str]:
    """校验洞尾正确还原 r0 并跳回 0x2378C；禁止 pop 到 pc。"""
    errs: List[str] = []
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    tail_addr = CAVE_BASE + len(code) - 4
    bw, _ = ks.asm(f"b.w 0x{RETURN_ADDR:X}", tail_addr)
    if not code.endswith(bytes(bw)):
        errs.append(f"洞尾缺少 b.w 0x{RETURN_ADDR:X}")
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    except ImportError:
        return errs
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    insns = list(md.disasm(code, CAVE_BASE))
    for ins in insns:
        if ins.mnemonic.startswith("pop") and "pc" in ins.op_str:
            errs.append(f"洞内 0x{ins.address:X} pop 到 pc 会破坏返回地址，禁止")
            break
    # 尾部：mov r0,r4 / pop {r1,r2,r3,r4,lr} / b.w 0x2378C
    ops = [(i.mnemonic, i.op_str) for i in insns[-3:]]
    if not ops or ops[-1][0] not in ("b", "b.w") or "2378c" not in ops[-1][1].lower():
        errs.append("洞尾未跳回 0x2378C")
    if len(ops) >= 2 and not (ops[-2][0].startswith("pop") and "lr" in ops[-2][1]):
        errs.append("洞尾缺少 pop 恢复 lr")
    if len(ops) >= 3 and not (ops[-3][0] == "mov" and ops[-3][1] == "r0, r4"):
        errs.append("洞尾缺少 mov r0,r4 判新结果还原")
    # 影子写必须恰好 2 组 strb r3,[r2...]（FE[0] 与 FE[1]）
    strb = [i for i in insns if i.mnemonic == "strb"
            and i.op_str.startswith("r3, [r2")]
    if len(strb) != 2:
        errs.append(f"影子写 strb r3,[r2..] 数量应为 2，实际 {len(strb)}")
    return errs


def apply(orig: bytes, plan: EdgeSyncPlan) -> bytes:
    if len(orig) < CAVE_END:
        raise GateBleEdgeSyncError("固件过小，无法覆盖边沿同步洞")
    if bytes(orig[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise GateBleEdgeSyncError(
            f"memcmp hook 0x{HOOK_ADDR:X} 前置字节不匹配："
            f"实际 {bytes(orig[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE]).hex(' ')}，"
            f"期望 {HOOK_EXPECT.hex(' ')}")
    if any(b != 0xFF for b in orig[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise GateBleEdgeSyncError(f"边沿洞 @0x{CAVE_BASE:X} 非全 FF，拒绝覆盖")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: EdgeSyncPlan,
           *, extra_allowed: Tuple[Tuple[int, int], ...] = ()) -> List[str]:
    issues: List[str] = []
    if len(orig) != len(patched):
        return [f"长度变化 {len(orig)}→{len(patched)}"]
    allowed = [(off, off + len(data)) for off, data, _ in plan.regions()]
    allowed.extend(extra_allowed)

    def is_allowed(pos: int) -> bool:
        return any(lo <= pos < hi for lo, hi in allowed)

    outside = [i for i, (a, b) in enumerate(zip(orig, patched)) if a != b and not is_allowed(i)]
    if outside:
        issues.append(f"白名单外改动 {len(outside)} 处（如 "
                      f"{', '.join(f'0x{x:X}' for x in outside[:8])}）")
    for off, data, label in plan.regions():
        if bytes(patched[off:off + len(data)]) != data:
            issues.append(f"{label} @0x{off:X} 与生成值不一致")
    if patched[PROTECTED_START:] != orig[PROTECTED_START:]:
        issues.append(f"保护区 0x{PROTECTED_START:X}..EOF 被改动")
    from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    first = list(md.disasm(bytes(patched[HOOK_ADDR:HOOK_ADDR + 4]), HOOK_ADDR))
    if not first or first[0].mnemonic not in ("b", "b.w") or \
            f"0x{CAVE_BASE:x}" not in first[0].op_str.lower():
        issues.append(f"hook 回读异常（应为 b.w 0x{CAVE_BASE:X}）")
    return issues


def report_lines(plan: EdgeSyncPlan) -> List[str]:
    return [
        f"BLE 媒体边沿同步洞 @0x{CAVE_BASE:X}（{len(plan.code)} B），"
        f"hook @0x{HOOK_ADDR:X}（{len(plan.hook)} B：b.w 复现 memcmp）",
        f"hook 原字节 {HOOK_EXPECT.hex(' ')} = bl 0x{MEMCMP_ADDR:X} memcmp(FC,FE,2)，"
        f"洞内复现后 b.w 0x{RETURN_ADDR:X}，r0 判新结果原样还原",
        "根因：报告入口 FUN_0002376C 只 memcmp 判新不写影子；FE 影子由原厂 "
        "FUN_00023BBC(0x23BBC) 更新且受 0x210A/0x210D flag 控制；"
        "第一层媒体键走 0x1EB28 洞写 FC 不置该 flag → FE 不跟随 → 每帧判新 → 连发",
        "洞内 memcmp!=0（新按下/松开）→ FE[0..1]=FC[0..1] 建立边沿；相等时 no-op",
        "对齐 2.4G 原厂：按住 6.5s 恰好 1 DOWN+1 UP；修后 BLE 媒体也应成对、不连发",
        "不改 FC、不改 gate/flag、不在扫描循环内插洞、不写诊断 RAM",
        "实测对照：修前 BLE 媒体按住 1026ms → 34 对 DOWN/UP；"
        "BLE 普通键为 Windows typematic（13 DOWN+1 UP，正常）",
    ]


__all__ = ["EdgeSyncPlan", "GateBleEdgeSyncError", "HOOK_ADDR", "HOOK_SIZE", "HOOK_EXPECT",
           "RETURN_ADDR", "MEMCMP_ADDR", "CAVE_BASE", "CAVE_END", "build", "apply", "verify",
           "check_epilogue", "report_lines"]
