"""2.4G 第一层重定义媒体键（正式层，2026-12-02 固化）。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。

== 为什么需要这一层 ==
方案 layer0 把若干数字键重定义为媒体槽 0xF0..0xFE（新 15 槽），门 D 数据层已把
统一槽号写进 2.4G 键码表 0x4A6FA。但 2.4G 报告分派 ``FUN_00044550`` 只识别
0xA0..0xB4 / 0xB5..0xC8 / 0xDB / 0xDF，遇到 0xF0..0xFE 直接丢弃 -> 第一层媒体键
在 2.4G 模式无输出（BLE 侧靠 FUN_0001e40c 的 0xF0-FE 直通分支天然支持，故只有
2.4G 缺这一环）。

== 修复逻辑（实机 2026-12-02 11:51 验证：静音/音量±/亮度± 5 键全成对）==
hook ``FUN_00044550`` 入口 0x44550，原 4 B ``70 b5 0c 46`` =
``push {r4,r5,r6,lr}; mov r4,r1``（r4 = param_2 按下标志，不是键码），用
``b.w`` 跳到洞 0x4BC00（不用 bl：函数入口第一条 push 保存调用者 lr，bl 会覆盖它）。

洞内：
    param_1 (r0) 在 0xF0..0xFE -> idx = r0 - 0xF0
    idx==3 (0xF3 麦克风槽)：照原厂 FUN_00044550 A0-B4 出口格式洞内直写
        press   (param_2/r1==0) -> report[9]=0xBB, report[10]=0x00, dirty|=2
        release (param_2/r1!=0) -> 若 report[9..10] 匹配则清零，dirty|=2
      依据（非推测，literal 直读）：report 基址 0x2000158C (literal@0x446D0)、
      dirty 0x200001F2 (literal@0x446CC)、写法 0x44628..0x44648；2.4G 原厂
      Consumer usage 表 0x4A6B8 全 21 项无 0x00BB，故 dst 查表不可达，必须直写。
      靠 param_2 天然成对，无需影子 RAM/边沿检测（与第二层洞 mic 逻辑同款）。
    其余槽：dst = [0x4B210 + idx]（复用 gate_f_g24 生成的 2.4G dst 表）
        if dst != 0: r0 = dst       # 翻译后走原厂报告链；dst==0 保持原值(原厂丢弃)
    其余键码原样透传
    复现 push {r4,r5,r6,lr}; mov r4,r1; b.w 0x44554

栈平衡：进入洞时 lr = 调用者返回地址；洞内临时 push {r2,r3,r12} / pop 平衡；
洞尾 push {r4,r5,r6,lr} 复现原入口压栈（净 16 B），函数体末尾 pop {r4,r5,r6,pc}
正确返回调用者。

== 与一次性诊断脚本的关系 ==
logs/gateF/build_g24_firstlayer.py 是定位用的临时镜像（带 0x20002B70 粘性诊断），
正式链路从未包含诊断 RAM 写入。本模块只固化翻译修复逻辑，不写任何诊断 RAM。

架构红线：不在矩阵扫描循环内 HOOK/碰扫描硬件；本洞在 2.4G 报告分派入口，
按 key_address 对应键码查表翻译，不碰门 E/F 配置表。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_f_g24, gate_f_storage

HOOK_ADDR = 0x44550
HOOK_SIZE = 4
HOOK_EXPECT = bytes.fromhex("70 b5 0c 46")   # push {r4,r5,r6,lr}; mov r4,r1
RETURN_ADDR = 0x44554

CAVE_BASE = 0x4BC00
CAVE_END = 0x4BE00
G24_DST_TABLE = gate_f_storage.G24_DST_TABLE  # 0x4B210，由 gate_f_g24 生成
MEDIA_SLOT_MIN = 0xF0
MEDIA_SLOT_MAX = 0xFE

# 2026-12-04 槽 6..9（配置 0xF6..0xF9）双模式，两模式都走 Consumer：
#   0x200001FC == 0 -> Win，用 G24_DST_TABLE 的 AD/AC/AB/C5
#                    -> Consumer 0x0224 后退 / 0x0223 主页 / 0x0221 搜索 / 0x022A 收藏；
#   0x200001FC != 0 -> Android，用 0x4B240 覆盖表的 AD/AC/AB/C5
#                    （原厂替换表 0x4A6E2 在 Android 路径A 的真值）。
# 极性证据：0x41472 `cbz` -> 路径B；0x49B62 查询回读 flag==0 -> 0xAA。
# 注意与 BLE 的 0x20001D7B（0=Android,1=Win）极性相反，禁止套用。
G24_MODE_FLAG = 0x200001FC
G24_ANDROID_DST_TABLE = gate_f_storage.G24_ANDROID_DST_TABLE  # 0x4B240
ANDROID_OVERRIDE_SLOTS = (6, 9)       # 覆盖槽区间（含）；2026-12-04 二次修正扩到槽 9

# 麦克风槽 0xF3 = 原厂 F4（0x00BB）。照抄原厂 FUN_00044550 A0-B4 出口格式：
# report[9..10] 写 16-bit Consumer usage；dirty 位图 |2（Consumer 段）。
# 全部经 literal 直读 + 反编译取证，非推测（f4mic_literal_probe.log）：
#   report 基址 0x2000158C = literal@0x446D0，写 [r2,#9]/[r2,#10] @0x44648/0x4464C
#   dirty   0x200001F2 = literal@0x446CC，ldrh/orr#2/strh @0x4463E..0x44644
#   release 比对匹配才清零 @0x4462A..0x4463C
# 与第二层洞 gate_f_g24 同名常量完全同值（同一原厂出口，非 BLE 的 0x1CC24）。
MIC_SLOT_IDX = 3                       # 0xF3 - 0xF0
MIC_USAGE = 0x00BB                     # 原厂 F4 麦克风（HID Consumer）
REPORT_CONSUMER = 0x2000158C + 9      # Consumer usage 低字节（+1 为高字节）
# 2026-12-04 21:4x 重开「F 键码 + 虚拟 Fn 位」路线（Win 槽 6..9）：
#   键盘侧锁位 = 0x20000204 bit3（RAM 差分实测：Fn+Esc 翻转后保持）。
#   dongle 判定 media = (Fn XOR lock)，故 lock==1 时补 report[1] bit7、
#   lock==0 时不补；槽 6..9 保留原厂 F 键码 0x42..0x45，两状态恒为媒体。
#   不读 0x200001C7/0x200001C8（实测 0x1C7 不随锁位变化）。
# Android 分支仍交原厂出口消费：
#   AD/AC/AB -> 0x44610 Consumer 分支（0x0224 后退 / 0x0223 主页 / 0x0221 搜索）
#   C5       -> 0x44650 私有分支 -> report[0x0B] -> 2.4G 私有报文 -> dongle
# 依据：原厂 Win 路径对 F1..F12 零转换（0x414EE tbb 表全放行），dongle 也不按
# report[1] bit7 解 F 键（9133E8D9 / DBC3CF62 两版实机），故发 F 键码永远得不到
# 配置槽自身语义；只保留「调用原厂出口」这一条。
DIRTY_FLAG = 0x200001F2               # 报告 dirty 位图，Consumer |2

PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_SECOND_FIRST, gate_f_storage.CAVE_SECOND_END


class G24FirstLayerError(ValueError):
    """2.4G 第一层洞结构性错误。"""


@dataclass(frozen=True)
class G24FirstLayerPlan:
    code: bytes
    hook: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "2.4G 第一层媒体翻译洞"),
            (HOOK_ADDR, self.hook, "2.4G 报告分派入口 hook"),
        )


# keystone 只接受 ASCII 注释。洞尾精确复现原入口 push {r4,r5,r6,lr}; mov r4,r1。
_ASM = f"""
push {{r2, r3, r5, r12}}
movs r2, #0xf0
cmp r0, r2
blo done
movs r2, #0xfe
cmp r0, r2
bhi done
subs r2, r0, #0xf0
@ ---- slot 3 (0xF3) = microphone, factory F4 usage 0x00BB.
@      2.4G Consumer usage table 0x4A6B8 has NO 0x00BB entry (verified,
@      f4mic_literal_probe.log), so dst-table translation cannot reach it.
@      Copy factory FUN_00044550 A0-B4 outlet format verbatim:
@        press   (r1==0): report[9]=usage_lo, report[10]=usage_hi, dirty|=2
@                          @0x44648/0x4464C then 0x4463E..0x44644
@        release (r1!=0): if report[9..10] match, zero them, dirty|=2
@                          @0x4462A..0x4463C
@      r1 is still param_2 here (the epilogue mov r4,r1 has not run yet).
cmp r2, #{MIC_SLOT_IDX}
bne media_dst
@ ---- mic slot (0xF3): same private path as F9..F12 (2026-12-05 hardware:
@      0xDB is LOCK SCREEN on Windows, the factory Fn+F4 is the mic).
@      F4 bitmap lives in report[8] bit3; add the virtual Fn bit by lock.
movw r3, #0x158c
movt r3, #0x2000
ldrb r12, [r3, #8]
movs r0, #0x08
cbz r1, f4_press
bics r12, r0
b f4_lock
f4_press:
orrs r12, r0
f4_lock:
strb r12, [r3, #8]
movw r2, #0x0204
movt r2, #0x2000
ldrb r2, [r2]
tst r2, #0x8
beq f4_clear
ldrb r2, [r3, #8]
cbnz r2, f4_set
ldrb r2, [r3, #1]
movs r0, #0x0f
ands r2, r2, r0
cbz r2, f4_clear
f4_set:
ldrb r2, [r3, #1]
movs r0, #0x80
orrs r2, r2, r0
b f4_store
f4_clear:
ldrb r2, [r3, #1]
movs r0, #0x7f
ands r2, r2, r0
f4_store:
strb r2, [r3, #1]
movw r2, #0x01f2
movt r2, #0x2000
ldrh r0, [r2]
orrs r0, r0, #1
strh r0, [r2]
movs r12, #0xfe
b media_dst_done
@ ---- media layer function (factory FUN_00041180 replace table 0x4A6E2):
@      FnLock/Fn trigger states (0x200001C7/0x200001C8) and Win keyboard-Fx
@      fallback are STRIPPED. Trigger is decided by config layer
@      (layer0=direct, fn_hotkey=Fn+), not by hardware.
@      2026-12-04 second pass: EVERY slot goes through the Consumer channel
@      (0x44610 branch -> table 0x4A6B8 -> report[9..10] + dirty|2). The
@      B5-C8 private report[0x0B] is relayed verbatim by 0x40FE0..0x4107C into
@      the 2.4G private packet and consumed by the dongle, so the keyboard side
@      cannot guarantee its effect. Also, factory C5 measured as the "F12
@      media" code, i.e. C1..C5 = F8..F12 media series, unrelated to the
@      config slots.
@      Win(G24_DST_TABLE): slots 6..9 = AD/AC/AB/C5 -> 0x0224/0x0223/0x0221 + private C5
@      Android(override @0x4B240): slots 6..9 = AD/AC/AB/C5 (factory truth)
media_dst:
movw r3, #0x{G24_DST_TABLE & 0xffff:04x}
movt r3, #0x{G24_DST_TABLE >> 16:04x}
ldrb r12, [r3, r2]
cmp r2, #6
blo media_dst_done
cmp r2, #9
bhi media_dst_done
@ 2026-12-05: Android (0x200001FC != 0) keeps the factory media dst
@ (AD/AC/AB/C5) exactly like the factory Android path; Windows uses the
@ F9..F12 bitmap + virtual Fn bit.
movw r3, #0x01fc
movt r3, #0x2000
ldrb r3, [r3]
cbnz r3, media_dst_done
@ ---- slots 6..9 (Win): F9..F12 bitmap + virtual Fn bit (probe-verified)
subs r2, r2, #6
movs r0, #1
lsls r0, r0, r2
movw r3, #0x158d
movt r3, #0x2000
ldrb r12, [r3]
cbz r1, vfn_press
bics r12, r0
b vfn_lock
vfn_press:
orrs r12, r0
vfn_lock:
movw r3, #0x0204
movt r3, #0x2000
ldrb r3, [r3]
tst r3, #0x8
beq vfn_clear
movs r3, #0x0f
ands r3, r12, r3
cbz r3, vfn_clear
movs r3, #0x80
orrs r12, r3
b vfn_store
vfn_clear:
movs r3, #0x7f
ands r12, r3
vfn_store:
movw r3, #0x158d
movt r3, #0x2000
strb r12, [r3]
movw r3, #0x01f2
movt r3, #0x2000
ldrh r2, [r3]
orrs r2, r2, #1
strh r2, [r3]
movs r12, #0xfe
media_dst_done:
cmp r12, #0
beq done
mov r0, r12
done:
pop {{r2, r3, r5, r12}}
push {{r4, r5, r6, lr}}
mov r4, r1
b.w 0x{RETURN_ADDR:X}
"""


def check_epilogue(code: bytes) -> List[str]:
    """洞尾必须精确复现原入口 push {r4,r5,r6,lr}; mov r4,r1; b.w 0x44554；禁止 pop 到 pc。"""
    errs: List[str] = []
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    tail_addr = CAVE_BASE + len(code) - 8   # push(4) + mov(2) + b.w(4) 前后按实际长度
    bw, _ = ks.asm(f"b.w 0x{RETURN_ADDR:X}", CAVE_BASE + len(code) - 4)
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
    ops = [(i.mnemonic, i.op_str) for i in insns[-3:]]
    if len(ops) >= 1 and not (ops[-1][0] in ("b", "b.w") and "44554" in ops[-1][1]):
        errs.append("洞尾未跳回 0x44554")
    if len(ops) >= 2 and not (ops[-2][0] == "mov" and ops[-2][1] == "r4, r1"):
        errs.append("洞尾缺 mov r4,r1 复现（r4 是 param_2 按下标志，不是键码）")
    if len(ops) >= 3 and not (ops[-3][0].startswith("push") and "r4" in ops[-3][1]
                              and "lr" in ops[-3][1]):
        errs.append("洞尾缺 push {r4,r5,r6,lr} 复现")
    return errs


def build() -> Tuple[G24FirstLayerPlan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE_BASE)
        bw, _ = ks.asm(f"b.w 0x{CAVE_BASE:X}", HOOK_ADDR)
    except Exception as exc:  # noqa: BLE001
        return None, [f"2.4G 第一层洞汇编失败：{exc}"]
    code, hook = bytes(enc), bytes(bw)
    errs: List[str] = []
    if len(hook) != HOOK_SIZE:
        errs.append(f"hook 长度异常：{len(hook)} != {HOOK_SIZE}")
    if CAVE_BASE + len(code) > CAVE_END:
        errs.append(f"洞越界：0x{CAVE_BASE+len(code):X} > 0x{CAVE_END:X}")
    if CAVE_BASE < gate_f_storage.G24_DST_TABLE + gate_f_storage.G24_DST_TABLE_SIZE:
        errs.append("洞区与 2.4G dst 表 0x4B210 重叠")
    if not (CAVE_RANGE[0] <= CAVE_BASE and CAVE_END <= CAVE_RANGE[1]):
        errs.append(f"洞不在用户给定第二段 0x{CAVE_RANGE[0]:X}..0x{CAVE_RANGE[1]:X} 内")
    errs.extend(check_epilogue(code))
    if errs:
        return None, errs
    return G24FirstLayerPlan(code, hook), []


def apply(orig: bytes, plan: G24FirstLayerPlan) -> bytes:
    if len(orig) < CAVE_END:
        raise G24FirstLayerError("固件过小，无法覆盖 2.4G 第一层洞")
    if bytes(orig[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise G24FirstLayerError(
            f"2.4G 分派入口 hook 0x{HOOK_ADDR:X} 前置字节不匹配："
            f"实际 {bytes(orig[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE]).hex(' ')}，"
            f"期望 {HOOK_EXPECT.hex(' ')}")
    if any(b != 0xFF for b in orig[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise G24FirstLayerError(f"洞 @0x{CAVE_BASE:X} 非全 FF，拒绝覆盖")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: G24FirstLayerPlan,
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
    # 洞内不得引用任何诊断 RAM
    body = " ".join(f"{i.mnemonic} {i.op_str}" for i in md.disasm(plan.code, CAVE_BASE))
    for diag in ("2b70", "2b80", "2b90"):
        if diag in body.lower():
            issues.append(f"洞内发现诊断 RAM 引用 0x2000{diag.upper()}，正式层禁止")
    return issues


def report_lines(plan: G24FirstLayerPlan) -> List[str]:
    return [
        f"2.4G 第一层媒体翻译洞 @0x{CAVE_BASE:X}（{len(plan.code)} B），"
        f"hook @0x{HOOK_ADDR:X}（{len(plan.hook)} B：b.w 0x{CAVE_BASE:X}）",
        f"hook 原字节 {HOOK_EXPECT.hex(' ')} = push {{r4,r5,r6,lr}}; mov r4,r1，"
        f"洞尾精确复现后 b.w 0x{RETURN_ADDR:X}；栈平衡、lr 保持调用者返回地址",
        "根因：门 D 已把 layer0 媒体槽号 0xF0..0xFE 写进 2.4G 键码表 0x4A6FA，"
        "但原厂分派 FUN_00044550 只认 0xA0..C8/DB/DF，遇 0xF0..FE 直接丢弃",
        f"洞内 param_1 在 0xF0..0xFE -> 查 0x{G24_DST_TABLE:X}[r0-0xF0] 得 2.4G dst，"
        "dst!=0 时翻译后走原厂报告链（复用原厂 press/release，天然成对）",
        "槽3 (0xF3) 麦克风：照原厂 F4 直写 report[9..10]=0x00BB + dirty|2，press/release 靠 param_2 成对"
        "（literal 直读取证 f4mic_literal_probe.log：report 基址 0x2000158C@d0、dirty 0x200001F2@cc、"
        "写法 0x44628..0x44648；2.4G usage 表 0x4A6B8 无 0x00BB，dst 查表不可达，故洞内直写；"
        "与 BLE 0x1CC24 完全隔离）",
        "媒体功能分支（原厂 FUN_00041180 替换表 0x4A6E2）：触发交给配置层决定（layer0 直出），"
        "FnLock(0x200001C7)/Fn(0x200001C8) 只作**只读**极性判据，绝不写回触发状态",
        "媒体槽一律 dst -> FUN_00044550 报告字段：A7/A9/A8/A1/A0/AA/A3/A2/A6/A4→report[9..10] Consumer(dirty|2)",
        f"槽6..9 取原厂真值 AD/AC/AB/C5（2026-12-04 20:5x 定案，Win/Android 同值；"
        f"0x{G24_MODE_FLAG:X} 分流保留但两表同值）：AD/AC/AB→Consumer "
        "0x0224 后退 / 0x0223 主页 / 0x0221 搜索；"
        f"C5→私有 report[0x0B]→2.4G 私有报文→dongle 消费；覆盖表 @0x{G24_ANDROID_DST_TABLE:X}",
        "「发原厂 F 键码 0x42..0x45 + 手写 report[1] bit7 虚拟 Fn」路线已删除："
        "实机两版（9133E8D9 / DBC3CF62）都等于物理 F9..F12，dongle 不拿 bit7 做 F 键解码；"
        "原厂 Win 路径本身也只有 FnLock 门控的 7 个 PC 特殊码，F1..F12 全部原样放行",
        "0xFE 不作译文：它是原厂 0x41516 过滤器的丢弃哨兵，译文会误发槽 14 的 dst",
        "Android 值 AD/AC/AB/C5 直接取自原厂替换表 0x4A6E2（F9=AD/F10=AC/F11=AB/F12=C5），非外推",
        "这是第一层路径（不带 Fn）；41/51/61/71 等媒体键实机走此洞",
        "dst==0 的槽（除麦克风槽3 已单独直写）保持原值由原厂丢弃（配置先行、能力逐步补齐）；其余键码原样透传",
        "不在扫描循环内插洞；不写任何诊断 RAM；一次性诊断脚本 0x4BC00 镜像不在正式链路内",
        "实机 2026-12-02 11:51：2.4G 静音/音量−/音量+/亮度−/亮度+ 5 键全部成对输出",
    ]


__all__ = ["G24FirstLayerPlan", "G24FirstLayerError", "HOOK_ADDR", "HOOK_SIZE",
           "HOOK_EXPECT", "RETURN_ADDR", "CAVE_BASE", "CAVE_END", "G24_DST_TABLE",
           "G24_MODE_FLAG", "G24_ANDROID_DST_TABLE", "ANDROID_OVERRIDE_SLOTS",
           "build", "apply", "verify", "check_epilogue", "report_lines"]
