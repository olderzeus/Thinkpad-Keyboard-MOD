"""BLE 媒体报告入口修复层（正式层，2026-12-02 固化）。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。

== 为什么需要这一层（实机定位结论）==
门 F BLE 洞（2026-12-03 起 `0x4B380`，此前 `0x4B400`）在帧末把媒体 dst 写进 `MEDIA_REPORT@0x200020FC`
（A5+Q 命中 Q→静音写 FC=0xF1，已由运行时探针逐帧证实 100% 正确），
但原厂媒体报告入口 `FUN_0002376c@0x2376C` 有三道跳过关卡：

    0x23770  gate   @0x20002116 != 0        -> 跳过报告
    0x23776  flag   @0x20001DF4 != 0        -> 跳过报告
    0x23788  FUN_000236e0(FC, FE) 相等       -> 跳过报告（边沿抑制）

原厂在媒体按下时把 flag 置 1（0x1E6B2 `movs r0,#1; strb r0,[r1]`）。
门 E 把矩阵 Fn 源键（A5）与目标键（Q）都从 HID 报告吞掉后，原厂扫描看不到
新按键沿，flag 不会被清除，于是报告入口在 0x23776 直接跳过 —— 这就是
"门 F 洞写对了 FC 但抓包无静音"的真因（按住瞬间实测 flag=0x01）。

== 修复逻辑（实机验证 PASS，2026-12-02 11:15，7/7 按放成对）==
hook `0x2376C` 原 4 B `10 b5 04 46`（push {r4,lr}; mov r4,r0）改为
`b.w 0x2EA00`。洞内：

    FC = [0x200020FC]
    if FC == 0: 直接复现原函数并返回        # 无媒体码时不干预
    if fn 仍按住 (MATRIX_FN_RAM!=0 或 GPIO P0.6 低):
        [0x20002116] = 0                    # 清 gate
        [0x20001DF4] = 0                    # 清 flag -> 放行第二层媒体报告
    else:                                   # fn 松开：完全不干预
        # 关键（2026-12-02 修正）：绝不在此清 FC。第一层媒体键（layer0 直接
        # 定义在数字键上的 0xF0..0xFB，不按 Fn）按下时 fn 松开、FC=媒体码，
        # 旧版 release 兜底会把 FC 清 0，导致 BLE 第一层媒体全部失效。
        # 第二层 A5+Q 的 release 靠原厂路径自然成对（v3 实测 release_clear=0），
        # 兜底从未触发，删除它对第二层无影响。
        no-op
    复现 push {r4,lr}; mov r4,r0; b.w 0x23770

不改 FC/FE（保留原厂 FC==FE 边沿抑制与第一层媒体链）；只用 b.w 不用 bl，lr
保持原调用者返回地址，函数体末尾 `pop {r4,pc}` 能正确返回。

== 与诊断镜像的关系 ==
logs/gateF 下的探针洞（门F探针 0x4B600、gate洞 0x4B800）是定位用的临时镜像，
正式链路从未包含。本模块只固化报告入口洞 0x2EA00 的**修复逻辑**（2026-12-03 从第二段 0x4B900 迁入第一段，洞体位置无关、字节不变），不写任何
诊断 RAM（0x20002B70/0x80/0x90），洞体因此比探针版短。

架构红线（用户 2026-12-01）：不在第一遍矩阵扫描循环内 HOOK/碰扫描硬件。
本洞在扫描完成后的报告组装阶段，只读/写媒体报告 RAM，不碰扫描硬件、
不碰门 E 配置表 0x2E100。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_f_storage

HOOK_ADDR = 0x2376C
HOOK_SIZE = 4
HOOK_EXPECT = bytes.fromhex("10 b5 04 46")   # push {r4,lr}; mov r4,r0
RETURN_ADDR = 0x23770

CAVE_BASE = 0x2EA00
CAVE_END = 0x2EB00                            # 报告洞上限（第一段 BLE 区内）

MEDIA_REPORT = 0x200020FC
GATE_RAM = 0x20002116
FLAG_RAM = 0x20001DF4
MATRIX_FN_RAM = 0x20002B60
P0IN = 0x50000510

PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_FIRST_FIRST, gate_f_storage.CAVE_FIRST_END


class GateFReportError(ValueError):
    """报告入口修复洞结构性错误。"""


@dataclass(frozen=True)
class ReportPlan:
    code: bytes
    hook: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "BLE 媒体报告入口修复洞"),
            (HOOK_ADDR, self.hook, "BLE 媒体报告入口 hook"),
        )


# 洞入口 r0 = FUN_00023700 传入参数；洞内先 push {r0..r4} 保护，
# 出口 pop 恢复 r0 后复现原 prologue push {r4,lr}; mov r4,r0; b.w 0x23770。
_ASM = f"""
push {{r0, r1, r2, r3, r4}}
movw r1, #0x{MEDIA_REPORT & 0xffff:04x}
movt r1, #0x{MEDIA_REPORT >> 16:04x}
ldrb r3, [r1]                       @ r3 = FC
cmp r3, #0
beq fix_done                        @ FC==0: no-op
@ matrix Fn first
movw r0, #0x{MATRIX_FN_RAM & 0xffff:04x}
movt r0, #0x{MATRIX_FN_RAM >> 16:04x}
ldrb r0, [r0]
cmp r0, #0
bne press_path
@ GPIO P0.6 active low: bit6==0 means pressed
movw r0, #0x{P0IN & 0xffff:04x}
movt r0, #0x{P0IN >> 16:04x}
ldr r0, [r0]
lsrs r0, r0, #6
ands r0, r0, #1
cmp r0, #0
beq press_path
@ fn up: no-op. NEVER clear FC here: first-layer media keys (layer0
@ 0xF0..0xFB on plain keys, no Fn) also arrive with fn up and FC!=0.
b fix_done
press_path:
movs r0, #0
movw r1, #0x{GATE_RAM & 0xffff:04x}
movt r1, #0x{GATE_RAM >> 16:04x}
strb r0, [r1]                       @ gate = 0
movw r1, #0x{FLAG_RAM & 0xffff:04x}
movt r1, #0x{FLAG_RAM >> 16:04x}
strb r0, [r1]                       @ flag = 0
fix_done:
pop {{r0, r1, r2, r3, r4}}
push {{r4, lr}}
mov r4, r0
b.w 0x{RETURN_ADDR:X}
"""


def build() -> Tuple[ReportPlan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE_BASE)
        bw, _ = ks.asm(f"b.w 0x{CAVE_BASE:X}", HOOK_ADDR)
    except Exception as exc:  # noqa: BLE001
        return None, [f"报告入口修复洞汇编失败：{exc}"]
    code = bytes(enc)
    hook = bytes(bw)
    errs: List[str] = []
    if len(hook) != HOOK_SIZE:
        errs.append(f"hook 长度异常：{len(hook)} != {HOOK_SIZE}")
    if not (CAVE_BASE + len(code) <= CAVE_END):
        errs.append(f"报告洞越界：0x{CAVE_BASE+len(code):X} > 0x{CAVE_END:X}")
    if CAVE_BASE < gate_f_storage.BLE_HOTKEY_CAVE + 0x200:
        errs.append("报告洞与第一段 BLE 热键洞 0x2E800 区重叠")
    if not (CAVE_RANGE[0] <= CAVE_BASE and CAVE_END <= CAVE_RANGE[1]):
        errs.append(f"报告洞不在用户给定第一段 0x{CAVE_RANGE[0]:X}..0x{CAVE_RANGE[1]:X} 内")
    errs.extend(check_epilogue(code))
    if errs:
        return None, errs
    return ReportPlan(code, hook), []


def check_epilogue(code: bytes) -> List[str]:
    """校验洞尾正确复现原 prologue 且跳回 0x23770；禁止 pop 到 pc。"""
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
    # 尾部三条：push {r4,lr} / mov r4,r0 / b.w 0x23770
    ops = [(i.mnemonic, i.op_str) for i in insns[-3:]]
    if not ops or ops[-1][0] not in ("b", "b.w") or "23770" not in ops[-1][1]:
        errs.append("洞尾未跳回 0x23770")
    if len(ops) >= 2 and not (ops[-2][0] == "mov" and ops[-2][1] == "r4, r0"):
        errs.append("洞尾缺少 mov r4,r0 复现")
    if len(ops) >= 3 and not (ops[-3][0].startswith("push") and "r4" in ops[-3][1] and "lr" in ops[-3][1]):
        errs.append("洞尾缺少 push {r4,lr} 复现")
    return errs


def apply(orig: bytes, plan: ReportPlan) -> bytes:
    if len(orig) < CAVE_END:
        raise GateFReportError("固件过小，无法覆盖报告入口修复洞")
    if bytes(orig[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise GateFReportError(
            f"报告入口 hook 0x{HOOK_ADDR:X} 前置字节不匹配："
            f"实际 {bytes(orig[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE]).hex(' ')}，"
            f"期望 {HOOK_EXPECT.hex(' ')}")
    if any(b != 0xFF for b in orig[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise GateFReportError(f"报告洞 @0x{CAVE_BASE:X} 非全 FF，拒绝覆盖")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: ReportPlan,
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


def report_lines(plan: ReportPlan) -> List[str]:
    return [
        f"BLE 媒体报告入口修复洞 @0x{CAVE_BASE:X}（{len(plan.code)} B），"
        f"hook @0x{HOOK_ADDR:X}（{len(plan.hook)} B：b.w）",
        f"hook 原字节 {HOOK_EXPECT.hex(' ')} = push {{r4,lr}}; mov r4,r0，"
        f"洞尾复现后 b.w 0x{RETURN_ADDR:X}，lr 保持原调用者返回地址",
        "真因：原厂媒体按下置 flag(0x1DF4)=1，门 E 吞键后扫描看不到新按键沿、"
        "flag 不清除，报告入口 0x23776 据此跳过媒体报告",
        "洞内 FC!=0 且 fn 仍按住 -> 清 gate(0x2116)+flag(0x1DF4) 放行第二层媒体；"
        "fn 松开 -> 完全 no-op，不碰 FC",
        "关键修正（2026-12-02）：fn 松开时绝不清 FC。第一层媒体键（layer0 直接"
        "定义在数字键上的 0xF0..0xFB，不按 Fn）按下时同为 fn 松开+FC!=0，"
        "旧 release 兜底会把它清 0 导致 BLE 第一层媒体全部失效；已删除",
        "第二层 A5+Q 的 release 靠原厂路径自然成对（v3 实测 release_clear=0，"
        "兜底从未触发），删除它不影响第二层",
        "不改 FC/FE：保留原厂 FC==FE 边沿抑制，避免持续按住连发",
        "FC==0 时直接复现原函数，不干预非媒体路径",
        "不写任何诊断 RAM；定位用探针洞 0x4B600/0x4B800 不在正式链路内",
        "实机 2026-12-02 11:15：矩阵 A5+Q 静音 7/7 按放成对，无幽灵 E2、无丢失松开",
    ]


__all__ = ["ReportPlan", "GateFReportError", "HOOK_ADDR", "HOOK_SIZE", "HOOK_EXPECT",
           "RETURN_ADDR", "CAVE_BASE", "CAVE_END", "build", "apply", "verify",
           "check_epilogue", "report_lines"]
