"""门 F 第二层行为层（2.4G 单侧）—— 帧末单洞，基于完整扫描结果处理。

**纯静态模块**：只生成字节与静态校验，不接 J-Link、不刷机。

== 设计原则（2026-12-01 用户明确）==
Fn 即使位于矩阵中，也只按原固件规范**标识矩阵位置**（方案 JSON 各 key_address
的 layer0 生效 key_id=0xFF → 电气地址静态写进 FN_SRC_MAP；cfg 只读、只提供默认布局），
由原固件执行**完整的矩阵扫描**；HOOK 点在扫描
循环退出之后、替换循环之前的帧末边界，**绝不在扫描过程中插洞**。

2.4G 扫描链（FUN_00041180，反编译见 scan_hid_decomp.c.txt）：
- 扫描循环 0x411DA..0x413C0（16 行，blo.w 回边在 0x413C0）：
  local_84[row]（sp+0x24，word[16]）= 该行按下列位图（已去禁用键）；
  local_98[slot]（sp+0x10）= 按键序号→键码；GPIO Fn 由原厂预置 local_98[0]=0xDF。
- 帧末边界 0x413C4：此时两份扫描结果均完整，替换循环 0x4145E 尚未开始 —— 唯一 HOOK 点。
- **2026-12-03 P2 实机修正**：原厂替换循环 0x4145E..0x41628 在 `[sl+3]/[sl+4]`
  门控下会把洞写回 local_98 的普通键改写成 0xFE 丢弃哨兵，而 0xE0..0xE7 因
  0x41516 特判得以保留 —— 实机表现为「第二层组合热键只有修饰键、没有目标键」。
  原厂 2.4G F 键替换表 0x4A6E2 的 F4/F7/F8 dst 本身也是 0xFE（原厂就丢），
  F9–F12 才是 0xAD/0xAC/0xAB/0xC5；旧「写 0x3A+slot」只能覆盖 slot 0..5。
  因此本洞改为**与 BLE gate_f_ble 同构的洞内直调**：
  - 第二层命中的 slot 一律写回 0xDF（原厂吞键语义，第一层不再漏出）；
  - 目标键/媒体键在洞内按**按下沿**直调 FUN_00044550(code, 0)，松开沿直调
    FUN_00044550(code, 1)；修饰键同理由 FUN_00043f3c 写 0x2000158C 位图；
  - 麦克风槽（0xF3）在 2.4G Consumer 表 0x4A6B8 无 0x00BB 表项，按原厂
    A0–B4 分支同款写 report[9..10]=0x00BB 并置 dirty 0x200001F2 |= 2。
  - 不再改栈上 r5、不再向 local_98 追加槽；替换循环只看到 0xDF。

内存：
- FLASH：G24_DST_TABLE@0x4B210（16B）、FN_SRC_MAP@0x4B300（128B）、洞@0x4B500；
  target@0x4B100 / mods@0x4B000 为两模式公用的第二层数据本体。
- RAM @0x20003000（35B + magic）：2026-12-03 J-Link 真机取证后从 0x20003940 迁来。
  原 0x20003940 落在 2.4G 扫描**活动栈帧**内：洞入口 push.w(40B)+sub sp,#0x20(32B)
  再叠 call_44550_safe 的 push.w(40B)，sp 从原厂 ~0x200039A8 下探到 ~0x20003940，
  把影子 RAM/magic 覆盖；helper pop 恢复出 magic 污染值 r4=0x204C325A，
  原厂 0x44F24 ldrb [r4,#6] 访问 0x204C3260 → IBUSERR/BFARVALID HardFault，
  PC 卡死 0x3E312（J-Link 8 次采样全同，非 WDT）。取证见
  logs/gateF/diag_g24_boot_hang.log / diag_g24_fault_disasm.log / scan_g24_ram_clean.log。
  新址 0x20003000 属门 E RAM_STABILITY 与本次实机双重确认的 96B 全零静止块，
  远离 2.4G 栈帧（0x20003940+）与 BLE 影子（0x2000C400）。
  fn_state(1B) + slot_to_idx(16B) + slot_n(1B) + prev_active[16] + prev_mods(1B)。
  magic@0x20003023=0x4C325A32：上电 RAM 随机，洞首帧自检并清零影子，
  否则随机 prev_active 会触发 release pass；又 FUN_00043f78 写 r7，导致 rel_loop
  计数器被清 0 而死循环。
- FUN_00044550 尾跳 FUN_00043f78 会改写 r7/r8/r9/r10/r11（洞的 rel_loop 计数器 /
  mods 累加 / fn_state / local_98 基址），所有直调必须经 call_44550_safe
  （push.w {r3-r11,lr} / pop.w 成对保护），否则第一帧即紊乱。

媒体功能分支（2026-12-03 定案，剥离触发/状态层）：
- 原厂 FUN_00041180 替换循环 0x41446E 的媒体功能分支：查替换表 0x4A6E2
  （F9=AD/F10=AC/F11=AB/F12=C5）→ FUN_00044550 按 dst 组装私有 report 字段：
  AD/AC/AB 走 A0–B4 → report[9..10] Consumer usage（dirty|2）；
  C5 走 B5–C8 → report[0x0B] 私有字节（dirty|8）。这就是要搬的媒体层功能。
- 原厂把此功能包裹在 FnLock(0x200001C7 **bit0**, 门 @0x414AE)/Fn(0x200001C8 bit0)
  触发状态里，并在 Win(0x200001FC==0) 分支留键盘 Fx 回退 0x42–0x45。
  **这些触发状态与键盘 Fx 回退全部剥离**：触发交给配置层（layer0 直出 /
  fn_hotkey Fn+），与 FnLock 硬件开关无关；媒体槽一律 dst→FUN_00044550。
- **第一层媒体槽也由本洞处理**（2026-12-04 21:0x 实机问题驱动）：原厂路径B 在
  FnLock 打开时走 cmp 链，最后经 0x41516 的 `sub #0xE0 / cmp #8` 过滤器把
  0xF0..0xFE 改写成 **0xFE 丢弃**，于是 0x44550 入口洞（第一层洞）在 FnLock
  打开的那一侧**完全收不到** 0xF0..0xFE —— 这就是「FnLock 一开一关单边有效」
  的机制原因。现改为在帧末（替换循环之前）就地翻译并写回 0xDF 吞掉，两侧行为
  一致；热键 target（<0xF0）仍要求 Fn 触发。
- 2.4G Win 侧不存在 F9–F12 媒体层：0x414AA 只在 FnLock bit0==1 时替换 7 个 PC
  特殊码（0x05/0x0E/0x13/0x16/0x21/0x29/0x46），F1..F12 经 tbb@0x414EE 全部
  原样放行。「发 F 键码 + 手写 report[1] bit7 让 dongle 二次解码」两版实机均等于
  物理 F9..F12（9133E8D9 / DBC3CF62），故槽 6..9 一律走 Consumer。（2026-12-04）
- 2.4G 与 BLE 完全隔离：BLE 的 0x20001D7B / 0xCE|0xF9 是另一套私有通道，
  2.4G 区对 0x20001D7B 零引用（已实证），禁止套用。

限制与边界：
1. 普通热键只收 target 0x04..0xE7；0x00..0x03 / 0xE8..0xEF / 0xFF 保留不处理。
2. 媒体 15 槽 0xF0..0xFE 全兑现（g24 dst 见 gate_d_data.MEDIA_REUSABLE）；
   dst==0 的槽保持原键码回退。
3. GPIO Fn 预占的 local_98[0]=0xDF 不参与改写（slot_to_idx[0]=0xFF 标记无效）。
4. 静态通过 ≠ 实机生效，必须切 2.4G 模式刷机抓包验证。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import fwmap, gate_f_map, gate_f_storage

# ---------------------------------------------------------------------------
# 落址常量
# ---------------------------------------------------------------------------
TARGET_TABLE = gate_f_storage.L2_BASE + 0x100     # 0x4B100 公用 target
MODS_TABLE = gate_f_storage.L2_BASE               # 0x4B000 2.4G mods（热键修饰键位图）
G24_DST_TABLE = gate_f_storage.G24_DST_TABLE      # 0x4B210 槽号→2.4G Consumer code
G24_ANDROID_DST_TABLE = gate_f_storage.G24_ANDROID_DST_TABLE  # 0x4B240 槽6..9 Android 覆盖
G24_KEYCODE_TABLE = fwmap.G24_TABLE               # 0x4A6FA 门 D 写入的 layer0 键码表（idx 直址，1 B/键）
FN_SRC_MAP = gate_f_storage.FN_SRC_MAP            # 0x4B300 Fn 源电气位图

MEDIA_SLOT_MIN = 0xF0
MEDIA_SLOT_MAX = 0xFE
GPIO_FN_KEYCODE = 0xDF
# 修饰键码 0xE0..0xE7：原厂 0x41516 的 `sub #0xE0 / cmp #8 / blo` 对它们放行。
# 第二层吞键时必须保留，否则 Fn+Ctrl 之类的组合会断掉。
MOD_KEY_MIN = 0xE0
MOD_KEY_MAX = 0xE7

# 第二层（Fn 层）槽 6..9 = 原厂 F9..F12：交给原厂自己的 Fn 层完成
#   Fn 按住 -> 原厂 0x411C6..0x411D6 注入 0xDF（F9 位 + report[1] bit7）
#   0x42..0x45 经 0x414E2 tbb -> 0x41524 原样放行 -> 0x41740 派发
#   -> 键盘页分支写 report[1] bit0..3
# 这与物理 Fn+F9..F12 逐字节相同，是唯一在实机上兑现过的 Fn 层通道。
L2_FKEY_SLOT_LO = 6
L2_FKEY_SLOT_HI = 9
L2_FKEY_CODE0 = 0x42

# 以下为原厂取证常量。FnLock/Fn 触发状态仍**不读**（触发交配置层），
# 但 G24_MODE_FLAG 自 2026-12-04 起被洞重新引用：仅用于槽 6..8 的 Android 覆盖
# （原厂 F9–F11 = AD/AC/AB），Win 侧不受影响。
# G24_MODE_FLAG=0x200001FC 极性：0=Win，!=0=Android。
#   证据① 0x41472 `ldrb r2,[0x200001FC]; cbz -> 0x414AA` 路径B（特殊码/FnLock 门控）；
#   证据② 0x49B62 查询回读 `ldrb r3,[0x200001FC]; cbz -> strb #0xAA / 否则 #0xBB`。
# 与 BLE 的 0x20001D7B（0=Android,1=Win）**极性相反**，禁止套用。
# 取证：logs/gateF/_f9f12_replace_loop.log / _f9f12_tables.log / _flag_uses.log。
G24_MODE_FLAG = 0x200001FC
DUAL_PATH_SLOT_MIN = 6     # 方案槽 0xF6 = 原厂 F9（历史常量，洞已不用）
DUAL_PATH_SLOT_MAX = 9     # 方案槽 0xF9 = 原厂 F12（历史常量，洞已不用）
RAW_KEY_BASE = 0x42        # 原厂键盘 Fx 回退基值（历史常量，洞已不用）
RAW_KEY_OFFSET = RAW_KEY_BASE - DUAL_PATH_SLOT_MIN   # 0x3C（历史常量，洞已不用）

HOOK = 0x413C4
HOOK_SIZE = 4
HOOK_EXPECT = bytes.fromhex("80 49 01 24")
HOOK_REPLAY_R1 = 0x200001D3                       # ldr r1,[pc,#0x200] 加载的字面量值
CAVE = 0x4B500

# RAM 工作区 —— 2026-12-03 J-Link 取证：原 0x20003940 落在 2.4G 活动栈内，
# 洞内 call_44550_safe 的 push.w 会下探覆盖之 → 影子/magic 污染栈上 r4 → HardFault。
# 迁至 0x20003000（实机扫描 96B 全零静止块，远离栈与 BLE 影子）。
RAM_BASE = 0x20003000
RAM_FN_STATE = RAM_BASE + 0       # 1B：bit0=任一 Fn 源按下
RAM_SLOT_TO_IDX = RAM_BASE + 1    # 16B：slot -> 电气 idx（0xFF=无效，GPIO Fn 占位）
RAM_SLOT_N = RAM_BASE + 17        # 1B：本帧按键槽数
RAM_PREV_ACTIVE = RAM_BASE + 18   # 16B：电气 idx 位图（上一帧第二层输出有效）
RAM_PREV_MODS = RAM_BASE + 34     # 1B：上一帧修饰键位图
RAM_WORK_SIZE = 35
SHADOW_MAGIC = RAM_BASE + 0x23    # 0x20003023：影子 RAM 初始化标记（上电 RAM 随机）
SHADOW_MAGIC_VALUE = 0x4C325A32   # "L2Z2"，区别于 BLE 的 0x4C325A31

# 原厂出口与报告字段
FUNC_44550 = 0x44550              # 2.4G 报告组装（param_2=0 按下 / 1 松开）
REPORT_CONSUMER = 0x2000158C + 9  # Consumer usage 低字节（+1 为高字节）
DIRTY_FLAG = 0x200001F2           # 报告 dirty 位图，Consumer |2
MIC_USAGE = 0x00BB                # 麦克风（2.4G 原厂表未列，按 A0–B4 同款写）

# ---------------------------------------------------------------------------
# Win 侧「dongle 二次解码」路线已废弃（2026-12-04 21:0x 实机第二次否掉）
#
# 曾按 2.4G MK.md 与 g24_win_path.log 的推断实现「发原厂 F 键码 0x42..0x45 +
# 手写 report[1] bit7（虚拟 Fn）」，两版实机结果都等于物理 F9..F12：
#   · 9133E8D9  只发 F 键码                -> FnLock 切到媒体侧才出媒体
#   · DBC3CF62  补 report[1] bit7（虚拟Fn） -> 仍然一模一样，bit7 无任何效果
# 结论（证据见下）：Windows 下 dongle 并不依据 report[1] bit7 对 F 键做 Fn 层
# 二次解码，键盘侧也没有这层转换 —— 见 0x414AA..0x41524 反汇编：
#   · 路径B 门 0x414AE 只读 FnLock(0x200001C7 bit0)；bit0==0 直接 0x41564 放行；
#   · bit0==1 时只替换 7 个 PC 特殊码（0x05->0x99 0x0E->0x47 0x13->0x48
#     0x16->0x9A 0x21->0xDB 0x29->0xB5 0x46->0xB9），F1..F12 经 tbb 表 @0x414EE
#     （1b x8,12）全部落 0x41524 原样放行；
#   · 0x41516 的 `sub #0xE0 / cmp #8` 过滤器把 0xF0..0xFE 改写成 **0xFE 丢弃**。
#
# 因此 2.4G 的媒体输出只能靠**原厂出口消费**：
#   A0–B4 -> 0x44610 Consumer 分支 -> 表 0x4A6B8 -> report[9..10] + dirty|2
#   B5–C8 -> 0x44650 私有分支 -> report[0x0B] -> 2.4G 私有报文 -> dongle
# 槽 6..9 一律取原厂自己对 F9..F12 的答案 AD/AC/AB/C5（0x4A6E2 真值），
# Win 与 Android 同值：AD/AC/AB 落 0x0224 后退 / 0x0223 主页 / 0x0221 搜索，
# C5 落私有报文由 dongle 消费（「私有功能」的语义只有 dongle 知道）。
#
# 位置为什么必须在帧末洞：第一层媒体槽（不按 Fn）若留给 0x44550 入口洞翻译，
# 会在 FnLock 打开时被 0x41516 写成 0xFE 丢弃 —— 这就是「单边有效」的物理原因。
# 帧末洞 0x413C4 在替换循环**之前**，命中即写 0xDF 吞掉，替换链看到 0xDF 直接
# 跳过（0x41462），FnLock 状态不再影响结果。
REPORT_FN_BYTE = 0x2000158D       # report[1]（历史常量，洞内已不读不写，仅供测试断言）
DISCR_NONE = 0x00                 # 占位：避免空常量段

P0IN = 0x50000510                 # 仅报告用（本洞 Fn 态来自扫描结果，不直读 GPIO）
PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_SECOND_FIRST, gate_f_storage.CAVE_SECOND_END


class GateFG24Error(ValueError):
    """2.4G 第二层补丁结构性错误。"""


@dataclass(frozen=True)
class G24Layer2Plan:
    code: bytes
    hook: bytes
    dst_table: bytes
    android_dst_table: bytes
    fn_src_map: bytes
    fn_sources: Tuple[int, ...]
    matrix_slots: Tuple[int, ...]

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE, self.code, "2.4G 帧末单洞"),
            (HOOK, self.hook, "2.4G 帧末 hook"),
            (G24_DST_TABLE, self.dst_table, "2.4G 槽号→Consumer code 转换表（Win）"),
            (G24_ANDROID_DST_TABLE, self.android_dst_table,
             "2.4G 槽6..9 Android 覆盖表"),
            (FN_SRC_MAP, self.fn_src_map, "Fn 源电气位图"),
        )


# ---------------------------------------------------------------------------
# 洞汇编（keystone 只接受 ASCII 注释）
# push.w r4-r12,lr（10 regs = 0x28）+ sub sp,#0x20（new_active 16B 临时位图）
# => r11 = local_98 = sp+0x58；local_84 = sp+0x6C（仅扫描阶段用 r1）。
# r8 = mods 位图，r9 = fn_state，r11 = local_98 基址（跨 bl 调用保留）。
# ---------------------------------------------------------------------------
_ASM = f"""
push.w {{r4, r5, r6, r7, r8, r9, r10, r11, r12, lr}}
sub sp, #0x20
add r11, sp, #0x58
add r1, sp, #0x6c
@ ---- power-on shadow init: RAM random at power-on; clear prev_active/prev_mods once
movw r0, #{SHADOW_MAGIC & 0xffff}
movt r0, #{SHADOW_MAGIC >> 16}
ldr r2, [r0]
movw r3, #{SHADOW_MAGIC_VALUE & 0xffff}
movt r3, #{SHADOW_MAGIC_VALUE >> 16}
cmp r2, r3
beq shadow_ready
str r3, [r0]
movw r2, #{RAM_PREV_ACTIVE & 0xffff}
movt r2, #{RAM_PREV_ACTIVE >> 16}
movs r3, #0
movs r0, #0x11
l2_magic_clear:
strb r3, [r2]
adds r2, #1
subs r0, #1
bne l2_magic_clear
shadow_ready:
movs r9, #0
movs r8, #0
@ ---- GPIO Fn detection: local_98[0]==0xDF -> slot 0 reserved
ldrb r7, [r11]
cmp r7, #{GPIO_FN_KEYCODE}
bne slot0
movs r9, #1
movs r5, #1
movw r6, #{RAM_SLOT_TO_IDX & 0xffff}
movt r6, #{RAM_SLOT_TO_IDX >> 16}
movs r7, #0xff
strb r7, [r6]
b row_init
slot0:
movs r5, #0
row_init:
movs r4, #0
row_loop:
cmp r4, #0x10
bhs scan_done
lsls r3, r4, #2
add r3, r1
ldr r3, [r3]
movs r2, #7
col_loop:
movs r7, #1
lsl r7, r7, r2
tst r3, r7
beq col_next
lsls r7, r4, #3
adds r7, r2
movw r6, #{FN_SRC_MAP & 0xffff}
movt r6, #{FN_SRC_MAP >> 16}
ldrb r6, [r6, r7]
cbz r6, not_fn
movs r9, #1
not_fn:
cmp r5, #0x10
bhs col_next
movw r6, #{RAM_SLOT_TO_IDX & 0xffff}
movt r6, #{RAM_SLOT_TO_IDX >> 16}
strb r7, [r6, r5]
adds r5, #1
col_next:
subs r2, #1
bhs col_loop
adds r4, #1
b row_loop
scan_done:
movw r6, #{RAM_FN_STATE & 0xffff}
movt r6, #{RAM_FN_STATE >> 16}
strb r9, [r6]
movw r6, #{RAM_SLOT_N & 0xffff}
movt r6, #{RAM_SLOT_N >> 16}
strb r5, [r6]
@ ---- clear new_active bitmap (sp+0..sp+0xF)
movs r4, #0
movs r6, #0
new_clr:
strb r6, [sp, r4]
adds r4, #1
cmp r4, #0x10
blo new_clr
@ ---- per-slot layer-2 translation
movs r5, #0
@ ---- loop bound lives in r4, NOT r2.  2026-12-04 crash forensics: r2 is a pure
@      scratch register for every helper in the body - FUN_00044550 uses it as the
@      report pointer (0x2000158C), resolve_dst / mark_new_active / was_active all
@      clobber it too.  With the bound in r2 the "cmp r5, r2" loop never exited,
@      r5 ran up to 0xC848 and "strb.w rX,[fp,r5]" walked past the top of RAM
@      (fp+0xC848 == 0x20010000 -> IMPRECISERR, then a smashed return address ->
@      IACCVIOL with PC = fp = 0x200037B8).  r4 is preserved by call_44550_safe
@      (call_44550_safe pushes r3..r11 plus lr) and untouched by the loop body.
movw r2, #{RAM_SLOT_N & 0xffff}
movt r2, #{RAM_SLOT_N >> 16}
ldrb r4, [r2]
slot_loop:
cmp r5, r4
@ explicit .w: the loop body outgrew the 16-bit reach; letting keystone promote
@ a 16-bit conditional on its own leaves its address bookkeeping 4 bytes short,
@ so the bl FUNC_00044550 inside call_44550_safe lands on 0x44554 and skips the
@ factory push of r4-r6+lr, unbalancing the stack on return.
bhs.w slot_done
movw r6, #{RAM_SLOT_TO_IDX & 0xffff}
movt r6, #{RAM_SLOT_TO_IDX >> 16}
ldrb r7, [r6, r5]
cmp r7, #0xff
beq.w slot_next
@ matrix Fn source -> swallow
movw r6, #{FN_SRC_MAP & 0xffff}
movt r6, #{FN_SRC_MAP >> 16}
ldrb r6, [r6, r7]
cbz r6, try_layer2
movs r6, #{GPIO_FN_KEYCODE}
strb r6, [r11, r5]
b slot_next
try_layer2:
movw r6, #{TARGET_TABLE & 0xffff}
movt r6, #{TARGET_TABLE >> 16}
ldrb r6, [r6, r7]
cmp r6, #{MEDIA_SLOT_MIN}
bhs media_target
@ ---- no explicit second-layer entry (target == 0) -> the Fn layer of this key
@      is EMPTY, so it must be blocked.  2026-12-04 hardware (user report): the
@      old fallback re-read the layer-0 code from 0x4A6FA and, when that code
@      was a media slot (0xF0..0xFE), re-emitted the very same media action.
@      Result: a key whose layer 1 is media and whose layer 2 is empty kept
@      firing in the Fn layer instead of doing nothing.
@      The layer-0 code is still loaded below, but only so l2_swallow can keep
@      the modifier range 0xE0..0xE7 passing (otherwise Fn+Ctrl breaks).
cbnz r6, l2_hot_key
@ target == 0: layer-2 undefined. Only Fn matters (user rule 2026-12-05: the
@ FnLock state must NOT change the result). With Fn held the selective
@ l2_swallow keeps Esc / Del / F1..F12 / modifiers on the factory path and
@ swallows everything else, so no unexpected key is emitted.
cmp r9, #0
beq.w slot_next
movw r6, #{G24_KEYCODE_TABLE & 0xffff}
movt r6, #{G24_KEYCODE_TABLE >> 16}
ldrb r6, [r6, r7]
b l2_swallow
l2_hot_key:
@ hotkey layer: Fn is required in BOTH FnLock states (user rule 2026-12-05:
@ hotkeys always behave like the "FnLock off" case; FnLock only affects media).
cmp r9, #0
beq.w slot_next
cmp r6, #0x04
blo.w slot_next
cmp r6, #0xe7
bhi.w slot_next
@ ---- hotkey target: swallow first layer, emit target on press edge
movs r3, #{GPIO_FN_KEYCODE}
strb r3, [r11, r5]
movw r2, #{MODS_TABLE & 0xffff}
movt r2, #{MODS_TABLE >> 16}
ldrb r2, [r2, r7]
orrs r8, r8, r2
mov r3, r7
bl mark_new_active
mov r3, r7
bl was_active
bne slot_next
mov r0, r6
movs r1, #0
bl call_44550_safe
b slot_next
media_target:
@ ---- media target: which layer does it belong to?
@      With Fn held it is the second-layer slot the profile asked for (target).
@      Without Fn the layer-0 code is the truth: only a genuine layer-1 media
@      key (0x4A6FA[idx] in 0xF0..0xFE) may pass.  2026-12-04 hardware: MC6
@      (0xC6 -> 0x48) and M90 (0x90 -> 0x49) have a media-only fn_hotkey but a
@      plain layer-0 code; the old "target >= 0xF0 -> try_media" test fired on
@      the FIRST layer, swallowed the key as 0xDF and emitted a made-up dst -
@      that is the "unknown HID" seen on the host before the crash.
cmp r9, #0
bne try_media
@ no Fn -> the LAYER-0 code is the truth (2026-12-05 fix: the old code reloaded
@ the layer-2 target here, so layer1=volume- / layer2=brightness- always
@ emitted brightness-, with or without Fn).
movw r6, #{G24_KEYCODE_TABLE & 0xffff}
movt r6, #{G24_KEYCODE_TABLE >> 16}
ldrb r6, [r6, r7]
cmp r6, #{MEDIA_SLOT_MIN}
blo slot_next
cmp r6, #{MEDIA_SLOT_MAX}
bhi slot_next
b try_media
l2_swallow:
@ ---- Fn held, but this key has NO second-layer definition (target == 0).
@      Two groups must be LEFT TO THE FACTORY (2026-12-04 user request:
@      keep Fn+Esc / Fn+Del / Fn+F1..F12 on the factory path, do not take over):
@        Esc 0x29        -> factory 0x414F8 rewrites it to 0xB5 (FnLock toggle
@                            via the 0xB5..0xC8 private range)
@        F1..F12 0x3A..0x45 -> factory 0x41524 passes them through untouched
@        Del 0x4C        -> factory 0x41516 rewrites it to 0xFE (no output)
@      Writing 0xDF here instead would forge the factory Fn key code: 0x44550
@      turns 0xDF into report[1] bit7, i.e. a fake Fn-held flag on the wire.
@      Everything outside these ranges is still swallowed (otherwise the factory
@      emits bare F1..F12 out of 0x414E2's tbb, which is the duplicate-key bug).
cmp r6, #0x29
beq slot_next
cmp r6, #0x4c
beq slot_next
cmp r6, #0x3a
blo l2_mod_gate
cmp r6, #0x45
bls slot_next
l2_mod_gate:
cmp r6, #{MOD_KEY_MIN}
blo l2_do_swallow
cmp r6, #{MOD_KEY_MAX}
bhi l2_do_swallow
b slot_next
l2_do_swallow:
movs r6, #{GPIO_FN_KEYCODE}
strb r6, [r11, r5]
b slot_next
try_media:
cmp r6, #{MEDIA_SLOT_MAX}
bhi slot_next
subs r6, #{MEDIA_SLOT_MIN}
@ ---- Android layer-1 media keys stay on the factory-native path.
@      2026-12-04 hardware: with this cave swallowing the slot as 0xDF, the
@      Android side stopped acting on slot 6's usage (0x0224 AC Back) while
@      slots 7..9 kept working. 0xDF is NOT a neutral sentinel - it is the
@      factory Fn key code (0x44672), so the packet carried report[1] bit7=1
@      for the whole hold, and Android is the layer-1 host that honours it.
@      Fix: leave local_98 untouched for Android layer-1, exactly like the
@      build that worked - the factory press dispatch calls
@      FUN_00044550(0xF6..) and the 0x44550 entry cave translates it with the
@      same tables (0x4B240 for slots 6..9). Only Win (0x200001FC == 0) and
@      the Android Fn combinations (wiped to 0xFE at 0x415FE) come here.
movw r3, #{G24_MODE_FLAG & 0xffff}
movt r3, #{G24_MODE_FLAG >> 16}
ldrb r3, [r3]
cbz r3, media_cave
cmp r9, #0
beq slot_next
media_cave:
mov r0, r6
bl resolve_dst
mov r10, r0               @ dst survives the helper call (callee-saved)
media_dst_done:
cmp r10, #0
beq slot_next
@ ---- Win slots 6..9 with Fn held: hand the MEDIA SLOT CODE (0xF6..0xF9) to
@      FUN_00044550, exactly like a layer-1 media key, so the 0x44550 entry
@      cave (0x4BC00) does the translation and the FnLock check in ONE place:
@        r0 in 0xF0..0xFE -> slot 6..9 + Win -> ip = slot+0x3C (0x42..0x45)
@        then 0x20000204 bit3 (FnLock) -> set report[1] bit7 + dirty|1
@      2026-12-04 hardware: the previous build wrote 0x42..0x45 into local_98
@      instead. 0x42 is not in 0xF0..0xFE, so the entry cave did
@      `beq 0x4BCCC` and skipped the FnLock branch entirely -> the packet was
@      always a bare F9..F12 no matter which side FnLock was on.
@      Do NOT write 0x42..0x45 here and do NOT leave local_98: the factory
@      0x41516 filter rewrites 0xF0..0xFE to 0xFE whenever Fn is held.
@ 2026-12-05: unconditional handoff. Slots 6..9 always pass 0xF0+slot to the
@ 0x44550 entry cave; that cave decides F9..F12 vs media from the lock bit
@ alone (Fn and the Win/Android flag do not participate).
cmp r6, #{L2_FKEY_SLOT_LO}
blo l2_media_emit
cmp r6, #{L2_FKEY_SLOT_HI}
bhi l2_media_emit
adds r10, r6, #{MEDIA_SLOT_MIN}
b l2_media_emit
l2_media_emit:
@ ---- swallow first layer, emit Consumer code on press edge
movs r2, #{GPIO_FN_KEYCODE}
strb r2, [r11, r5]
mov r3, r7
bl mark_new_active
mov r3, r7
bl was_active
bne slot_next
cmp r6, #3
beq mic_press
mov r0, r10
movs r1, #0
bl call_44550_safe
b slot_next
mic_press:
movw r3, #{REPORT_CONSUMER & 0xffff}
movt r3, #{REPORT_CONSUMER >> 16}
movs r2, #0x{MIC_USAGE & 0xff:02X}
strb r2, [r3]
movs r2, #0
strb r2, [r3, #1]
movw r2, #{DIRTY_FLAG & 0xffff}
movt r2, #{DIRTY_FLAG >> 16}
ldrb r2, [r2]
movs r6, #2
orrs r2, r6
movw r3, #{DIRTY_FLAG & 0xffff}
movt r3, #{DIRTY_FLAG >> 16}
strb r2, [r3]
b slot_next
slot_next:
adds r5, #1
b slot_loop
@ ---- hotkey modifier keys: diff against prev_mods, emit press/release
slot_done:
movs r3, #0
mod_loop:
cmp r3, #4
bhs mod_store
movs r2, #1
lsls r2, r2, r3
mov r5, r8
ands r5, r2
movw r4, #{RAM_PREV_MODS & 0xffff}
movt r4, #{RAM_PREV_MODS >> 16}
movs r6, r5
ldrb r4, [r4]
ands r4, r2
cmp r6, r4
beq mod_next
cmp r3, #0
bne mod_bit1
movs r6, #0xe0
b mod_emit
mod_bit1:
cmp r3, #1
bne mod_bit2
movs r6, #0xe2
b mod_emit
mod_bit2:
cmp r3, #2
bne mod_bit3
movs r6, #0xe3
b mod_emit
mod_bit3:
movs r6, #0xe1
mod_emit:
movs r1, #1
cbz r5, mod_call
movs r1, #0
mod_call:
mov r0, r6
bl call_44550_safe
mod_next:
adds r3, #1
b mod_loop
mod_store:
@ ---- release pass: prev_active bit set but new_active bit clear
movs r7, #0
rel_loop:
cmp r7, #0x80
bhs rel_done
mov r3, r7
bl was_active
beq rel_next
mov r2, r7
lsrs r2, #3
add r3, sp, r2
movs r2, r7
ands r2, #7
movs r6, #1
lsls r6, r6, r2
ldrb r3, [r3]
tst r3, r6
bne rel_next
@ reconstruct code for this idx
movw r6, #{TARGET_TABLE & 0xffff}
movt r6, #{TARGET_TABLE >> 16}
ldrb r6, [r6, r7]
@ same fallback as the press pass: no second-layer target -> layer-0 code
@ (the Fn twin of a layer-0 media key marked exactly that slot active)
cbnz r6, rel_have_tgt
movw r6, #{G24_KEYCODE_TABLE & 0xffff}
movt r6, #{G24_KEYCODE_TABLE >> 16}
ldrb r6, [r6, r7]
rel_have_tgt:
cmp r6, #{MEDIA_SLOT_MIN}
bhs rel_media
mov r0, r6
movs r1, #1
bl call_44550_safe
b rel_next
rel_media:
subs r6, #{MEDIA_SLOT_MIN}
cmp r6, #3
beq rel_mic
@ ---- release mirrors press: same dst -> FUN_00044550.
@      Win slots 6..9 never reach this pass: with Fn they are handed to the
@      factory (which owns their press/release), without Fn the 0x44550 entry
@      cave handles them, so prev_active never carries their bit.
rel_emit_dst:
mov r0, r6
bl resolve_dst
mov r10, r0
@ ---- release must mirror the press pass: Win slots 6..9 emit the media slot
@      code (0xF6..0xF9), not the resolved dst, so the 0x44550 entry cave
@      clears report[1] bit7 and sends the matching F9..F12 release.
@ 2026-12-05: release mirrors the unconditional handoff (lock decides in 0x44550)
cmp r6, #{L2_FKEY_SLOT_LO}
blo rel_emit_go
cmp r6, #{L2_FKEY_SLOT_HI}
bhi rel_emit_go
adds r10, r6, #{MEDIA_SLOT_MIN}
rel_emit_go:
mov r0, r10
movs r1, #1
bl call_44550_safe
b rel_next
rel_mic:
movw r3, #{REPORT_CONSUMER & 0xffff}
movt r3, #{REPORT_CONSUMER >> 16}
ldrb r2, [r3]
cmp r2, #0x{MIC_USAGE & 0xff:02X}
bne rel_next
ldrb r2, [r3, #1]
cbnz r2, rel_next
movs r2, #0
strb r2, [r3]
strb r2, [r3, #1]
movw r3, #{DIRTY_FLAG & 0xffff}
movt r3, #{DIRTY_FLAG >> 16}
ldrb r2, [r3]
movs r6, #2
orrs r2, r6
strb r2, [r3]
rel_next:
adds r7, #1
b rel_loop
rel_done:
@ ---- Android: freeze the FnLock state (Android has no FnLock). The factory
@      toggles 0x20000204 bit3 (and its mirrors 0x20000206 / 0x20000230) on
@      Fn+Esc; clearing it once per frame keeps the state pinned at 0 so the
@      media / hotkey results never depend on a FnLock that Android lacks.
movw r3, #0x01fc
movt r3, #0x2000
ldrb r3, [r3]
cbz r3, flk_done
movs r0, #0xf7
movw r3, #0x0204
movt r3, #0x2000
ldrb r2, [r3]
ands r2, r0
strb r2, [r3]
movw r3, #0x0206
movt r3, #0x2000
ldrb r2, [r3]
ands r2, r0
strb r2, [r3]
movw r3, #0x0230
movt r3, #0x2000
ldrb r2, [r3]
ands r2, r0
strb r2, [r3]
flk_done:
@ ---- watchdog (2026-12-05): if NO key is active, clear the media bits the MOD
@      owns (report[1] bits 0..3 = F9..F12, bit7 = virtual Fn, report[8] bit3 =
@      F4). Guards against a lost release edge leaving them stuck.
movs r4, #0
wd_loop:
cmp r4, #0x10
bhs wd_clear
ldrb r6, [sp, r4]
cbnz r6, wd_done
adds r4, #1
b wd_loop
wd_clear:
movw r3, #0x158c
movt r3, #0x2000
ldrb r2, [r3, #1]
mov r1, r2
movs r0, #0x0f
ands r1, r0
ldrb r0, [r3, #8]
ands r0, r0, #0x08
orrs r1, r0
cbz r1, wd_done
movs r0, #0x70
ands r2, r0
strb r2, [r3, #1]
ldrb r2, [r3, #8]
movs r0, #0xf7
ands r2, r0
strb r2, [r3, #8]
movw r3, #0x01f2
movt r3, #0x2000
ldrh r2, [r3]
orrs r2, r2, #1
strh r2, [r3]
wd_done:
@ ---- save new_active -> prev_active, mods -> prev_mods
movs r4, #0
shadow_copy:
ldrb r6, [sp, r4]
movw r3, #{RAM_PREV_ACTIVE & 0xffff}
movt r3, #{RAM_PREV_ACTIVE >> 16}
strb r6, [r3, r4]
adds r4, #1
cmp r4, #0x10
blo shadow_copy
movw r3, #{RAM_PREV_MODS & 0xffff}
movt r3, #{RAM_PREV_MODS >> 16}
strb r8, [r3]
add sp, #0x20
pop.w {{r4, r5, r6, r7, r8, r9, r10, r11, r12, lr}}
@ replay 0x413C4: ldr r1,[pc,#0x200] -> r1 = literal value 0x200001D3
movw r1, #{HOOK_REPLAY_R1 & 0xffff}
movt r1, #{HOOK_REPLAY_R1 >> 16}
movs r4, #1
bx lr
@ ---- helpers (called with r3 = electrical idx; only r0-r2 clobbered,
@ r4-r11 incl. slot counter r5 / code r6 / fn_state r9 preserved)
@ ---- FUN_00044550 tail-jumps to FUN_00043f78 which writes r7/r8/r10/r9
@ (sb/sl/ip/fp).  Incoming r0=code r1=press(0)/release(1); preserve every
@ live register of the cave so rel_loop counter r7 / mods r8 / fn_state r9 /
@ local_98 base r11 survive the call.  Without this the first release pass
@ clears r7 to 0 -> rel_loop never advances -> WDT reset at boot.
call_44550_safe:
push.w {{r3, r4, r5, r6, r7, r8, r9, r10, r11, lr}}
bl #{FUNC_44550}
pop.w {{r3, r4, r5, r6, r7, r8, r9, r10, r11, lr}}
bx lr
mark_new_active:
movs r2, r3
lsrs r2, #3
add r2, sp, r2
movs r0, r3
ands r0, #7
movs r1, #1
lsls r1, r1, r0
ldrb r0, [r2]
orrs r0, r1
strb r0, [r2]
bx lr
was_active:
movs r2, r3
lsrs r2, #3
movw r0, #{RAM_PREV_ACTIVE & 0xffff}
movt r0, #{RAM_PREV_ACTIVE >> 16}
add r0, r2
movs r2, r3
ands r2, #7
movs r1, #1
lsls r1, r1, r2
ldrb r0, [r0]
ands r0, r1
bx lr
@ ---- resolve_dst(slot_idx) -> dst code; shared by press and release so both
@      modes stay symmetric. Win -> G24_DST_TABLE; slots 6..9 with
@ ---- resolve_dst(slot 0..14) -> dst code; shared by press and release
@ Win: G24_DST_TABLE. Android (0x200001FC != 0, slots 6..9): 0x4B240 override.
resolve_dst:
subs r2, r0, #6
cmp r2, #3
bhi rd_win
movw r3, #{G24_MODE_FLAG & 0xffff}
movt r3, #{G24_MODE_FLAG >> 16}
ldrb r3, [r3]
cbz r3, rd_win
movw r3, #{G24_ANDROID_DST_TABLE & 0xffff}
movt r3, #{G24_ANDROID_DST_TABLE >> 16}
ldrb r0, [r3, r2]
bx lr
rd_win:
movw r3, #{G24_DST_TABLE & 0xffff}
movt r3, #{G24_DST_TABLE >> 16}
ldrb r0, [r3, r0]
bx lr
"""


def build_dst_table() -> bytes:
    """槽号→2.4G Consumer code（**Win 侧**真值，来自 gate_d_data.MEDIA_REUSABLE）。

    dst 全量交原厂 FUN_00044550，按值分流（0x44566 起）：
      A0–B4 分支（0x44610）-> 查 Consumer 表 0x4A6B8 -> 写 report[9..10] + dirty|2
                            （标准 HID Consumer usage，Win/Android 通用）
      B5–C8 分支（0x44650）-> 写 report[0x0B] + dirty|8（私有字节，仅 dongle 消费）
    Win 侧一律落在 A0–B4：
      A7=静音 A9=音量− A8=音量+ A1=亮度− A0=亮度+ AA=播放器
      A3=上一轨 A2=下一轨 A6=播放暂停 A4=停止
      槽 6..9（0xF6..0xF9）= 设置/蓝牙/键盘/收藏 = AD/AC/AB/B1
        -> Consumer 0x0224 后退 / 0x0223 主页 / 0x0221 搜索 / 0x022A 书签收藏
    麦克风 0x00BB 在 2.4G Consumer 表无表项，dst 留 0x00，洞内直写 report[9..10]。
    **不要再往 B5–C8 私有段放槽 6..9**：原厂 C5 实测就是「F12 媒体」码，
    C1..C5 是 F8..F12 的媒体序列，与 设置/蓝牙/键盘/收藏 无关；且私有字节经
    0x40FE0..0x4107C 原样进 2.4G 私有报文交给 dongle，键盘侧无法保证效果。
    **Android 侧不用这张表**：槽 6..9 由 G24_ANDROID_DST_TABLE 覆盖成原厂真值
    AD/AC/AB/C5。取证 logs/gateF/g24_win_path.log / _f9f12_tables.log。
    """
    from core import gate_d_data
    table = bytearray([0x00]) * gate_f_storage.G24_DST_TABLE_SIZE
    for slot, (_ble_dst, g24_dst) in gate_d_data.MEDIA_REUSABLE.items():
        if 0 <= slot < len(table):
            table[slot] = g24_dst
    return bytes(table)


# 原厂替换表 0x4A6E2 的 F9/F10/F11/F12 真值 = AD/AC/AB/C5，直接 dump 自
# KC1957_88.bin@0x4A6E2（KC410K_88.bin / WK8855_88.bin 三份完全一致）：
#   3A A7 | 3B A9 | 3C A8 | 3D FE | 3E A1 | 3F A0 | 40 FE | 41 FE | 42 AD | 43 AC | 44 AB | 45 C5
# AD/AC/AB -> Consumer 表 0x4A6B8 idx 0xAD/0xAC/0xAB = 0x0224/0x0223/0x0221（后退/主页/搜索）；
# C5 -> B5–C8 私有 report[0x0B]（实机 = 原厂「F12 媒体」功能）。
# 该表**仅 Android 路径A** 使用（0x41472 cbz：==0 走 Win 路径B）。
# 4 项都会被洞读取（resolve_dst 覆盖槽 6..9），整体 4 字节校验。
G24_ANDROID_SLOT_DSTS = (0xAD, 0xAC, 0xAB, 0xC5)   # 槽 6 / 7 / 8 / 9


def build_android_dst_table() -> bytes:
    """槽 6..9 的 Android 覆盖 dst（原厂 F9..F12 真值 AD/AC/AB/C5）。"""
    return bytes(G24_ANDROID_SLOT_DSTS)


def build_fn_src_map(board, profile=None) -> Tuple[bytes, Tuple[int, ...], Tuple[int, ...]]:
    """按**方案 JSON**的 Fn 来源生成 2.4G Fn 源电气位图；GPIO 源不进表。

    返回 (map_bytes, fn_sources电气地址元组, matrix_slots索引元组)。
    与 BLE 侧共用 :mod:`core.fn_config` 的解析真值，保证两侧定义一致。
    """
    from core import fn_config
    sources = fn_config.sources(profile, board) if profile is not None else ()
    bitmap = bytearray(gate_f_storage.FN_SRC_MAP_SIZE)
    slots: List[int] = []
    for addr in sources:
        if addr == fn_config.GPIO_MARK:   # 0xFF GPIO 源：由 local_98[0]=0xDF 识别
            continue
        idx = gate_f_map.address_to_index(addr)
        if idx is None:
            raise GateFG24Error(f"Fn 源电气地址 0x{addr:X} 无法映射到表索引")
        bitmap[idx] = 1
        slots.append(idx)
    return bytes(bitmap), sources, tuple(slots)


def _check_absolute_bl(code: bytes) -> List[str]:
    """校验洞内唯一的绝对调用 ``bl FUNC_44550`` 真的落在 0x44550。

    keystone 在**后一轮才把 16 位条件跳转提升成 .w** 时，会把已经解算好的
    绝对 ``bl #0x44550`` 位移留在旧布局上 —— 汇编出来的目标会差 2 字节
    （实见 0x44552），而 ``0x44552`` 已越过 ``push.w`` 落在原厂函数体里，
    返回时栈失衡 → HardFault/复位。所有可能超距的分支必须显式写 ``.w``；
    这里再做一次硬校验，任何回归都在构建期报错，不会流到刷机。
    """
    try:
        from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB
    except ImportError:  # pragma: no cover - 打包环境缺 capstone 时跳过
        return []
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    for ins in md.disasm(code, CAVE):
        if ins.mnemonic != "bl":
            continue
        target = ins.op_str.lstrip("#")
        if not target.lower().startswith("0x"):
            continue  # 标签解析：capstone 直接给绝对目标
        addr = int(target, 16)
        if FUNC_44550 - 0x20 <= addr <= FUNC_44550 + 0x20 and addr != FUNC_44550:
            return [f"洞内 bl 目标漂移：0x{ins.address:X} → 0x{addr:X}"
                    f"（应为 0x{FUNC_44550:X}）；把超距条件分支显式写成 .w 后重建"]
    return []


def build(board, profile=None) -> Tuple[G24Layer2Plan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE)
        bl, _ = ks.asm(f"bl 0x{CAVE:X}", HOOK)
    except Exception as exc:  # noqa: BLE001
        return None, [f"2.4G 洞例程汇编失败：{exc}"]
    code, hook = bytes(enc), bytes(bl)
    errs: List[str] = []
    errs.extend(_check_absolute_bl(code))
    if len(hook) != HOOK_SIZE:
        errs.append(f"帧末 hook 长度异常：{len(hook)} ≠ {HOOK_SIZE}")
    if not (CAVE_RANGE[0] <= CAVE and CAVE + len(code) <= CAVE_RANGE[1]):
        errs.append(f"洞区 0x{CAVE:X}..0x{CAVE+len(code):X} 不在用户给定第二段内")
    if CAVE < FN_SRC_MAP + gate_f_storage.FN_SRC_MAP_SIZE:
        errs.append("洞区与 Fn 源位图重叠")
    if gate_f_storage.G24_DST_TABLE + gate_f_storage.G24_DST_TABLE_SIZE > CAVE:
        errs.append("转换表与洞区重叠")
    if (G24_ANDROID_DST_TABLE + len(G24_ANDROID_SLOT_DSTS)
            > gate_f_storage.FN_SRC_MAP):
        errs.append("Android 覆盖表与 Fn 源位图重叠")
    if errs:
        return None, errs
    try:
        fn_map, sources, slots = build_fn_src_map(board, profile)
    except GateFG24Error as exc:
        return None, [str(exc)]
    return G24Layer2Plan(code, hook, build_dst_table(), build_android_dst_table(),
                         fn_map, sources, slots), []


def apply(orig: bytes, plan: G24Layer2Plan) -> bytes:
    actual = bytes(orig[HOOK:HOOK + len(HOOK_EXPECT)])
    if actual != HOOK_EXPECT:
        raise GateFG24Error(
            f"帧末 hook 0x{HOOK:X} 前置字节不匹配，拒绝改写"
            f"（实际 {actual.hex(' ')}，期望 {HOOK_EXPECT.hex(' ')}）")
    for off, data, label in plan.regions():
        if off == HOOK:
            continue
        if any(b != 0xFF for b in orig[off:off + len(data)]):
            raise GateFG24Error(f"{label} @0x{off:X} 非全 FF，拒绝改写")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: G24Layer2Plan,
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
    first = list(md.disasm(bytes(patched[HOOK:HOOK + 4]), HOOK))
    if not first or first[0].mnemonic != "bl" or \
            first[0].op_str.lstrip("#").lower() != f"0x{CAVE:x}":
        issues.append(f"帧末 hook BL 回读异常（应为 bl #{CAVE:X}，实际 "
                      f"{first[0].mnemonic if first else '?'} {first[0].op_str if first else ''}）")
    return issues


def report_lines(plan: G24Layer2Plan) -> List[str]:
    src = ", ".join(f"0x{s:X}" for s in plan.fn_sources) or "（无）"
    slots = ", ".join(str(s) for s in plan.matrix_slots) or "（无矩阵源）"
    return [
        f"2.4G 帧末单洞 @0x{CAVE:X}({len(plan.code)}B) ← hook 0x{HOOK:X}(4B BL)",
        "扫描循环 0x411DA..0x413C0 全程不插洞；只在扫描结果 local_84/local_98 上处理",
        f"RAM @0x{RAM_BASE:X}({RAM_WORK_SIZE}B)：fn_state + slot_to_idx[16] + slot_n "
        f"+ prev_active[16] + prev_mods；magic@0x{SHADOW_MAGIC:X}=0x{SHADOW_MAGIC_VALUE:08X} "
        "上电自检清零影子（RAM 随机，防首帧 release pass 误触发）",
        f"FUN_00044550 尾跳 FUN_00043f78 会写 r7/r8/r9/r10/r11；所有直调走 call_44550_safe "
        "（push.w {r3-r11,lr}/pop.w 保护洞活跃寄存器，防 rel_loop 计数器 r7 被清零而死循环）",
        f"Fn 源（电气）：{src}；矩阵源表索引：{slots}；GPIO 由 local_98[0]=0xDF 识别",
        f"帧末洞：遍历 local_84 置位查 FN_SRC_MAP@0x{FN_SRC_MAP:X} 判 Fn + 重建 slot→idx",
        f"逐 slot：Fn 源键→0xDF 吞掉；命中第二层→0xDF 吞掉第一层并在洞内按按下沿直调 "
        f"FUN_00044550@0x{FUNC_44550:X}（热键写 target、媒体写 Consumer code；松开沿发 release）",
        f"修饰键按 MODS_TABLE@0x{MODS_TABLE:X} 与 prev_mods 差分直调 0xE0/0xE2/0xE3/0xE1；"
        "press/release 由 FUN_00043f3c 写 0x2000158C 位图 + 0x200001F2 dirty 标志",
        f"麦克风槽 0xF3 在 2.4G Consumer 表无 0x00BB 表项：洞内直写 report[9..10]=0x00BB "
        f"并置 dirty|2（@0x{REPORT_CONSUMER:X} / 0x{DIRTY_FLAG:X}）",
        f"2.4G dst 表 @0x{G24_DST_TABLE:X}（Win）：{plan.dst_table.hex(' ')}"
        "（A7/A9/A8/A1/A0 + AD/AC/AB/C5 槽6..9 + AA/A3/A2/A6/A4；槽3=0 走洞内直写）",
        f"2.4G 槽6..9 Android 覆盖表 @0x{G24_ANDROID_DST_TABLE:X}："
        f"{plan.android_dst_table.hex(' ')}（原厂 0x4A6E2 真值 AD/AC/AB/C5）",
        "媒体功能分支（原厂 FUN_00041180 替换表 0x4A6E2）：已剥离 FnLock(0x200001C7)/Fn(0x200001C8)"
        " 触发状态与 Win 键盘 Fx 回退；触发交配置层（layer0 直出 / fn_hotkey=Fn+）",
        "**第二层（Fn 层）媒体键挂载**（2026-12-04 22:0x）：target==0 且 Fn 按住时，从 2.4G "
        f"键码表 0x{G24_KEYCODE_TABLE:X}（idx 直址，门 D 写入的 layer0 键码）取槽号 —— 即 "
        "「Fn + 某个 layer0 媒体键」= 该媒体键的 Fn 孪生；释放 pass 同款回查，保证成对",
        "Win 槽 6..9（Fn + 0xF6..0xF9）：把 local_98 改写成原厂 F9..F12 键码 0x42..0x45 交回"
        "原厂 Fn 层（0x414E2 tbb 原样放行 → 0x41740 派发 → report[1] bit0..3，注入的 0xDF "
        "再置 bit7），与物理 Fn+F9..F12 逐字节一致；不再直写 0x4B250 的 D 段 usage"
        "（0x00BC/B6/B7/B8 在 2.4G 侧的 dongle 描述符未兑现）",
        "其余槽（Fn+热键 target / Android）仍 dst → FUN_00044550 报告字段："
        "A7/A9/A8/A1/A0/AA/A3/A2/A6/A4→report[9..10] Consumer(dirty|2)；"
        f"槽6..9 取原厂真值 AD/AC/AB/C5（0x{G24_MODE_FLAG:X} 分流，两表同值）："
        "AD/AC/AB→Consumer 0x0224 后退 / 0x0223 主页 / 0x0221 搜索；"
        "C5→私有 report[0x0B]→2.4G 私有报文→dongle 消费",
        "第一层（单独按配置槽）仍由 0x44550 入口洞翻译后再走原厂派发：本洞对 target==0 且无 Fn "
        "的键一律跳过、不动 local_98",
        "target<0x04 / 0xE8..0xEF / 0xFF / dst==0 / 无 Fn → 保持原键码回退",
        "不写回 local_98 非 0xDF 值、不改栈上 r5：彻底绕开原厂替换循环 0xFE 改写",
        "静态通过≠实机生效：需切 2.4G 模式按 Fn+热键抓包确认修饰键与目标键",
    ]
