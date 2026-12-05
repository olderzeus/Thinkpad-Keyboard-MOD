"""BLE 第一层媒体槽翻译洞（**已废弃，未挂载**，2026-12-02 历史方案）。

> 状态：本方案已被 `gate_ble_early_map`（专用 ID 洞）取代，2026-12-02 起
> `build_from()` 不再挂载本模块，不产生任何镜像字节。下列 CAVE_BASE=0x4BD00
> 等地址均为**历史值**，第二段该址已于 2026-12-03 迁走并释放给 2.4G，
> 本模块常量不反映实际落址，仅留作历史参考，禁止据此回退。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。

== 为什么需要这一层 ==
方案 layer0 把若干数字键重定义为媒体槽 0xF0..0xFE（新 15 槽），门 D 数据层已把
统一槽号写进 BLE 键码表 0x2CBF0。原厂 `FUN_0001e40c` 在 0x1EB24 读当前键值、
0x1EB28 写媒体缓冲 0x200020FC；下游 `FUN_00023700` 用 `FC & 0xF` 查运行时
usage 表（表A @0x2000212E / 表B @0x20002122）。于是：

    槽 0xF0 -> idx0 -> 0x0192 计算器
    槽 0xF1 -> idx1 -> 0x00E2 静音
    槽 0xF2 -> idx2 -> 0x00EA 音量−
    ……

即**整体偏移一格**：用户设 F1=静音却出计算器、设 F2=音量−却出静音（2026-12-02
12:04 抓包已证）。第二层没有这个问题，因为门 F BLE 洞写的是 dst 表 0x4B200
的翻译值（F1→0xF1、F2→0xF2…），低 4 位恰好对齐 usage 表。

== 修复逻辑（与 2.4G 第一层洞完全对称）==
hook 0x1EB28（原 4 B `strb.w r0, [sl]` = 8a f8 00 00），用 `b.w` 跳到洞
0x4BD00；不用 bl（此处 sl=r10 是媒体缓冲指针，栈上无调用者 lr 可借用）。

洞内：
    r0 = 当前键值（F0 段媒体槽）
    if 0xF0 <= r0 <= 0xFB:
        dst = [0x4B200 + (r0 - 0xF0)]   # 复用 gate_f_ble 生成的 BLE dst 表
        if dst != 0: r0 = dst           # 翻译后写 FC，落回正确的 usage idx
    其余键码原样透传
    复现 strb.w r0, [sl]; b.w 0x1EB2C

这样第一层与第二层写进 0x200020FC 的是**同一套 dst 值**，下游无需区分来源：
    F1 槽 0xF0 -> dst 0xF1 -> idx1 -> 静音
    F2 槽 0xF1 -> dst 0xF2 -> idx2 -> 音量−
    F3 槽 0xF2 -> dst 0xF3 -> idx3 -> 音量+
    F5 槽 0xF4 -> dst 0xF4 -> idx4 -> 亮度−
    F6 槽 0xF5 -> dst 0xF5 -> idx5 -> 亮度+
dst==0 的槽（F4/F7–F12）保持原槽号，由原厂链自行处理（配置先行、能力逐步补齐）。

== 架构边界 ==
- 洞只在原厂媒体出口对**已读出的键码**做查表翻译，不读扫描硬件、不改变扫描
  流程、不碰门 E 配置表 0x2E100，也不读 MATRIX_FN_RAM；
- 门 F 第二层洞 @0x1ECC8 在帧末之后直接写 FC，不经过 0x1EB28，故本层只影响
  第一层，不会二次翻译第二层；
- 不写任何诊断 RAM，与一次性脚本无关联。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_f_storage

HOOK_ADDR = 0x1EB28
HOOK_SIZE = 4
HOOK_EXPECT = bytes.fromhex("8a f8 00 00")   # strb.w r0, [sl]
RETURN_ADDR = 0x1EB2C

CAVE_BASE = 0x4BD00
CAVE_END = 0x4BE00
BLE_DST_TABLE = gate_f_storage.BLE_DST_TABLE  # 0x4B200，由 gate_f_ble 生成
MEDIA_SLOT_MIN = 0xF0
MEDIA_SLOT_MAX = 0xFE

PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_SECOND_FIRST, gate_f_storage.CAVE_SECOND_END


class BleFirstLayerError(ValueError):
    """BLE 第一层翻译洞结构性错误。"""


@dataclass(frozen=True)
class BleFirstLayerPlan:
    code: bytes
    hook: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "BLE 第一层媒体槽翻译洞"),
            (HOOK_ADDR, self.hook, "BLE 媒体出口 hook"),
        )


# keystone 只接受 ASCII 注释。洞尾精确复现原 strb.w r0,[sl] 与后续 b.w。
_ASM = f"""
push {{r1, r2, r3}}
movs r2, #0xf0
cmp r0, r2
blo blefl_done
movs r2, #0xfe
cmp r0, r2
bhi blefl_done
subs r2, r0, #0xf0
movw r3, #0x{BLE_DST_TABLE & 0xffff:04x}
movt r3, #0x{BLE_DST_TABLE >> 16:04x}
ldrb r2, [r3, r2]
cmp r2, #0
beq blefl_done
mov r0, r2
blefl_done:
pop {{r1, r2, r3}}
strb.w r0, [sl]
b.w 0x{RETURN_ADDR:X}
"""


def check_epilogue(code: bytes) -> List[str]:
    """洞尾必须精确复现 strb.w r0,[sl]; b.w 0x1EB2C；禁止 pop 到 pc。"""
    errs: List[str] = []
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    bw, _ = ks.asm(f"b.w 0x{RETURN_ADDR:X}", CAVE_BASE + len(code) - 4)
    if not code.endswith(bytes(bw)):
        errs.append(f"洞尾缺少 b.w 0x{RETURN_ADDR:X}")
    strb, _ = ks.asm("strb.w r0, [sl]", CAVE_BASE + len(code) - 8)
    if not code[len(code) - 8:len(code) - 4] == bytes(strb):
        errs.append("洞尾缺少 strb.w r0,[sl] 原语义复现")
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    except ImportError:
        return errs
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    for ins in md.disasm(code, CAVE_BASE):
        if ins.mnemonic.startswith("pop") and "pc" in ins.op_str:
            errs.append(f"洞内 0x{ins.address:X} pop 到 pc 会破坏控制流，禁止")
            break
    return errs


def build() -> Tuple[BleFirstLayerPlan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE_BASE)
        bw, _ = ks.asm(f"b.w 0x{CAVE_BASE:X}", HOOK_ADDR)
    except Exception as exc:  # noqa: BLE001
        return None, [f"BLE 第一层洞汇编失败：{exc}"]
    code, hook = bytes(enc), bytes(bw)
    errs: List[str] = []
    if len(hook) != HOOK_SIZE:
        errs.append(f"hook 长度异常：{len(hook)} != {HOOK_SIZE}")
    if CAVE_BASE + len(code) > CAVE_END:
        errs.append(f"洞越界：0x{CAVE_BASE+len(code):X} > 0x{CAVE_END:X}")
    if CAVE_BASE < BLE_DST_TABLE + gate_f_storage.BLE_DST_TABLE_SIZE:
        errs.append("洞区与 BLE dst 表 0x4B200 重叠")
    if not (CAVE_RANGE[0] <= CAVE_BASE and CAVE_END <= CAVE_RANGE[1]):
        errs.append(f"洞不在用户给定第二段 0x{CAVE_RANGE[0]:X}..0x{CAVE_RANGE[1]:X} 内")
    errs.extend(check_epilogue(code))
    if errs:
        return None, errs
    return BleFirstLayerPlan(code, hook), []


def apply(orig: bytes, plan: BleFirstLayerPlan) -> bytes:
    if len(orig) < CAVE_END:
        raise BleFirstLayerError("固件过小，无法覆盖 BLE 第一层洞")
    if bytes(orig[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise BleFirstLayerError(
            f"BLE 媒体出口 hook 0x{HOOK_ADDR:X} 前置字节不匹配："
            f"实际 {bytes(orig[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE]).hex(' ')}，"
            f"期望 {HOOK_EXPECT.hex(' ')}")
    if any(b != 0xFF for b in orig[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise BleFirstLayerError(f"洞 @0x{CAVE_BASE:X} 非全 FF，拒绝覆盖")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: BleFirstLayerPlan,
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
    body = " ".join(f"{i.mnemonic} {i.op_str}" for i in md.disasm(plan.code, CAVE_BASE))
    for diag in ("2b70", "2b80", "2b90"):
        if diag in body.lower():
            issues.append(f"洞内发现诊断 RAM 引用 0x2000{diag.upper()}，正式层禁止")
    return issues


def report_lines(plan: BleFirstLayerPlan) -> List[str]:
    return [
        f"BLE 第一层媒体槽翻译洞 @0x{CAVE_BASE:X}（{len(plan.code)} B），"
        f"hook @0x{HOOK_ADDR:X}（{len(plan.hook)} B：b.w 0x{CAVE_BASE:X}）",
        f"hook 原字节 {HOOK_EXPECT.hex(' ')} = strb.w r0,[sl]，"
        f"洞尾精确复现后 b.w 0x{RETURN_ADDR:X}；sl(r10)=媒体缓冲指针保持不变",
        "根因：门 D 已把 layer0 媒体槽号 0xF0..0xFE 写进 BLE 键码表 0x2CBF0，"
        "原厂 FUN_00023700 用 FC&0xF 查运行时 usage 表，槽号直接当 idx 整体错位一格"
        "（槽 0xF0→计算器、0xF1→静音）",
        f"洞内 r0 在 0xF0..0xFE -> 查 0x{BLE_DST_TABLE:X}[r0-0xF0] 得 BLE dst，"
        "dst!=0 时翻译后写 FC（与门 F 第二层共用同一套 dst，下游无需区分来源）",
        "dst==0 的槽保持原值由原厂链处理（配置先行、能力逐步补齐）；其余键码原样透传",
        "第一层与第二层写进 0x200020FC 的 dst 值对齐：F1=0xF1 静音、F2=0xF2 音量−、"
        "F3=0xF3 音量+、F5=0xF4 亮度−、F6=0xF5 亮度+",
        "不读扫描硬件、不改扫描流程、不碰门 E 配置表、不写诊断 RAM；"
        "洞在媒体出口翻译已读出的键码，不在扫描循环内插桩采 Fn",
    ]


__all__ = ["BleFirstLayerPlan", "BleFirstLayerError", "HOOK_ADDR", "HOOK_SIZE",
           "HOOK_EXPECT", "RETURN_ADDR", "CAVE_BASE", "CAVE_END", "BLE_DST_TABLE",
           "build", "apply", "verify", "check_epilogue", "report_lines"]
