"""BLE 自定义媒体专用 ID 早期翻译洞（正式层，2026-12-02 根因修复）。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。

== 为什么要新建这个洞（取代 0x1EB28 与 0x23788）==
旧实现把自定义媒体槽号 0xF0..0xFE 直接写进 BLE 键码表 0x2CBF0，与原厂
Fn+F1..F5 的媒体目标值（0xF1..0xF5，来自替换表 0x2CC78）落在同一数值空间。
旧 0x1EB28 洞在媒体出口对 0xF0..0xFE 一律查 dst 表翻译，于是原厂 Fn+F1 的
0xF1 被误翻译成 dst[1]=0xF2 → 音量−；同时 0x23788 边沿洞把 FE 写成翻译后的
dst，而 0x1EB18/0x1EB1C 用 FE 与 0x200020F5（仍是原始槽号）比较，两值不等
导致每帧重写 FC → 按住媒体键成对连发。

用户 2026-12-02 16:49 定案：自定义媒体在 BLE 键码表里改用**专用 ID 0xB0..0xBE**
（配置槽号 0xF0+n 落表时减 0x40），并在扫描写键值处立即翻译成 dst。
2026-12-04 实机根因修复：扫描循环里存在两条同构写 F5 路径，必须同时 hook
0x1E602 与 0x1E700；旧实现只覆盖后段 0x1E700，前段 0x1E602 把专用 ID 原样
写入 0x200020F5，导致 FC=0、媒体洞发空报告。

== 机制（为什么连发与误伤一起消失）==
取证（logs/gateF/_probe_b0_code_space.log / _probe_1e700_exact.log）确认：

1. BLE 键码表 0x2CBF0 中 0xB0..0xBE 全部空闲；替换表 0x2CC78 的 src 只有
   0x3A..0x45 / 0xD0 / 0xD1 / 0xD3，扫描路径 Fn 判定白名单 0x3A..0x45 /
   0xE0..0xE7 —— 专用 ID 不会被原厂改写、吞掉或误判为 Fn。
2. 原厂 0x1E6FC `ldr r1,=0x2CBF0` → 0x1E6FE `ldrb r0,[r1,r0]` 读出 key_id，
   0x1E700 `ldr r1,=0x200020F5`，0x1E702 `strb r0,[r1]` 写当前键值。
3. 本洞 hook 0x1E700（4 B `69 49 08 70`）：r0 是刚读出的 key_id，
   若 0xB0<=r0<=0xBE，查 0x2E600[r0-0xB0] 得 dst，dst!=0 时 r0=dst；
   随后精确复现 `ldr r1,=0x200020F5; strb r0,[r1]`，返回 0x1E704。
4. 翻译后 0x200020F5 里就是**原厂 dst（0xF1..0xF8）**，与原厂 Fn+F1 经
   0x2CC78 替换后的值完全同构。后续 0x1EAFE 高 nibble 判据、0x1EB28 写 FC、
   0x23BBC 的 FC→FE 拷贝、0x2376C 的 memcmp 影子比较**全部走原厂链**：
     - 原厂 Fn+F1 的 0xF1 不在 0xB0..0xBE → 洞不干预，原语义完整保留；
     - FC/FE 由原厂同步，影子天然一致 → 按住不重发，边沿洞无需存在。

== dst==0 的槽 ==
保持 r0=0xB0+n 原样写入 0x200020F5。0xB0+n 高 nibble 非 F0/D0、也不在
0x1EBD4 的普通键白名单（0x3A..0x45 / 0xE0..0xE7），原厂会自然丢弃 →
该槽不输出，符合「配置先行、能力逐步补齐」。

== 2026-12-04 双路径修复（实机取证） ==
J-Link 监视 logs/gateF/watch_media_fc_live.log 证明前段路径也在写 F5：
- 路径1：0x1E5FE `add.w r0,r7,r5,lsl #3` → 0x1E600 `ldrb r0,[r1,r0]` →
  0x1E602 `ldr r1,=F5` → 0x1E604 `strb r0,[r1]` → 返回 0x1E606；
- 路径2：0x1E6F8 `add.w r0,r7,r5,lsl #3` → 0x1E6FE `ldrb r0,[r1,r0]` →
  0x1E700 `ldr r1,=F5` → 0x1E702 `strb r0,[r1]` → 返回 0x1E704。
两条路径索引公式相同、读同一张键码表。先试过直接 hook 0x1E602（洞
@0x2EB40，返回 0x1E606），静态反汇编正确、单测全过，但实机刷入后 BLE
不复联；刷回上一版立刻复联（restore_prev_ble.log 用户确认）。因此
**禁止再 hook 0x1E602**。第二次尝试 hook 0x1EB08（FC 写入前高 nibble 判定）也不行：路径1 在
0x1E7FA `bne 0x1E8D8` 进入 0x1E8D8 块后，专用 ID B9 被块内 3A..E7
检查提前分流，根本到不了 0x1EB08；实机 F5 仍为 B9、FC=0。
最终方案 hook 0x1E8D8 **块入口**（4 字节对齐）：
- 0x1E8D8 `ldr r0,=0x200020F5`（字面量 @0x1ECCC = f5 20 00 20）；
- 0x1E8DA `ldrb r0,[r0]`；0x1E8DC `cmp r0,#0x3a`；
- hook @0x1E8D8（4B `fc 48 00 78`）→ 洞 @0x2EB40，洞内读 F5、
  只翻译 0xB0..0xBE、写回 F5，并用翻译后的值复现 `ldrb r0,[r0]`，
  返回 0x1E8DC。这样 0x1E8DC 起所有原厂检查看到的都是 dst。
0x1E700 的早期翻译洞继续保留：命中的键到这里已是 dst，块入口洞不干预；
漏掉的路径1 专用 ID 在这里被翻译。原厂 Fn 的 F1..F5 不在 B0..BE
区间，不受影响。dst==0 保持专用 ID 原样，由原厂检查自然丢弃。

== 2026-12-04 第三处写点（静态反汇编定位，用户指定“重定位第三处写点”） ==
实机 F5 时而是原始专用 ID 0xB6..0xB9、FC 恒 0，两个洞字节正确却仍漏网。
静态反编译 WK8855_88.bin 发现第三条同构写 F5 路径（literal @0x1F14C）：
- 0x1ED4C `add.w r0,r7,r5,lsl #3`（与前两条同 idx 公式）；
- 0x1ED50 `ldr r1,=0x2CBF0`（literal @0x1F148，同一张键码表）；
- 0x1ED52 `ldrb r0,[r1,r0]`（r0=key_id，洞入口同洞1）；
- 0x1ED54 `ldr r1,=0x200020F5`；0x1ED56 `strb r0,[r1]`（原样写入，未翻译）。
这段是扫描后段独立的 16x8 pass，写完后 0x1EDBE -> 0x1EFCC 报告组装，
**不经过 0x1E8D8 块入口洞**，是专用 ID 漏网的最后一条路径。
方案：hook 0x1ED54（4B `fd 49 08 70`，4 字节对齐）→ 洞 @0x2EB80（52B 内），
入口 r0=key_id 复用洞1查表翻译，洞尾 movw/movt 复现 ldr r1,=F5; strb r0,[r1]
（绝对地址避开 pc 相对寻址失效），返回 0x1ED58 的 mov r0,r1。
0x1ED52/0x1ED56 保持原厂字节被 hook 覆盖，洞体 @0x2EB80 位于 0x2EB80..0x2EC00
128B 全 FF 区，不与洞2(末 0x2EB74)/媒体洞(0x2EC00) 重叠。

== 架构边界 ==
- 兜底洞只对 0x200020F5 中的 0xB0..0xBE 做查表翻译，不读扫描硬件、
  不采 Fn、不碰门 E 配置表 0x2E100、不写诊断 RAM；
- 0x1E600/0x1E602/0x1E604 必须保持原厂字节，已由单测与静态校验钉死；
- 门 F 第二层洞 @0x1ECC8 在帧末之后直接写 FC，不经过 0x1EB08，互不干扰；
- 2.4G 侧保持原样（BLE 与 2.4G 完全隔离）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_f_storage

HOOK_ADDR = 0x1E700
HOOK_SIZE = 4
HOOK_EXPECT = bytes.fromhex("69 49 08 70")   # ldr r1,[pc,#0x1a4]; strb r0,[r1]
RETURN_ADDR = 0x1E704

# 2026-12-04 根因修复：扫描循环里有两条写 F5 的路径，索引公式完全相同
# (idx = r7 + r5*8)，读同一张键码表 0x2CBF0 后写 F5：
#   路径1（前段 pass）：0x1E600 ldrb r0,[r1,r0] -> 0x1E602 ldr r1,=F5 -> 0x1E604 strb r0,[r1]
#   路径2（后段 pass）：0x1E6FE ldrb r0,[r1,r0] -> 0x1E700 ldr r1,=F5 -> 0x1E702 strb r0,[r1]
# 旧实现只 hook 了路径2（0x1E700），路径1 把专用 ID 0xB6..0xBE 原样写 F5；实机
# J-Link 监视（logs/gateF/watch_media_fc_live.log）按 41/51/61/71 时 F5=B6/B7/B8/B9、
# FC=0，证明实际生效的是无洞路径1，专用 ID 从未被翻译成 dst，媒体洞读 FC=0 走
# release 发 usage=0 空报告（hid_codes.csv 全 10 00 00）。
# 直接 hook 0x1E602 虽静态正确但实机导致 BLE 不复联；hook 0x1EB08 又被
# 0x1E8D8 块内前置检查跳过。最终 hook 0x1E8D8 块入口（4 字节对齐），
# 在任何 3A..E7/F0 段检查之前翻译 F5。0x1E600..0x1E605 原字节必须保持不动。
HOOK2_ADDR = 0x1E8D8                          # ldr r0,=F5; ldrb r0,[r0]（4 字节对齐）
HOOK2_SIZE = 4
HOOK2_EXPECT = bytes.fromhex("fc 48 00 78")   # ldr r0,[pc,#0x3f0]; ldrb r0,[r0]
RETURN2_ADDR = 0x1E8DC                        # 洞复现值后返回到下一条 cmp r0,#0x3a
CAVE2_BASE = 0x2EE60            # 2026-12-05 moved from 0x2EB40 (needs room for suppression)
CAVE2_END = 0x2EF00

# 2026-12-04 第三处写点（静态反汇编取证，用户指定“重定位第三处写点”路线）：
# 扫描后段还存在一条独立的 16x8 矩阵 pass，其密钥写入与本模块前面 hook 的两条
# 完全同构，却绕过两个洞。实测 F5 时而是原始专用 ID 0xB6..0xB9、FC 恒 0，
# 根因即这第三条路径把专用 ID 原样写回 F5：
#   0x1ED4C add.w r0,r7,r5,lsl #3              (idx = r7 + r5*8，与前两条同公式)
#   0x1ED50 ldr r1,=0x2CBF0                    (literal @0x1F148，同一张键码表)
#   0x1ED52 ldrb r0,[r1,r0]                    (r0 = key_id，洞入口语义同洞1)
#   0x1ED54 ldr r1,=0x200020F5                 (literal @0x1F14C)
#   0x1ED56 strb r0,[r1]                       (F5 = key_id，未翻译)
# 这段写完后走 0x1EDBE -> 0x1EFCC 报告组装，不经过 0x1E8D8 块入口洞，故 B6 漏网。
# hook 0x1ED54（4B `fd 49 08 70`，4 字节对齐，入口 r0=key_id），复用洞1的
# 0xB0..0xBE 查表翻译逻辑，洞尾 movw/movt 复现 ldr r1,=F5; strb r0,[r1]，返回
# 0x1ED58。洞体放 0x2EB80（0x2EB80..0x2EC00 128B 全 FF，不与洞2/媒体洞重叠）。
HOOK3_ADDR = 0x1ED54
HOOK3_SIZE = 4
HOOK3_EXPECT = bytes.fromhex("fd 49 08 70")   # ldr r1,[pc,#0x3f4]; strb r0,[r1]
RETURN3_ADDR = 0x1ED58
CAVE3_BASE = 0x2EB80
CAVE3_END = 0x2EC00                            # 上界=媒体洞起点，洞体必须 < 0x2EC00

CAVE_BASE = 0x2EE00            # 2026-12-05 moved from 0x2EB00 (needs room for Fn suppression)
SUPPRESS_TABLE = 0x2E700      # 256 B keycode table: 1 = suppress under Fn
SUPPRESS_SIZE = 256
CAVE_END = 0x2F000                            # 第一段 BLE 区（2026-12-03 从 0x4BD00 迁入）

KEY_VALUE_RAM = 0x200020F5                   # 原厂当前键值 RAM（strb r0,[r1] 目标）
BLE_DST_TABLE = gate_f_storage.BLE_DST_TABLE  # 0x2E600，索引 = 专用 ID - 0xB0 = slot

SPECIAL_ID_MIN = 0xB0
SPECIAL_ID_MAX = 0xBE
SPECIAL_ID_OFFSET = 0xB0                     # 配置槽号 0xF0+n -> 专用 ID 0xB0+n（减 0x40）

PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_FIRST_FIRST, gate_f_storage.CAVE_FIRST_END


class BleEarlyMapError(ValueError):
    """BLE 专用 ID 早期翻译洞结构性错误。"""


@dataclass(frozen=True)
class BleEarlyMapPlan:
    code: bytes
    hook: bytes
    code2: bytes = b""
    hook2: bytes = b""
    code3: bytes = b""
    hook3: bytes = b""
    mask: bytes = b""

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        regions = (
            (CAVE_BASE, self.code, "BLE 专用 ID 早期翻译洞(路径2 @0x1E700)"),
            (HOOK_ADDR, self.hook, "BLE 键值写入点 hook(路径2)"),
        )
        if self.code2 and self.hook2:
            regions += (
                (CAVE2_BASE, self.code2, "BLE 专用 ID 0x1E8D8 块入口兜底翻译洞"),
                (HOOK2_ADDR, self.hook2, "BLE F0/3A 检查块入口 hook(兜底)"),
            )
        if self.code3 and self.hook3:
            regions += (
                (CAVE3_BASE, self.code3, "BLE 专用 ID 第三处写点 0x1ED54 翻译洞"),
                (HOOK3_ADDR, self.hook3, "BLE 第三处写点 hook(独立扫描 pass)"),
            )
        if self.mask:
            regions += ((SUPPRESS_TABLE, self.mask, "Fn 未定义第二层抑制表"),)
        return regions


# keystone 只接受 ASCII 注释。
# 入口 r0 = 从 0x2CBF0[key_index] 读出的 key_id；洞内翻译后写回 0x200020F5。
# 洞尾精确复现 0x1E700/0x1E702 两条指令，返回 0x1E704（原指令保留，pc 相对安全）。
_ASM = f"""
push {{r2, r3}}
movs r2, #0xb0
cmp r0, r2
blo bem_done
movs r2, #0xbe
cmp r0, r2
bhi bem_done
subs r2, r0, #0xb0
movw r3, #0x{BLE_DST_TABLE & 0xffff:04x}
movt r3, #0x{BLE_DST_TABLE >> 16:04x}
ldrb r2, [r3, r2]
cmp r2, #0
beq bem_done
mov r0, r2
bem_done:
bem_gate1:
movw r2, #0x2109
movt r2, #0x2000
ldrb r2, [r2]
cbz r2, bem_store
movw r2, #0x{SUPPRESS_TABLE & 0xffff:04x}
movt r2, #0x{SUPPRESS_TABLE >> 16:04x}
add r2, r2, r0
ldrb r2, [r2]
cbz r2, bem_store
movs r0, #0
bem_store:
movw r1, #0x{KEY_VALUE_RAM & 0xffff:04x}
movt r1, #0x{KEY_VALUE_RAM >> 16:04x}
strb r0, [r1]
pop {{r2, r3}}
b.w 0x{RETURN_ADDR:X}
"""

# 第三处写点洞：hook 0x1ED54 的 `ldr r1,=F5; strb r0,[r1]`。
# 入口 r0 = 0x1ED52 从键码表读出的 key_id（与洞1完全同构）。洞内翻译
# 0xB0..0xBE：查 0x2E600[id-0xB0] 得 dst，dst!=0 时替换 r0；dst==0 保持原值。
# 洞尾用 movw/movt 复现 `ldr r1,=F5; strb r0,[r1]`（绝对地址，避开 pc 相对
# 寻址：hook 后 literal @0x1F14C 相对洞位置失效），返回 0x1ED58 的 mov r0,r1。
# push/pop r2,r3；不调用 SoftDevice，无 8 字节栈对齐要求。
_ASM3 = f"""
push {{r2, r3}}
movs r2, #0xb0
cmp r0, r2
blo bem3_done
movs r2, #0xbe
cmp r0, r2
bhi bem3_done
subs r2, r0, #0xb0
movw r3, #0x{BLE_DST_TABLE & 0xffff:04x}
movt r3, #0x{BLE_DST_TABLE >> 16:04x}
ldrb r2, [r3, r2]
cmp r2, #0
beq bem3_done
mov r0, r2
bem3_done:
bem_gate3:
movw r2, #0x2109
movt r2, #0x2000
ldrb r2, [r2]
cbz r2, bem3_store
movw r2, #0x{SUPPRESS_TABLE & 0xffff:04x}
movt r2, #0x{SUPPRESS_TABLE >> 16:04x}
add r2, r2, r0
ldrb r2, [r2]
cbz r2, bem3_store
movs r0, #0
bem3_store:
movw r1, #0x{KEY_VALUE_RAM & 0xffff:04x}
movt r1, #0x{KEY_VALUE_RAM >> 16:04x}
strb r0, [r1]
pop {{r2, r3}}
b.w 0x{RETURN3_ADDR:X}
"""

# 兜底洞：hook 0x1E8D8 的 `ldr r0,=F5; ldrb r0,[r0]`。
# 洞内只翻译 0xB0..0xBE：查 0x2E600[id-0xB0] 得 dst，dst!=0 时写回 F5 并
# 替换 r0；dst==0 保持专用 ID 原样。洞尾直接返回 0x1E8DC 的 cmp，
# 后续 3A..E7/F0 段检查看到的都是翻译后的值。
# push/pop r1,r2,r3，不改其他寄存器；不调用 SoftDevice，无 8 字节栈对齐要求。
_ASM2 = f"""
push {{r1, r2, r3}}
movw r1, #0x{KEY_VALUE_RAM & 0xffff:04x}
movt r1, #0x{KEY_VALUE_RAM >> 16:04x}
ldrb r0, [r1]
movs r2, #0xb0
cmp r0, r2
blo bem2_done
movs r2, #0xbe
cmp r0, r2
bhi bem2_done
subs r2, r0, #0xb0
movw r3, #0x{BLE_DST_TABLE & 0xffff:04x}
movt r3, #0x{BLE_DST_TABLE >> 16:04x}
ldrb r2, [r3, r2]
cmp r2, #0
beq bem2_done
mov r0, r2
strb r0, [r1]
bem2_done:
@ Fn + suppressed code -> neutralise (2026-12-05, third scan path)
movw r2, #0x2109
movt r2, #0x2000
ldrb r2, [r2]
cbz r2, bem2_skip
movw r2, #0x{SUPPRESS_TABLE & 0xffff:04x}
movt r2, #0x{SUPPRESS_TABLE >> 16:04x}
ldrb r2, [r2, r0]
cbz r2, bem2_skip
movs r0, #0
strb r0, [r1]
bem2_skip:
pop {{r1, r2, r3}}
b.w 0x{RETURN2_ADDR:X}
"""


def check_epilogue(code: bytes) -> List[str]:
    """洞尾必须精确复现 movw/movt r1=0x200020F5; strb r0,[r1]; b.w 0x1E704。"""
    errs: List[str] = []
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    bw, _ = ks.asm(f"b.w 0x{RETURN_ADDR:X}", CAVE_BASE + len(code) - 4)
    if not code.endswith(bytes(bw)):
        errs.append(f"洞尾缺少 b.w 0x{RETURN_ADDR:X}")
    # 洞尾 8 B = strb r0,[r1](2) + pop{r2,r3}(2) + b.w(4)
    strb, _ = ks.asm("strb r0, [r1]", CAVE_BASE + len(code) - 8)
    if bytes(code[len(code) - 8:len(code) - 6]) != bytes(strb):
        errs.append("洞尾缺少 strb r0,[r1] 原语义复现")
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


def check_epilogue2(code: bytes) -> List[str]:
    """兜底洞尾必须是 pop {r1,r2,r3}; b.w 0x1E8DC。"""
    errs: List[str] = []
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    bw, _ = ks.asm(f"b.w 0x{RETURN2_ADDR:X}", CAVE2_BASE + len(code) - 4)
    if not code.endswith(bytes(bw)):
        errs.append(f"兜底洞尾缺少 b.w 0x{RETURN2_ADDR:X}")
    pop, _ = ks.asm("pop {r1, r2, r3}", CAVE2_BASE + len(code) - 6)
    if bytes(code[len(code) - 6:len(code) - 4]) != bytes(pop):
        errs.append("兜底洞尾缺少 pop {r1,r2,r3}")
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    except ImportError:
        return errs
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    for ins in md.disasm(code, CAVE2_BASE):
        if ins.mnemonic.startswith("pop") and "pc" in ins.op_str:
            errs.append(f"兜底洞内 0x{ins.address:X} pop 到 pc，禁止")
            break
    return errs


def check_epilogue3(code: bytes) -> List[str]:
    """第三处写点洞尾必须 movw/movt r1=0x200020F5; strb r0,[r1]; b.w 0x1ED58。"""
    errs: List[str] = []
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    bw, _ = ks.asm(f"b.w 0x{RETURN3_ADDR:X}", CAVE3_BASE + len(code) - 4)
    if not code.endswith(bytes(bw)):
        errs.append(f"第三处写点洞尾缺少 b.w 0x{RETURN3_ADDR:X}")
    # 洞尾 8 B = strb r0,[r1](2) + pop{r2,r3}(2) + b.w(4)
    strb, _ = ks.asm("strb r0, [r1]", CAVE3_BASE + len(code) - 8)
    if bytes(code[len(code) - 8:len(code) - 6]) != bytes(strb):
        errs.append("第三处写点洞尾缺少 strb r0,[r1] 原语义复现")
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    except ImportError:
        return errs
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    for ins in md.disasm(code, CAVE3_BASE):
        if ins.mnemonic.startswith("pop") and "pc" in ins.op_str:
            errs.append(f"第三处写点洞内 0x{ins.address:X} pop 到 pc，禁止")
            break
    return errs


def build(mask: bytes = b"") -> Tuple[BleEarlyMapPlan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE_BASE)
        bw, _ = ks.asm(f"b.w 0x{CAVE_BASE:X}", HOOK_ADDR)
        enc2, _ = ks.asm(_ASM2, CAVE2_BASE)
        bw2, _ = ks.asm(f"b.w 0x{CAVE2_BASE:X}", HOOK2_ADDR)
        enc3, _ = ks.asm(_ASM3, CAVE3_BASE)
        bw3, _ = ks.asm(f"b.w 0x{CAVE3_BASE:X}", HOOK3_ADDR)
    except Exception as exc:  # noqa: BLE001
        return None, [f"BLE 专用 ID 早期翻译洞汇编失败：{exc}"]
    code, hook = bytes(enc), bytes(bw)
    code2, hook2 = bytes(enc2), bytes(bw2)
    code3, hook3 = bytes(enc3), bytes(bw3)
    errs: List[str] = []
    if len(hook) != HOOK_SIZE:
        errs.append(f"hook 长度异常：{len(hook)} != {HOOK_SIZE}")
    if len(hook2) != HOOK2_SIZE:
        errs.append(f"路径1 hook 长度异常：{len(hook2)} != {HOOK2_SIZE}")
    if len(hook3) != HOOK3_SIZE:
        errs.append(f"第三处 hook 长度异常：{len(hook3)} != {HOOK3_SIZE}")
    if CAVE_BASE + len(code) > CAVE_END:
        errs.append(f"洞越界：0x{CAVE_BASE+len(code):X} > 0x{CAVE_END:X}")
    if CAVE2_BASE + len(code2) > CAVE2_END:
        errs.append(f"路径1洞越界：0x{CAVE2_BASE+len(code2):X} > 0x{CAVE2_END:X}")
    if CAVE3_BASE + len(code3) > CAVE3_END:
        errs.append(f"第三处洞越界：0x{CAVE3_BASE+len(code3):X} > 0x{CAVE3_END:X}")
    if CAVE_BASE < CAVE2_BASE and CAVE2_BASE < CAVE_BASE + len(code):
        errs.append("路径1洞与路径2洞重叠")
    if CAVE2_BASE < CAVE3_BASE and CAVE3_BASE < CAVE2_BASE + len(code2):
        errs.append("第三处洞与路径1洞重叠")
    if CAVE_BASE < gate_f_storage.BLE_HOTKEY_CAVE + 0x200:
        errs.append("洞区与第一段 BLE 热键洞 0x2E800 区重叠")
    if not (CAVE_RANGE[0] <= CAVE_BASE and CAVE_END <= CAVE_RANGE[1]):
        errs.append(f"洞不在用户给定第一段 0x{CAVE_RANGE[0]:X}..0x{CAVE_RANGE[1]:X} 内")
    errs.extend(check_epilogue(code))
    errs.extend(check_epilogue2(code2))
    errs.extend(check_epilogue3(code3))
    if errs:
        return None, errs
    return BleEarlyMapPlan(code, hook, code2, hook2, code3, hook3, bytes(mask)), []


def apply(orig: bytes, plan: BleEarlyMapPlan) -> bytes:
    if len(orig) < CAVE_END:
        raise BleEarlyMapError("固件过小，无法覆盖 BLE 专用 ID 早期翻译洞")
    if bytes(orig[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise BleEarlyMapError(
            f"BLE 键值写入点 hook 0x{HOOK_ADDR:X} 前置字节不匹配："
            f"实际 {bytes(orig[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE]).hex(' ')}，"
            f"期望 {HOOK_EXPECT.hex(' ')}")
    if plan.code2 and plan.hook2:
        if bytes(orig[HOOK2_ADDR:HOOK2_ADDR+HOOK2_SIZE]) != HOOK2_EXPECT:
            raise BleEarlyMapError(
                f"BLE F5 高 nibble hook(兜底) 0x{HOOK2_ADDR:X} 前置字节不匹配："
                f"实际 {bytes(orig[HOOK2_ADDR:HOOK2_ADDR+HOOK2_SIZE]).hex(' ')}，"
                f"期望 {HOOK2_EXPECT.hex(' ')}")
        if any(b != 0xFF for b in orig[CAVE2_BASE:CAVE2_BASE + len(plan.code2)]):
            raise BleEarlyMapError(f"兜底洞 @0x{CAVE2_BASE:X} 非全 FF，拒绝覆盖")
    if plan.code3 and plan.hook3:
        if bytes(orig[HOOK3_ADDR:HOOK3_ADDR+HOOK3_SIZE]) != HOOK3_EXPECT:
            raise BleEarlyMapError(
                f"BLE 第三处写点 hook 0x{HOOK3_ADDR:X} 前置字节不匹配："
                f"实际 {bytes(orig[HOOK3_ADDR:HOOK3_ADDR+HOOK3_SIZE]).hex(' ')}，"
                f"期望 {HOOK3_EXPECT.hex(' ')}")
        if any(b != 0xFF for b in orig[CAVE3_BASE:CAVE3_BASE + len(plan.code3)]):
            raise BleEarlyMapError(f"第三处洞 @0x{CAVE3_BASE:X} 非全 FF，拒绝覆盖")
    if any(b != 0xFF for b in orig[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise BleEarlyMapError(f"洞 @0x{CAVE_BASE:X} 非全 FF，拒绝覆盖")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: BleEarlyMapPlan,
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
    if plan.code2 and plan.hook2:
        second = list(md.disasm(bytes(patched[HOOK2_ADDR:HOOK2_ADDR + 4]), HOOK2_ADDR))
        if not second or second[0].mnemonic not in ("b", "b.w") or \
                f"0x{CAVE2_BASE:x}" not in second[0].op_str.lower():
            issues.append(f"兜底 hook 回读异常（应为 b.w 0x{CAVE2_BASE:X}）")
    if plan.code3 and plan.hook3:
        third = list(md.disasm(bytes(patched[HOOK3_ADDR:HOOK3_ADDR + 4]), HOOK3_ADDR))
        if not third or third[0].mnemonic not in ("b", "b.w") or \
                f"0x{CAVE3_BASE:x}" not in third[0].op_str.lower():
            issues.append(f"第三处 hook 回读异常（应为 b.w 0x{CAVE3_BASE:X}）")
    body = " ".join(f"{i.mnemonic} {i.op_str}" for i in md.disasm(plan.code, CAVE_BASE))
    body2 = " ".join(f"{i.mnemonic} {i.op_str}" for i in md.disasm(plan.code2, CAVE2_BASE))
    body3 = " ".join(f"{i.mnemonic} {i.op_str}" for i in md.disasm(plan.code3, CAVE3_BASE))
    for diag in ("2b70", "2b80", "2b90"):
        if diag in body.lower() or diag in body2.lower() or diag in body3.lower():
            issues.append(f"洞内发现诊断 RAM 引用 0x2000{diag.upper()}，正式层禁止")
    return issues


def report_lines(plan: BleEarlyMapPlan) -> List[str]:
    return [
        f"BLE 专用 ID 早期翻译洞 @0x{CAVE_BASE:X}（{len(plan.code)} B），"
        f"hook @0x{HOOK_ADDR:X}（{len(plan.hook)} B：b.w 0x{CAVE_BASE:X}）",
        f"hook 原字节 {HOOK_EXPECT.hex(' ')} = ldr r1,=0x200020F5; strb r0,[r1]，"
        f"洞尾精确复现后 b.w 0x{RETURN_ADDR:X}（原指令保留，pc 相对寻址不破坏）",
        f"2026-12-04 双路径补齐：0x1E8D8 块入口兜底洞 @0x{CAVE2_BASE:X}（{len(plan.code2)} B），"
        f"hook @0x{HOOK2_ADDR:X}（{len(plan.hook2)} B：b.w 0x{CAVE2_BASE:X}），"
        f"原字节 {HOOK2_EXPECT.hex(' ')} = ldr r0,=0x200020F5; ldrb r0,[r0]，"
        f"洞尾 b.w 0x{RETURN2_ADDR:X}；0x1E600..0x1E605 保持原厂字节，"
        "不再 hook 0x1E602（实机导致 BLE 不复联）；0x1EB08 兜底被 0x1E8D8 块内检查跳过",
        f"2026-12-04 第三处写点：扫描后段独立 16x8 pass 的 0x1ED54 同构写 F5 点，"
        f"hook @0x{HOOK3_ADDR:X}（{len(plan.hook3)} B：b.w 0x{CAVE3_BASE:X}）→ 洞 "
        f"@0x{CAVE3_BASE:X}（{len(plan.code3)} B），入口 r0=key_id 同洞1，"
        f"查表翻译后用 movw/movt 复现 ldr r1,=F5; strb r0,[r1]，返回 0x{RETURN3_ADDR:X}；"
        "该 pass 不经过 0x1E8D8 块入口洞，是专用 ID 0xB6..B9 漏网的最后一条路径",
        "根因：自定义媒体槽号 0xF0..0xFE 与原厂 Fn+F1..F5 目标值 0xF1..0xF5 "
        "同处 F0 段；旧 0x1EB28 出口洞无差别翻译，把原厂 Fn+F1 的 0xF1 误改成 "
        "dst[1]=0xF2（音量−），旧 0x23788 边沿洞又使 FE(dst) 与 0x200020F5(raw) "
        "不等而每帧重写 FC → 成对连发；另外扫描循环有两条写 F5 路径，旧实现只 "
        "hook 0x1E700，前段 0x1E602 把专用 ID 原样写 F5，实机表现为 FC=0、空报告",
        f"新口径：门 D 只把配置槽号减 0x40 落 BLE 键码表（0xB0+n）；"
        f"两条路径的洞都识别 0x{SPECIAL_ID_MIN:02X}..0x{SPECIAL_ID_MAX:02X}，"
        f"查 0x{BLE_DST_TABLE:X}[id-0xB0] 得 dst，写回 0x{KEY_VALUE_RAM:X}",
        "翻译后值与原厂 Fn+F1 经 0x2CC78 替换后的 0xF1..0xF8 同构，后续 "
        "0x1EAFE/0x1EB28/0x23BBC/0x2376C 全走原厂链：原厂 Fn 媒体完好、"
        "FC/FE 影子天然一致，连发无需边沿洞抑制",
        "dst==0 的槽保持 0xB0+n 原样写入，高 nibble 非 F0/D0 且不在普通键白名单，"
        "原厂自然丢弃（配置先行、能力逐步补齐）",
        "不在扫描循环内采 Fn、不读扫描硬件、不碰门 E 配置表、不写诊断 RAM；"
        "只对刚从键码表读出的键值做查表翻译",
    ]


__all__ = ["BleEarlyMapPlan", "BleEarlyMapError", "HOOK_ADDR", "HOOK_SIZE",
           "HOOK_EXPECT", "RETURN_ADDR", "CAVE_BASE", "CAVE_END",
           "HOOK2_ADDR", "HOOK2_SIZE", "HOOK2_EXPECT", "RETURN2_ADDR",
           "CAVE2_BASE", "CAVE2_END", "KEY_VALUE_RAM",
           "HOOK3_ADDR", "HOOK3_SIZE", "HOOK3_EXPECT", "RETURN3_ADDR",
           "CAVE3_BASE", "CAVE3_END",
           "BLE_DST_TABLE", "SPECIAL_ID_MIN", "SPECIAL_ID_MAX", "SPECIAL_ID_OFFSET",
           "build", "apply", "verify", "check_epilogue", "check_epilogue2",
           "check_epilogue3", "report_lines"]
