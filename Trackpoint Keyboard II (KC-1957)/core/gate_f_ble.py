"""门 F 第二层行为层（BLE 单侧）—— 扫描完成后改写媒体报告（V2，媒体）。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。

== V1 → V2 的结构性迁移（2026-12-01）==
V1 的 HOOK 在 `0x1E6F8`，位于第一遍扫描循环 `0x1E48E..0x1ECA8` 内部，且早于
门 E 帧末采集点 `0x1ECC4`。实机 A5+Q 抓包结论是：Q 被门 E 门控吞掉，但媒体没有输出。
这证明 A5 配置/掩码正确，问题在门 F 处理点读到的是上一帧 Fn 态。

V2 把第二层处理点移到 `0x1ECC8`：
- `0x1ECC4` 是门 E V7 帧末洞（4 B），本帧完整 `local_64[0..15]` 已扫描完毕，
  `MATRIX_FN_RAM@0x20002B60` 已由门 E 写入；
- `0x1ECC8` 原始语义是 `movs r5,#0x10; b 0x1EDB0`（4 B），本洞用 BL 覆盖；
- 洞内复现该语义后返回 `0x1EDB0`，进入第二遍处理循环。

为什么不再只改当前键变量：
- V1 在 `0x1E6F8` 改写当前键值 `0x200020F5`，后续第一遍循环仍会走
  `FUN_00020a0c` + F0 段媒体出口，把 `*param_3` 写成媒体 dst；
- `0x1ECC8` 已经离开第一遍循环，第二遍循环 `0x1ED20..0x1EDB6` 不再走该媒体出口；
- 因此 V2 洞在遍历完整 `local_64` 命中第二层媒体槽后，直接写媒体报告缓冲
  `MEDIA_REPORT@0x200020FC`（与原厂 F0 段 `*param_3` 同址），供后续报告组装消费。

洞内逻辑：
    fn = MATRIX_FN_RAM OR GPIO P0.6 实时低电平
    for idx in 0..127:
        if local_64[idx>>3] bit (idx&7) set:
            t = target[idx]
            if 0xF0 <= t <= 0xFE:
                dst = [0x2E600 + (t - 0xF0)]
                if dst != 0: *(uint8_t*)0x200020FC = dst
            elif t == 0x00:
                【2026-12-04 Win fix】第二层未定义时，仅当第一层键码是自定义
                媒体专用 ID 0xB0..0xBE（配置槽 0xF0+n 减 0x40，见
                gate_ble_early_map）才清 FC，抑制第一层媒体泄漏；原厂
                Fn+F1..F5 键码 0x3A..0x45 在区间外，直接跳过交还原厂媒体链。
            elif 0x04 <= t <= 0xE7:
                【每帧】清媒体报告缓冲 FC@0x200020FC（抑制第一层媒体直通）：
                cfg 默认媒体键（key_id 0xF0..0xF3，如 A6）在第一遍扫描
                @0x1EB28 直通写 FC，绕过门 E 普通键门控；本洞在帧末命中自定义
                热键时清 FC，避免第一层媒体与热键同时激发。原厂 Fn+F1..F5
                （key_id 0x3A..0x45）不在 fn_hotkey target 表，不进此路径，
                媒体保留。
                【仅 edge[idx]==1（本帧新按下）时】把 t 与 mods[idx] 对应的
                左侧 HID 修饰键码追加进 FUN_00023A40 的输入键码数组
                @0x20002E94 / 计数 @0x20002106；按住后续帧 edge=0 不追加
    复现 movs r5,#0x10; b.w 0x1EDB0

== 热键"按一次触发一次"（2026-12-03）==
每帧开头（Fn 门控之前）无条件更新边沿影子位图：
    edge[idx] = cur[idx] & ~prev[idx];  prev[idx] = cur[idx]
cur 来自完整 local_64 扫描结果，不读扫描硬件。影子位图在 RAM
prev@0x2000C400 / edge@0x2000C410（各 16B，128 bit），magic@0x2000C420；
上电 RAM 随机，magic 不匹配时清零两表并写入常量。热键路径只在 edge=1
的那帧追加键码，按住的其余帧不追加 → OS 只收 1 DOWN + 松开 1 UP。
媒体路径不动（原厂 FC==FE 边沿抑制保留）。

target 统一编码：0x00 无定义 / 0x04..0xE7 热键 HID / 0xF0..0xFE 媒体槽(15 槽) /
0xFF Fn 标记(仅编码保留，洞显式排除)。
**2026-12-03 分区 / 2026-12-04 迁址**：本洞体 @0x2F000（旧址 0x2E800 因
target==0 专用 ID 抑制逻辑扩容后紧贴报告洞 0x2EA00，无余量而迁址），仍读
第一段 BLE 数据 target@0x2E500 / mods@0x2E400 / dst@0x2E600；
2.4G 洞读第二段独立副本，互不覆盖。
热键修饰键映射（用户 2026-12-03 定案，左侧统一）：
mods bit0 Ctrl→0xE0 / bit1 Alt→0xE2 / bit2 Win→0xE3 / bit3 Shift→0xE1。
多个热键同时按下时全部追加，交给原厂 6KRO；键码数组满 16 个后停止追加。
门 E 在 Fn 态已吞掉普通物理键，因此无需再抑制第一层按键；松开时扫描数组
每帧重建，热键与修饰键自然释放。

架构红线（用户 2026-12-01）：
- 绝不在第一遍矩阵扫描循环 `0x1E48E..0x1ECA8` 内部 HOOK/扫描矩阵；
- 矩阵 Fn 来源只由门 E 帧末洞 `0x1ECC4` 在完整扫描后采集；
- 本洞 @0x1ECC8 虽然遍历 `local_64`，但只读扫描完成后的结果、用于第二层按键查表，
  不读扫描硬件、不碰门 E 配置表 `0x2E100`，也不改变原厂扫描流程。

限制与边界（如实说明）：
1. 媒体槽只有转换表 dst!=0 时输出（当前 15 槽均已兑现）；dst==0 跳过。
2. 热键路径只写 FUN_00023A40 的输入键码数组，不改 HID 报告描述符、报告 ID
   与发送函数；6 键上限与 6KRO 溢出标记仍由原厂 FUN_00023A40 处理。
3. 媒体与热键同帧命中时，媒体路径优先并立即结束遍历；热键仍在媒体之前被
   按 idx 顺序追加。
4. 静态通过 ≠ 实机生效，必须刷机抓包验证。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import fn_media, gate_f_storage

TARGET_TABLE = gate_f_storage.BLE_TARGET_TABLE  # 0x2E500 第一段 BLE target
DST_TABLE = gate_f_storage.BLE_DST_TABLE        # 0x2E600 槽号→BLE dst（BLE 专用）
MEDIA_SLOT_MIN = 0xF0                     # 媒体槽 F1
MEDIA_SLOT_MAX = 0xFE                     # 媒体槽 15 个 0xF0..0xFE；0xFF=Fn 排除

HOOK_ADDR = 0x1ECC8                       # 门 E 帧末洞之后的 4 B
HOOK_SIZE = 4                             # movs r5,#0x10; b 0x1EDB0
HOOK_EXPECT = bytes.fromhex("10 25 71 e0")
RETURN_ADDR = 0x1EDB0                     # 原 b 0x1EDB0 的目标
LOCAL64_BASE_DELTA = 0x3C                 # push 8 regs(0x20) + local_64 原 sp 偏移(0x1C)

# 2026-12-04: 洞体从 0x2E800 迁到 0x2F000（同第一段空闲区，0x2EE00..0x3DFFF 全 FF）。
# 原因：新增「target==0 且第一层为自定义媒体专用 ID 时清 FC」抑制逻辑后洞体超过
# 512 B，原址紧贴报告洞 0x2EA00 无余量。迁移后 hook @0x1ECC8 的相对 BL 与洞尾
# b.w 0x1EDB0 均在 ±16 MB 内；gate_f_storage.BLE_HOTKEY_CAVE 保留 0x2E800 作为
# BLE L2 数据区终点标记（check_region 仍校验该区全 FF），不改变其它洞的重叠校验。
CAVE_BASE = 0x2F000
P0IN = 0x50000510
MATRIX_FN_RAM = 0x20002B60                # 门 E V7 帧末采集的矩阵 Fn 态(1B)
MEDIA_REPORT = 0x200020FC                 # 原厂 F0 段 *param_3 媒体报告缓冲(1B)
OS_FLAG = 0x20001D7B                      # 0=Android, !=0=Win（仅用于 slot9 Alt+Tab 双模式注入）
MODS_TABLE = gate_f_storage.BLE_MODS_TABLE  # 0x2E400；洞内由 dst 表基址减 0x200 得出
KEYCODE_ARRAY = 0x20002E94                # FUN_00023A40 输入：当前帧 16B 键码数组
KEYCODE_COUNT = 0x20002106                # 该数组的当前键数(1B，原厂每帧清零)
MAX_KEYCODES = 0x10                       # 数组容量上限，超出不再追加
# mods 位图 bit0=Ctrl bit1=Alt bit2=Win bit3=Shift → 左侧 HID 修饰键码
MOD_KEYCODES = (0xE0, 0xE2, 0xE3, 0xE1)

# 2026-12-04：第一层媒体槽9（配置 0xF9/物理 71）在 Android 下要发原厂 F12
# 媒体层功能 = LeftAlt+Tab（标准键盘接口）。媒体洞在键盘组装之后、来不及，
# 故在本洞（扫描帧末、键盘组装 0x23C16 之前）检测该键按下沿并注入键码。
# keycode=0xB9 是 0xF9-0x40 的 BLE 专用 ID（见 gate_ble_early_map）。
FIRSTLAYER_ALTTAB_KEYID = 0xB9            # 配置槽 0xF9 -> 键码表专用 ID
FIRSTLAYER_ALTTAB_MOD = 0xE2              # HID 左 Alt（LeftAlt）
FIRSTLAYER_ALTTAB_KEY = 0x2B              # HID Tab
BLE_KEYCODE_TABLE = 0x2CBF0               # BLE 第一层键码表（读 idx 判专用 ID）

# 2026-12-03 热键"按一次触发一次"边沿影子（RAM，非固件）：
# 0x2000C400..0x2000C40F = prev[16] 上一帧物理按下位图（idx 0..127）
# 0x2000C410..0x2000C41F = edge[16] 本帧"新按下"位图
# 0x2000C420..0x2000C423 = magic（上电 RAM 随机，首帧自检清零并写入）
# 取证：ram_map.log 空闲区 0x2000C3F7..0x2000D000（3081 B 无引用）；
# _probe_shadow_ram.log 在线两次读回差异 0 字节；远离栈底 0x20000400（栈向下）。
SHADOW_PREV = 0x2000C400
SHADOW_EDGE = 0x2000C410
SHADOW_MAGIC = 0x2000C420
SHADOW_MAGIC_VALUE = 0x4C325A31  # "L2Z1"

PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_FIRST_FIRST, gate_f_storage.CAVE_FIRST_END


class GateFBleError(ValueError):
    """BLE 第二层 hook 结构性错误。"""


@dataclass(frozen=True)
class BleLayer2Plan:
    code: bytes
    hook: bytes
    dst_table: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (DST_TABLE, self.dst_table, "门 F BLE 槽号→dst 转换表"),
            (CAVE_BASE, self.code, "门 F BLE 第二层洞"),
            (HOOK_ADDR, self.hook, "门 F BLE 帧末后 hook"),
        )


# push 8 regs = 0x20；进入 hook 时 local_64[0] 在原 sp+0x1C，
# 故洞内 &local_64[0] = sp_new + LOCAL64_BASE_DELTA = sp_new + 0x3C。
_ASM = f"""
push {{r0, r1, r3, r4, r5, r6, ip, lr}}
@ 0a) magic self-check: RAM is random at power-on; init bitmap once.
movw r0, #0x{SHADOW_MAGIC & 0xffff:04x}
movt r0, #0x{SHADOW_MAGIC >> 16:04x}
ldr r1, [r0]
movw r2, #0x{SHADOW_MAGIC_VALUE & 0xffff:04x}
movt r2, #0x{SHADOW_MAGIC_VALUE >> 16:04x}
cmp r1, r2
beq l2_shadow_ready
str r2, [r0]
movw r1, #0x{SHADOW_PREV & 0xffff:04x}
movt r1, #0x{SHADOW_PREV >> 16:04x}
movs r2, #0
movs r3, #0x20
l2_magic_clear:
strb r2, [r1]
adds r1, #1
subs r3, #1
bne l2_magic_clear
l2_shadow_ready:
@ 0b) per-frame edge bitmap, UNCONDITIONAL (not gated by Fn).
@ prev[16] @0x2000C400, edge[16] @0x2000C410, bit idx=0..127.
mov ip, sp
add.w ip, ip, #0x{LOCAL64_BASE_DELTA:02x}
movs r5, #0
movw r6, #0x{SHADOW_PREV & 0xffff:04x}
movt r6, #0x{SHADOW_PREV >> 16:04x}
movw r4, #0x{SHADOW_EDGE & 0xffff:04x}
movt r4, #0x{SHADOW_EDGE >> 16:04x}
l2_shadow_loop:
cmp r5, #0x80
bge l2_shadow_done
mov r0, r5
lsrs r0, r0, #3
lsls r0, r0, #2
ldr r0, [ip, r0]                    @ local_64[row]
movs r2, #1
mov r3, r5
ands r3, r3, #7
lsls r2, r2, r3                     @ r2 = 1 << (idx&7)
ands r0, r0, r2                     @ r0 = cur (0 or mask)
mov r1, r5
lsrs r1, r1, #3                     @ byte index
ldrb r3, [r6, r1]                   @ prev byte
cmp r0, #0
beq l2_shadow_release
@ pressed: edge = (prev bit == 0)
tst r3, r2
bne l2_shadow_setprev
ldrb r0, [r4, r1]
orrs r0, r0, r2
strb r0, [r4, r1]                   @ set edge bit
l2_shadow_setprev:
orrs r3, r3, r2
strb r3, [r6, r1]                   @ set prev bit
b l2_shadow_next
l2_shadow_release:
bics r3, r3, r2
strb r3, [r6, r1]                   @ clear prev bit
ldrb r3, [r4, r1]
bics r3, r3, r2
strb r3, [r4, r1]                   @ clear edge bit
l2_shadow_next:
adds r5, #1
b l2_shadow_loop
l2_shadow_done:
@ 2026-12-04: first-layer slot9 (config 0xF9 / keycode 0xB9) on Android emits
@ factory F12 media-layer function = LeftAlt+Tab (KEYBOARD report). Media cave
@ runs after keyboard assembly, so inject E2+2B here (frame end, before 0x23C16).
@ r4=edge base, ip=local_64 base still valid. Win keeps 0x00B8 in media cave.
movw r0, #0x{OS_FLAG & 0xffff:04x}
movt r0, #0x{OS_FLAG >> 16:04x}
ldrb r0, [r0]
cmp r0, #0
bne l2_alt_done
movs r5, #0x80
movw r6, #0x{BLE_KEYCODE_TABLE & 0xffff:04x}
movt r6, #0x{BLE_KEYCODE_TABLE >> 16:04x}
l2_alt_loop:
subs r5, #1
beq l2_alt_done                     @ idx 126..1 (71 key idx=57 is covered)
mov r0, r5
lsrs r0, r0, #3                     @ r0 = byte index (reused below)
movs r2, #1
mov r3, r5
ands r3, r3, #7
lsls r2, r2, r3                     @ r2 = 1<<bit (reused for edge test)
ldr r1, [ip, r0, lsl #2]            @ local_64[row], scaled addressing
tst r1, r2
beq l2_alt_next                     @ key not pressed
ldrb r1, [r6, r5]                   @ layer0 keycode[idx]
cmp r1, #0x{FIRSTLAYER_ALTTAB_KEYID:02x}
bne l2_alt_next                     @ not slot9 (0xB9)
ldrb r1, [r4, r0]                   @ edge byte (reuse r0 byte index)
tst r1, r2                          @ reuse r2 = 1<<bit
beq l2_alt_next                     @ not fresh press (no repeat while held)
movs r0, #0x{FIRSTLAYER_ALTTAB_MOD:02x}   @ LeftAlt
bl l2_append_key
movs r0, #0x{FIRSTLAYER_ALTTAB_KEY:02x}   @ Tab
bl l2_append_key
b l2_alt_done                       @ one Alt+Tab per frame
l2_alt_next:
b l2_alt_loop
l2_alt_done:
@ 1) fn = MATRIX_FN_RAM (gate-E frame-end, THIS frame)
movw r0, #0x{MATRIX_FN_RAM & 0xffff:04x}
movt r0, #0x{MATRIX_FN_RAM >> 16:04x}
ldrb r0, [r0]
@ 2) OR GPIO P0.6 low(active low)
movw r1, #0x{P0IN & 0xffff:04x}
movt r1, #0x{P0IN >> 16:04x}
ldr r1, [r1]
lsrs r1, r1, #6
ands r1, r1, #1
cmp r1, #0
bne l2_gpio_high
movs r1, #1
b l2_gpio_done
l2_gpio_high:
movs r1, #0
l2_gpio_done:
orr r0, r1
cmp r0, #0
beq l2_done
@ 3) traverse complete local_64[0..15] (scan result already final)
mov ip, sp
add.w ip, ip, #0x{LOCAL64_BASE_DELTA:02x}
movs r5, #0                         @ idx = 0..127
movw r6, #0x{TARGET_TABLE & 0xffff:04x}
movt r6, #0x{TARGET_TABLE >> 16:04x}
movw r4, #0x{DST_TABLE & 0xffff:04x}
movt r4, #0x{DST_TABLE >> 16:04x}
l2_loop:
cmp r5, #0x80
bge l2_done
mov r0, r5
lsrs r0, r0, #3                     @ row
mov r1, r5
ands r1, r1, #7                     @ col
lsls r0, r0, #2                     @ row*4
ldr r0, [ip, r0]                    @ local_64[row]
movs r3, #1
lsls r3, r3, r1                     @ 1<<col
ands r0, r0, r3
beq l2_next
ldrb r0, [r6, r5]                   @ target[idx]
cmp r0, #0xf0
bhs l2_media_check                  @ 0xF0..0xFE -> media path
@ 2026-12-04 Win fix: target==0 (2nd layer undefined) must NOT leak 1st-layer media.
@ A layer0 media key (config 0xF0..0xFE) is stored in BLE keycode table as special
@ ID 0xB0..0xBE (see gate_ble_early_map); its 1st-layer pass writes FC directly.
@ When Fn+that key is pressed and 2nd layer is undefined, this cave used to skip
@ (l2_next) leaving FC intact -> 1st-layer media fired. Now: if layer0 keycode
@ [0x2CBF0+idx] in 0xB0..0xBE, clear FC to suppress. Factory Fn+F1..F5 keys have
@ keycode 0x3A..0x45 (NOT special ID) -> untouched -> factory media preserved.
@ r2 is scratch here; r5=idx, r6=TARGET_TABLE, r4=DST_TABLE, ip=local_64.
cmp r0, #0
bne l2_not_undef
movw r2, #0x{BLE_KEYCODE_TABLE & 0xffff:04x}
movt r2, #0x{BLE_KEYCODE_TABLE >> 16:04x}
ldrb r2, [r2, r5]                   @ layer0 keycode[idx]
cmp r2, #0xb0
blo l2_next                         @ <0xB0 -> factory key, leave FC (Fn+F1..F5)
cmp r2, #0xbe
bhi l2_next                         @ >0xBE -> factory key / Fn marker, leave FC
@ custom layer0 media ID -> clear FC (suppress leaked 1st-layer media)
movw r2, #0x{MEDIA_REPORT & 0xffff:04x}
movt r2, #0x{MEDIA_REPORT >> 16:04x}
movs r3, #0
strb r3, [r2]
b l2_next
l2_not_undef:
@ hotkey path: target 0x04..0xE7; mods table = dst base - 0x200
cmp r0, #0xe7
bhi l2_next
@ 2026-12-03 first-layer-media suppression (generic fix):
@ A cfg-default media key (e.g. A6 key_id 0xF3) writes FC=0x200020FC during
@ FIRST scan pass @0x1EB28 (media passthrough, bypasses gate-E normal-key gate).
@ This cave runs AFTER that pass; if Fn+key hits a custom hotkey, the first-layer
@ media code would stay in FC and fire alongside the hotkey. Clear FC here on
@ EVERY held frame (before the edge gate) so the leaked first-layer media is
@ suppressed for the whole hold. Original factory Fn+F1..F5 (key_id 0x3A..0x45)
@ are NOT in our fn_hotkey target table -> never reach here -> media preserved.
movw r1, #0x{MEDIA_REPORT & 0xffff:04x}
movt r1, #0x{MEDIA_REPORT >> 16:04x}
movs r2, #0
strb r2, [r1]
@ edge gate (hotkey only): append only on fresh press; held -> skip.
@ r0=target stays; r1/r2/r3 are scratch here (all reloaded below).
mov r1, r5
lsrs r1, r1, #3                     @ edge byte index
movw r2, #0x{SHADOW_EDGE & 0xffff:04x}
movt r2, #0x{SHADOW_EDGE >> 16:04x}
ldrb r2, [r2, r1]                   @ edge byte
movs r3, #1
mov r1, r5
ands r1, r1, #7
lsls r3, r3, r1                     @ 1<<(idx&7)
ands r2, r2, r3
cmp r2, #0
beq l2_next                         @ no fresh press -> no append
mov r3, r0                          @ keep target keycode
subs r1, r4, #0x200                 @ r1 = BLE mods table 0x2E400
ldrb r2, [r1, r5]                   @ r2 = mods bits
mov r0, r3
bl l2_append_key                    @ append target keycode
movs r1, #1
tst r2, r1
beq l2_mod_alt
movs r0, #0x{MOD_KEYCODES[0]:02x}   @ Ctrl -> LCtrl
bl l2_append_key
l2_mod_alt:
movs r1, #2
tst r2, r1
beq l2_mod_win
movs r0, #0x{MOD_KEYCODES[1]:02x}   @ Alt -> LAlt
bl l2_append_key
l2_mod_win:
movs r1, #4
tst r2, r1
beq l2_mod_shift
movs r0, #0x{MOD_KEYCODES[2]:02x}   @ Win -> LWin
bl l2_append_key
l2_mod_shift:
movs r1, #8
tst r2, r1
beq l2_next
movs r0, #0x{MOD_KEYCODES[3]:02x}   @ Shift -> LShift
bl l2_append_key
b l2_next
l2_media_check:
cmp r0, #0xfe
bhi l2_next                         @ 0xFF=Fn / out of range
subs r0, r0, #0xf0                  @ slot index
@ 2026-12-05: slot 9 (F12 media) on Android -> LeftAlt+Tab, same as the
@ first-layer slot-9 injection above (the factory media outlet needs the Fn
@ state, which gate E clears on Android).
cmp r0, #9
bne l2_media_norm
movw r1, #0x{OS_FLAG & 0xffff:04x}
movt r1, #0x{OS_FLAG >> 16:04x}
ldrb r1, [r1]
cbz r1, l2_media_alt
l2_media_norm:
ldrb r0, [r4, r0]                   @ dst
cmp r0, #0
beq l2_next                         @ dst==0 -> not implementable, skip
movw r1, #0x{MEDIA_REPORT & 0xffff:04x}
movt r1, #0x{MEDIA_REPORT >> 16:04x}
strb r0, [r1]                       @ write media report buffer
@ 2026-12-05: swallow the layer-1 key that produced this media target
@ (PrtScr with a layer-2 media assignment leaked the system key and launched
@ the screenshot app). Zero the factory current-key RAM so the report builder
@ sees no key for this frame.
movw r2, #0x20f5
movt r2, #0x2000
movs r3, #0
strb r3, [r2]
b l2_done
l2_media_alt:
@ Android slot 9: append LeftAlt (0xE2) + Tab (0x2B) and swallow the key
movs r0, #0x{FIRSTLAYER_ALTTAB_MOD:02x}
bl l2_append_key
movs r0, #0x{FIRSTLAYER_ALTTAB_KEY:02x}
bl l2_append_key
b l2_done
l2_next:
adds r5, #1
b l2_loop
l2_append_key:
@ r0 = HID keycode to append; preserves r2 (mods), r4 (dst base),
@ r5 (idx), r6 (target base), ip (local_64 base).
push {{r1, r3}}
movw r1, #0x{KEYCODE_COUNT & 0xffff:04x}
movt r1, #0x{KEYCODE_COUNT >> 16:04x}
ldrb r3, [r1]                       @ r3 = current key count
cmp r3, #0x{MAX_KEYCODES:02x}
bge l2_append_skip
movw r1, #0x{KEYCODE_ARRAY & 0xffff:04x}
movt r1, #0x{KEYCODE_ARRAY >> 16:04x}
strb r0, [r1, r3]                   @ array[count] = keycode
adds r3, #1
movw r1, #0x{KEYCODE_COUNT & 0xffff:04x}
movt r1, #0x{KEYCODE_COUNT >> 16:04x}
strb r3, [r1]                       @ count++
l2_append_skip:
pop {{r1, r3}}
bx lr
l2_done:
@ 2026-12-02: never pop to pc here. The BL return 0x1ECCC is the
@ original literal pool (f5 20 00 20 0f 1e 00 20 ...), i.e. DATA,
@ not code. Popping to pc jumps into that data -> hardfault ->
@ BLE never boots. Pop to lr (8 regs, stack balanced) so the
@ replay below really runs: original @0x1ECC8 = movs r5,#0x10;
@ b 0x1EDB0 (the b skips the literal pool).
pop {{r0, r1, r3, r4, r5, r6, ip, lr}}
movs r5, #0x10
b.w 0x{RETURN_ADDR:X}
"""


def build_dst_table() -> bytes:
    """槽号→BLE dst 转换表：索引=槽号-0xF0（F1..F12），值=BLE dst 或 0（暂不可实现）。

    真值来自 gate_d_data.MEDIA_REUSABLE（门 D 实机验证的 5 个 dst）与
    gate_f_storage.FACTORY_FKEY_PATHS（12 槽原厂 BLE dst）。不可复用槽填 0x00，
    洞读到 0 即跳过——数据完整保留、能力后续再攻。
    """
    from core import gate_d_data
    table = bytearray([0xFF]) * gate_f_storage.BLE_DST_TABLE_SIZE
    reusable = gate_d_data.MEDIA_REUSABLE
    for slot in range(fn_media.SLOT_COUNT):     # 0..14 = 新 15 槽 0xF0..0xFE
        pair = reusable.get(slot)
        table[slot] = pair[0] if pair else 0x00  # BLE dst；不可复用 -> 0
    return bytes(table)


def check_epilogue(code: bytes) -> List[str]:
    """反汇编洞例程，校验退出链能在 0x1ECCC 字面量池之前安全跳走。

    2026-12-02 实机 BLE 无法启动根因：洞尾曾用 ``pop {..., pc}`` 直接返回
    BL 下一条 0x1ECCC，那里是原厂**字面量池数据**（f5 20 00 20 …），CPU 把
    数据当指令执行 → hardfault。修复为 pop 到 lr + 复现原厂 b.w 0x1EDB0。
    本校验确保此类"pop 到 pc 后还有不可达代码"的回归不会再发生。
    """
    errs: List[str] = []
    # 尾部必须恰好复现 movs r5,#0x10 ; b.w RETURN_ADDR。
    # 注意 b.w 的相对编码依赖指令所在地址，须按洞尾实际地址汇编。
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    # 洞尾是 pop.w(4B) + movs r5,#0x10(2B) + b.w(4B)：movs 起于 len-6，
    # b.w 起于 len-4。b.w 是 PC 相对编码，必须按各自真实地址分别汇编：
    # 旧版把两条合在 len-6 一起汇编，b.w 的基准偏 2B；原址 0x2E800 时
    # 两个基准的 imm 恰好相同所以通过，2026-12-04 洞迁 0x2F000 后跨阈值
    # 暴露（check 算出 0x1EDB0、实际编成 0x1EDB2）。分别汇编彻底修正。
    movs_addr = CAVE_BASE + len(code) - 6
    bw_addr = CAVE_BASE + len(code) - 4
    movs_b, _ = ks.asm("movs r5, #0x10", movs_addr)
    bw_b, _ = ks.asm(f"b.w 0x{RETURN_ADDR:X}", bw_addr)
    tail = bytes(movs_b) + bytes(bw_b)
    if not code.endswith(tail):
        errs.append(
            f"洞尾缺少原厂语义复现 movs r5,#0x10; b.w 0x{RETURN_ADDR:X} "
            f"(期望 {tail.hex()}, 实际 {code[-6:].hex()})")
    # pop 到 pc 会立即改变控制流；其后若还有指令即为死代码（且落进字面量池）
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    except ImportError:  # 无 capstone 时至少靠上面的定长字节校验兜底
        return errs
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    insns = list(md.disasm(code, CAVE_BASE))
    for idx, ins in enumerate(insns):
        if ins.mnemonic.startswith("pop") and "pc" in ins.op_str:
            errs.append(
                f"洞内 0x{ins.address:X} pop 到 pc 会返回 0x1ECCC 字面量池，"
                f"其后指令全部不可达；应改为 pop 到 lr 后显式 b.w 0x{RETURN_ADDR:X}")
            break
    return errs


def build() -> Tuple[BleLayer2Plan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE_BASE)
        bl, _ = ks.asm(f"bl 0x{CAVE_BASE:X}", HOOK_ADDR)
    except Exception as exc:  # noqa: BLE001
        return None, [f"洞例程汇编失败：{exc}"]
    code = bytearray(enc)
    # 2026-12-04 迁址 0x2F000 后：keystone 整段汇编时洞尾 `b.w 0x1EDB0`
    # 被二次重定位偏 2B（实际跳 0x1EDB2）。洞尾 b.w 必须准确跳回原厂
    # 0x1EDB0，故用「单独汇编 + 覆盖最后 4B」铲掉这个偏差；洞内 label
    # 与洞长不变。check_epilogue 也按同一单独汇编口径校验，两者一致。
    bw_bw, _ = ks.asm(f"b.w 0x{RETURN_ADDR:X}", CAVE_BASE + len(code) - 4)
    code[-4:] = bytes(bw_bw)
    code = bytes(code)
    hook = bytes(bl)
    if len(hook) != HOOK_SIZE:
        return None, [f"hook 区长度异常：{len(hook)} ≠ {HOOK_SIZE}"]
    # 洞区不越界、不与第一段 BLE 数据表/转换表重叠
    errs: List[str] = check_epilogue(code)
    if CAVE_BASE < DST_TABLE + gate_f_storage.BLE_DST_TABLE_SIZE:
        errs.append("洞区与槽号→dst 转换表重叠")
    if CAVE_BASE < gate_f_storage.BLE_L2_END:
        errs.append("洞区与 BLE 第二层表重叠")
    if not (CAVE_RANGE[0] <= CAVE_BASE and CAVE_BASE + len(code) <= CAVE_RANGE[1]):
        errs.append(f"洞区 0x{CAVE_BASE:X}..0x{CAVE_BASE+len(code):X} 不在用户给定第一段内")
    if errs:
        return None, errs
    return BleLayer2Plan(code, hook, build_dst_table()), []


def apply(orig: bytes, plan: BleLayer2Plan) -> bytes:
    if len(orig) < CAVE_BASE + len(plan.code):
        raise GateFBleError("固件过小，无法覆盖 BLE 第二层洞")
    if bytes(orig[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise GateFBleError(
            f"帧末后取值点 0x{HOOK_ADDR:X} 前置字节不匹配，拒绝改写"
            f"（实际 {bytes(orig[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE]).hex(' ')}）")
    for off, data, label in plan.regions():
        # 洞区与转换表区都要求原厂全 FF；hook 区是原厂指令，单独按 HOOK_EXPECT 校验。
        if off == HOOK_ADDR:
            continue
        if any(b != 0xFF for b in orig[off:off + len(data)]):
            raise GateFBleError(f"{label} @0x{off:X} 非全 FF，拒绝改写")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: BleLayer2Plan,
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
    if not first or first[0].mnemonic != "bl" or \
            first[0].op_str.lstrip("#").lower() != f"0x{CAVE_BASE:x}":
        issues.append(f"hook BL 回读异常（应为 bl #{CAVE_BASE:X}）")
    return issues


def report_lines(plan: BleLayer2Plan) -> List[str]:
    return [
        f"BLE 第二层洞 @0x{CAVE_BASE:X}（{len(plan.code)} B），"
        f"hook @0x{HOOK_ADDR:X}（{len(plan.hook)} B：BL）",
        f"hook 位置：扫描循环 0x1E48E..0x1ECA8 之后、门 E 帧末洞 0x1ECC4 之后；"
        f"复现 movs r5,#0x10; b 0x{RETURN_ADDR:X}",
        f"数据本体：target @0x{TARGET_TABLE:X}[idx]（统一槽号），idx=col+row*8（stride=8）",
        f"转换表：slot @0x{DST_TABLE:X}[target-0xF0] → BLE dst（{gate_f_storage.BLE_DST_TABLE_SIZE} B）；"
        f"洞体@0x{CAVE_BASE:X} 在 BLE 配置数据之后，与 2.4G 洞物理隔离",
        f"Fn 态 = 帧末 MATRIX_FN_RAM@0x{MATRIX_FN_RAM:X}（门 E 洞 0x1ECC4 扫描后采集）"
        f" OR GPIO P0.6 实时低电平",
        "洞内只读完整 local_64[0..15] 扫描结果逐键查 target；不读扫描硬件、"
        "不碰门 E 配置表 0x2E100、不在扫描循环内插洞",
        f"命中 0xF0<=target<=0xFE 且 dst!=0 → 直接写媒体报告缓冲 "
        f"0x{MEDIA_REPORT:X}（原厂 F0 段 *param_3 同址）",
        f"命中 0x04<=target<=0xE7（自定义热键）→ 每帧清媒体缓冲 FC@0x{MEDIA_REPORT:X}"
        "（抑制第一层媒体直通：cfg 默认媒体键 A2/A3/A4/A6 在第一遍扫描 @0x1EB28 "
        "写 FC 绕过门 E 门控；原厂 Fn+F1..F5 不在 fn_hotkey 表、不进此路径、媒体保留）",
        f"随后仅 edge[idx]==1（本帧新按下）时追加 target 与 "
        f"mods 左侧修饰键码到 FUN_00023A40 输入数组 0x{KEYCODE_ARRAY:X} / "
        f"计数 0x{KEYCODE_COUNT:X}（满 16 停止；6KRO 交原厂）",
        f"热键边沿影子（按一次触发一次）：每帧无条件更新 "
        f"edge=cur&~prev / prev=cur；prev@0x{SHADOW_PREV:X}/"
        f"edge@0x{SHADOW_EDGE:X}（16B×2）+ magic@0x{SHADOW_MAGIC:X}="
        f"0x{SHADOW_MAGIC_VALUE:08X}；按住只追加首帧，媒体路径不变",
        f"mods 位图 @0x{MODS_TABLE:X}[idx]：bit0/1/2/3 → "
        f"HID 0x{MOD_KEYCODES[0]:02X}/0x{MOD_KEYCODES[1]:02X}/"
        f"0x{MOD_KEYCODES[2]:02X}/0x{MOD_KEYCODES[3]:02X}（Ctrl/Alt/Win/Shift 左侧）",
        "2026-12-04 Win fix：target==0（第二层无定义）时，仅当第一层键码为"
        "自定义媒体专用 ID 0xB0..0xBE 才清 FC，抑制第一层媒体泄漏；"
        "原厂 Fn+F1..F5 键码 0x3A..0x45 在区间外，target 同为 0 也不干预，"
        "继续交还原厂媒体链",
        "target==0 且第一层非专用 ID / >0xFE（0xFF=Fn）/ 媒体 dst==0 → 不干预",
        "15 槽媒体数据完整保留且 dst 均已兑现；热键 mods 与 target 直接落表",
        "转换表按模式分开：本表仅 BLE；2.4G 表（A 段 dst）另放 0x4B210",
        "静态通过≠实机生效：需刷机按 Fn+测试键抓包确认媒体与热键输出",
    ]
