"""BLE 媒体键洞：slot 3/6-9/10-13 直调原厂消费出口 0x1CC24（2026-12-02）。

**纯静态模块**：只生成字节与静态校验，不连接 J-Link、不刷机。

== 为什么要重构（旧方案的根本缺陷）==
旧方案在 ``FUN_00023700`` 尾部 ``0x23752`` 把标准 Consumer usage 覆写进
``report[5..6]``。只读取证（``logs/gateF/_trace_23700_callers.log``）证明
这条路径产出的并不是 Consumer 报告：

    FUN_00023700: report[1..6]=0xFF，usage 写 report[5..6]
    FUN_0002376C: 0x23790 bl 0x23700  ->  0x23796 把 0x20002ECD 交回上层
    FUN_00024288: 0x2433C blx r2 (r0=0x20002ECD, r1=9)

也就是说 usage 被写进 **9 字节键盘报告的 keycode 槽位**再由 BLE 的
9 字节通道发出，主机不会把它当作 Consumer 控制。用户的判断是对的：
必须"比照原厂发送一样的内容，找到消费出口，传入和原厂一样的参数，
由原厂进行最后消费"。

== 原厂 Consumer 出口 ==
原厂 D 段 ``0x2A400`` 在 ``0x2A4FC..0x2A50A`` 调用 ``0x1CC24``：

    r0 = 0x20001BE0        HID context
    r1 = 5                 report id
    r2 = 2                 data length
    r3 = &usage16          小端 16-bit Consumer usage
    [sp] = [0x20001D6A]    usage page

``0x1CC24`` 内部 ``svc #0xae`` 发送 2 字节标准 Consumer 报告
（取证：``logs/gateF/_trace_dseg_translate.log`` / ``_trace_1cc24_full.log``）。
``0x1CC24`` 的 usage buffer 是 **16-bit**（内部 ``ldrh.w r0,[fp]``），
所以原厂 F9–F12 的 0x00BC/0x00B6/0x00B7/0x00B8 可直接传入。

== 2026-12-02 实机定案：41/51/61/71 出原厂 F9–F12 标准 Consumer ==
槽 6/7/8/9（配置槽码 0xF6/0xF7/0xF8/0xF9，dst 0xFB..0xFE）原先发
AL 类 usage 0x0224/0x0223/0x0221/0x022A，Windows 通用 HID 不识别为
媒体键，实机只见一条无意义 RAW HID。对照 M50（dst 0xF7，usage 0x00B6
即原厂 F10）能出功能，把这 4 槽改成原厂 F9–F12 的 D 段标准 Consumer：
F9(0x42)→D4→0x00BC、F10(0x43)→D5→0x00B6、F11(0x44)→D6→0x00B7、
F12(0x45)→D7→0x00B8。功能仍由配置槽码决定（谁配 0xF6 谁出 F9 功能），
不是写死物理键；只换掉"槽 6..9"这层的 usage 真值。

== 成对性（press / release）==
``0x1CC24`` 只发单次报告，不自带 release。原厂靠"边沿 + FC/FE 影子"让
press 与 release 各走一次 0x2A400。因此本洞必须：

    press   FC in {0xF0,0xF6..0xF9,0xFB..0xFE}
                             -> 调 0x1CC24 发对应（配置派生）usage；
                                同时清零 report[5..6]，避免那条 9 字节
                                键盘报告带着错误 usage（"计算器"）发出
    release FC == 0 且 FE 属于上述集合
                             -> 调 0x1CC24 发 usage=0（标准松开）
    其它                     -> 不调用，report 与返回码完全保持原厂语义

slot 3 麦克风（dst 0xF0）照原厂 F4 实现：原厂 F4 键 0x3D 经替换表
0x2CC78 翻成 0xD1，D 段 0x2A400 把 D1 翻译成 usage 0x00BB 后走同一
0x1CC24 出口。本洞把 0xF0 与 slot 6-9 合并进直调路径，发 usage 0x00BB；
直接填 0xD1 不生效（D 段有 flag 门控 + DSEG_PREV/CUR 影子比较），
故必须在洞里配好原厂参数直调出口。

slot 10-13（dst 0xF6..0xF9）为播放控制（配置槽 0xFA..0xFD，usage
0x0183/0x00B6/0x00B5/0x00CD），与第一层 41/51/61/71 统一走原厂消费出口。
第一层 41/51/61/71（配置槽 0xF6..0xF9，槽号 6..9，dst 0xFB..0xFE）按上节
实机定案发原厂 F9–F12 标准 Consumer。slot 14 停止（dst 0xFA）保持
report[5..6] 覆写路径不变。

== 2026-12-03 新增：槽 6-9 按 Win/Android 标记 0x20001D7B 双模式 ==
原厂在 ``0x1EA64`` 读 ``0x20001D7B`` 分流 F9–F12：flag!=0 时跳过
D4/D5/D6/D7→F6/F7/F8/0xCE 的改写，原键码进入 D 段 ``0x2A400`` 翻成
0x00BC/0x00B6/0x00B7/0x00B8（浏览器后退/主页/搜索/ThinkVantage，即
Windows 侧原厂 F9–F12 标准 Consumer）；flag==0 才把 D4/D5/D6/D7 改成
F6/F7/F8/CE，由 ``0x23716`` 的表A@0x2000212E（idx6/7/8）翻成
0x0224/0x0223/0x0221（Android 返回/主页/搜索）。

== 2026-12-04 关键修正：洞不得接管原厂 F9–F12 ==
原厂物理 F9/F10/F11 在 Android 下写 FC=F6/F7/F8，进 FUN_00023700 由
表A 翻成 0x0224/0x0223/0x0221（返回/主页/搜索）；F12 走 CE 私有通道
出 Alt+Tab。旧洞把 FC=F6/F7/F8 当"配置槽 0xFA..0xFC 的 dst"无条件
覆写 report[5..6] 成 0x0183/0x00B6/0x00B5（播放器/上一轨/下一轨），
**污染了原厂 F9–F11**（用户 2026-12-04 实机证实：原厂 F9 出错误播放器、
F10 出错误上一轨、F11 出错误下一轨，唯独 F12 的 CE 走私有通道未被碰、
Alt+Tab 正确）。用户定案："原厂 F9–F12 不允许定义第二层，你不应该
接管而接管了"。Android 侧 FC=F6/F7/F8/CE 全部交还原厂链路，洞零干预；
Win 侧 2026-12-04 新发现表B idx7/idx8 会把配置槽 0xFB/0xFC（上一轨/
下一轨，dst F7/F8）翻成 0x00E2 静音 / 0x00EA 音量−，故新增 **Win-only**
F7/F8 覆写分支（flag!=0 才写 0x00B6/0x00B5；flag==0 立即退回原厂路径）。
FC=F6 仍零干预（原厂 F9 Android 路径）；F9/FA 覆写保持不变。

**flag 极性由实机钉死**：J-Link 在线采样 ``logs/gateF/ble_osflag_live.log``
在 Win 主机连接态读到 0x01；``0x23228`` 在 host output report 0xAA 时写 1、
``0x2330C`` 在 0xBB 时写 0。故 flag!=0=Win，flag==0=Android。
2026-12-03 首版把极性写反（cbz 选 Win 值）导致 Win/Android 功能混乱，
本版改为 **cbnz r1 选 Win 值，flag==0 走 Android**。
Android 媒体层真值 2026-12-04 12:50 实机钉死（hid_codes.csv 前4键=原厂 F9-F12
媒体层正确效果，用户要求 41/51/61/71 逐字节一致）：
F9=0x0224 / F10=0x0223 / F11=0x0221（Consumer report[5..6]），
F12=LeftAlt+Tab（标准键盘接口 E2+2B，由门F洞注入键码数组，非 Consumer）。
历史错误：曾把前三值写成 0x0183/0x00B6/0x00B5（播放器/上一轨/下一轨）、
把 F12 写成 Consumer 0x022A（收藏夹）——均与日志前4键不符，已废止。
取证：hid_codes.csv / dump_usage_tables.log 表A idx6/7/8 /
ble_osflag_probe.log / ble_flag_writer.log。
flag 用 r1（洞口读 FC/FE 后空闲、do_call 设 r1=5 前）现读现用，不新增
寄存器：push 仍 8 个(32B)+sub sp,#8=40B，调用 0x1CC24(svc #0xae) 时
SP 保持 8 字节对齐。2026-12-03 曾扩到 9 寄存器(36B)+8=44B 破坏对齐→
SoftDevice 复位重启，已废止；栈参数（[sp]=usage page）不变。

== 架构红线 ==
- 洞在 ``FUN_00023700`` 尾部，不在扫描循环内；不读扫描硬件；
- 不碰门 E 配置表 0x2E100、不写诊断 RAM；
- 不改 FC/FE（保留原厂边沿抑制与 FC/FE 影子比较）；
- 洞尾精确复现 ``movs r2,#0; strb r2,[r0]; strb r2,[r0,#7]; bx lr``；
  洞内只 push/pop 通用寄存器并保存 lr，绝不 pop 到 pc（lr 保持
  FUN_0002376C 的返回地址）；
- 2.4G 侧不动。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple

from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

from core import gate_f_storage

HOOK_ADDR = 0x23752
HOOK_SIZE = 4
HOOK_EXPECT = bytes.fromhex("00 22 02 70")   # movs r2,#0; strb r2,[r0]
RETURN_ADDR = None                            # 洞尾直接 bx lr（返回 FUN_0002376c 调用者）

CAVE_BASE = 0x2EC00
CAVE_END = 0x2EE00                            # 第一段 BLE 区（2026-12-03 从 0x4BE00 迁入）

MEDIA_REPORT = 0x200020FC                     # FC，门 F BLE 洞写入地址
MEDIA_FE = 0x200020FE                         # FE，原厂 FC->FE 影子
HID_CONTEXT = 0x20001BE0                      # 原厂 0x1CC24 的 HID context
USAGE_PAGE_RAM = 0x20001D6A                   # 原厂 usage page
CONSUMER_SEND = 0x1CC24                       # 原厂 Consumer 最终消费出口（svc #0xae）
REPORT_ID = 5                                 # 原厂 Consumer report id
USAGE_LEN = 2                                 # 16-bit usage
REPORT_USAGE_OFF = 5                          # 9 字节键盘报告里的 usage 槽（仅覆写路径用）

# 2026-12-03：BLE Win/Android 模式标记。原厂在 0x1EA64 读它分流 F9–F12，
# 在 0x23716 读它切两张 usage 表（flag==0->表A@0x2000212E，
# flag!=0->表B@0x20002122）。极性由 J-Link 在线采样 + host output report
# 0xAA(写1)/0xBB(写0) 取证钉死（ble_osflag_live.log / ble_osflag_timing_probe.log）：
#   flag!=0(0x01) -> Win：0x1EA64 不改写 D4–D7，D 段翻出
#                       0x00BC/0x00B6/0x00B7/0x00B8（原厂 F9–F12）
#   flag==0       -> Android：实机（hid_codes.csv 2026-12-04）四功能为
#                       0x0183/0x00B6/0x00B5/0x022A（见 ANDROID_USAGES）
# 首版曾把极性写反导致 Win/Android 混乱，2026-12-03 22:xx 纠正。
OS_FLAG = 0x20001D7B
# Android 侧媒体层功能真值（配置槽 0xF6..0xF9 / dst 0xFB..0xFE）。
# 2026-12-04 12:50 hid_codes.csv：日志前 4 键是原厂物理 F9–F12 的媒体层
# 正确效果，用户要求 41/51/61/71 与之逐字节一致：
#   第 1 键 F9  -> 0x0224 浏览器后退 Back   (Consumer report[5..6] = 24 02)
#   第 2 键 F10 -> 0x0223 浏览器主页 Home   (Consumer report[5..6] = 23 02)
#   第 3 键 F11 -> 0x0221 浏览器搜索 Search (Consumer report[5..6] = 21 02)
# 这三键走本洞 report[5..6] 原生 Consumer 出口，值改对即与日志逐字节一致。
#
# 第 4 键 F12 -> LeftAlt+Tab 是**标准键盘接口**（日志设备
# {884b96c3...} 键盘 HID，扫描码 E2 LeftAlt + 2B Tab），不是 Consumer。
# 本洞位于键盘组装 0x23C16 之后，来不及注入键盘报告；故 0xFE 的 Android
# 分支让出 Consumer 通道（直接 skip_call，不发任何 usage），Alt+Tab 由
# 门 F 洞 @0x1ECC8 在扫描帧末注入键码数组 0xE2+0x2B 实现。
# 前三值来自原厂表A idx6/7/8（dump_usage_tables.log），非推测。
ANDROID_USAGES: Dict[int, int] = {
    0xFB: 0x0224,   # 槽 6 <- 原厂 F9  浏览器后退 Back（表A idx6）
    0xFC: 0x0223,   # 槽 7 <- 原厂 F10 浏览器主页 Home（表A idx7）
    0xFD: 0x0221,   # 槽 8 <- 原厂 F11 浏览器搜索 Search（表A idx8）
}

# dst -> 16-bit Consumer usage（门 D 真值；全部 10 槽统一定义）
# 2026-12-02 实机定案：41/51/61/71 配配置槽 0xF6/0xF7/0xF8/0xF9
# （槽 6/7/8/9，dst 0xFB/0xFC/0xFD/0xFE），原来发 AL 类 usage
# 0x0224/0x0223/0x0221/0x022A —— Windows 通用 HID 不识别为媒体键，
# 实机只看到一条无意义 RAW HID。M50（dst 0xF7）能出功能是因为它的
# usage 0x00B6 是标准 Consumer。故把这 4 槽改为原厂 F9–F12 的 D 段
# 标准 Consumer usage（0x2A400 翻译：D4→0xBC / D5→0xB6 / D6→0xB7 /
# D7→0xB8），与 M50 同类，Windows 通用驱动直接识别。
# 功能仍由配置槽码决定（谁配 0xF6 谁就出 F9 功能），不是写死物理键；
# 只是把"槽 6"这层的 usage 真值从 AL 类换成原厂 F9 的标准值。
OVERRIDES: Dict[int, int] = {
    0xF0: 0x00BB,   # 槽 3 麦克风开关（原厂 F4：0x3D→0xD1→D 段 0xBB）
    0xF6: 0x0183,   # 槽 10 播放器
    0xF7: 0x00B6,   # 槽 11 上一轨
    0xF8: 0x00B5,   # 槽 12 下一轨
    0xF9: 0x00CD,   # 槽 13 播放/暂停
    0xFA: 0x00B7,   # 槽 14 停止
    0xFB: 0x00BC,   # 槽 6 ← 原厂 F9  浏览器后退（D4→0xBC）
    0xFC: 0x00B6,   # 槽 7 ← 原厂 F10 浏览器主页（D5→0xB6）
    0xFD: 0x00B7,   # 槽 8 ← 原厂 F11 浏览器搜索（D6→0xB7）
    0xFE: 0x00B8,   # 槽 9 ← 原厂 F12 ThinkVantage（D7→0xB8）
}

# 直调原厂 0x1CC24 的 dst 集合（请勿在别处复制此表）：
#   0xF0 槽3 麦克风；0xFB..0xFE 槽6..9（原厂 F9..F12 功能层）。
# 照原厂 D 段的干净消费出口实现（走 0x1CC24）。功能由配置槽码决定，
# 具体 usage 真值见 OVERRIDES（槽 6..9 为原厂 F9..F12 标准 Consumer）。
DIRECT_CALL_DSTS: Tuple[int, ...] = (
    0xF0, 0xFB, 0xFC, 0xFD, 0xFE,
)
# 2026-12-04 定案：FC=F6/F7/F8 是原厂 F9/F10/F11 Android 路径（表A 出
# 返回/主页/搜索），Android 洞零干预；用户明确"原厂 F9–F12 不允许定义
# 第二层、不该接管"。2026-12-04 Win fix 追加：Win 表B idx7/idx8 会把
# 配置槽 0xFB/0xFC 的上一轨/下一轨 dst F7/F8 错翻为静音/音量−，故 F7/F8
# 仅在 Win(flag!=0) 分支覆写为 0x00B6/0x00B5，Android 仍零干预。
# 常规覆写保留 dst F9/FA（配置槽 0xFD/0xFE 播放暂停/停止）。
REPORT_OVERRIDE_DSTS: Tuple[int, ...] = (0xF9, 0xFA)
# Win-only report 覆写：上一轨/下一轨（修 Win 表B 错码），不进 REPORT_OVERRIDE_DSTS
WIN_ONLY_OVERRIDE_DSTS: Tuple[int, ...] = (0xF7, 0xF8)

PROTECTED_START = 0x78000
CAVE_RANGE = gate_f_storage.CAVE_FIRST_FIRST, gate_f_storage.CAVE_FIRST_END


class BleMediaUsageError(ValueError):
    """BLE 媒体键洞结构性错误。"""


@dataclass(frozen=True)
class BleMediaUsagePlan:
    code: bytes
    hook: bytes

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        return (
            (CAVE_BASE, self.code, "BLE 媒体原厂消费出口洞"),
            (HOOK_ADDR, self.hook, "BLE 报告生成尾部 hook"),
        )


# keystone 只接受 ASCII 注释。
# 洞入口 r0 = 报告缓冲指针（FUN_00023700 参数），lr = FUN_0002376C 的返回地址。
# 栈布局：push 8 regs(32B) + sub sp,#8 => [sp]=usage page, [sp+4]=usage16。
# 0x1CC24 内部 push.w 9 regs(36B)+sub sp,#0x1c(28B)=0x40，其 [sp+0x40] 正是
# 调用者的 [sp]，因此 usage page 参数位置与原厂 0x2A506 完全一致。
_ASM = f"""
push {{r0, r1, r2, r3, r4, r5, r6, lr}}
sub sp, #8
mov r6, r0                          @ r6 = report ptr (keep across call)
movs r5, #0                         @ r5 = call flag (0 = no call)
movs r4, #0                         @ r4 = usage (0 = release)

movw r1, #0x{MEDIA_REPORT & 0xffff:04x}
movt r1, #0x{MEDIA_REPORT >> 16:04x}
ldrb r2, [r1]                       @ r2 = FC
ldrb r3, [r1, #2]                   @ r3 = FE

@ read BLE Win/Android OS flag 0x20001D7B into r1 (!=0=Win, 0=Android).
@ r1 is free after reading FC/FE and before do_call sets r1=5; keep push at
@ 8 regs (32B)+sub sp,#8 = 40B so SP stays 8-byte aligned for svc #0xae.
movw r1, #0x{OS_FLAG & 0xffff:04x}
movt r1, #0x{OS_FLAG >> 16:04x}
ldrb r1, [r1]

@ 2026-12-04 12:40 fix: Android and Win F9-F12 use DIFFERENT final sinks.
@ Factory 0x1EA64: Win (flag!=0) keeps D4-D7 -> D-seg 0x2A400 -> 0x1CC24
@ (standard Consumer); Android (flag==0) rewrites D4-D7 to F6/F7/F8/CE ->
@ FC gate -> FUN_00023700 tableA -> report[5..6] -> 9-byte channel
@ (live Android F9=0x0224 = tableA idx6, see recheck_96f905_android.csv).
@ Old cave had two bugs: (1) it called the Win sink 0x1CC24 for Android too;
@ (2) press_common zeroed report[5..6] that FUN_00023700 had just filled,
@ hence all-empty 10 00 00 captures. New: Android branch writes usage
@ directly into report[5..6] (this function's native sink), no 0x1CC24 call
@ and no report clear; Win branch unchanged (clear + direct 0x1CC24 call).
@ 2026-12-04: FC=0xF6/F7/F8 are FACTORY F9/F10/F11 Android path ->
@ table A emits 0x0224/0x0223/0x0221 into report[5..6]. Never override.
@ Only config slots 0xFD..0xFE (dst 0xF9/0xFA) keep report override path.
@ 2026-12-04 Win fix: dst F7/F8 (config slot 11/12 = prev/next track) fall back
@ to factory Win tableB idx7/idx8 = 0x00E2 mute / 0x00EA vol-down (wrong).
@ Win (flag!=0 / r1!=0): override report[5..6] with 0x00B6/0x00B5.
@ Android (flag==0): FC=F7/F8 are factory F10/F11 tableA path -> leave untouched.
movs r0, #0xf7
cmp r2, r0
beq ro_f7
movs r0, #0xf8
cmp r2, r0
beq ro_f8
movs r0, #0xf9
cmp r2, r0
beq ro_f9
movs r0, #0xfa
cmp r2, r0
beq ro_fa
b check_direct
ro_f7:
cbnz r1, ro_f7_win
b check_direct                      @ Android: factory tableA owns F7
ro_f7_win:
movw r3, #0x{OVERRIDES[0xF7]:04x}
strh r3, [r6, #{REPORT_USAGE_OFF}]
b skip_call
ro_f8:
cbnz r1, ro_f8_win
b check_direct                      @ Android: factory tableA owns F8
ro_f8_win:
movw r3, #0x{OVERRIDES[0xF8]:04x}
strh r3, [r6, #{REPORT_USAGE_OFF}]
b skip_call
ro_f9:
movw r3, #0x{OVERRIDES[0xF9]:04x}
strh r3, [r6, #{REPORT_USAGE_OFF}]
b skip_call
ro_fa:
movw r3, #0x{OVERRIDES[0xFA]:04x}
strh r3, [r6, #{REPORT_USAGE_OFF}]
b skip_call

check_direct:
@ slot 3 microphone: FC=0xf0 -> factory F4 usage 0x00bb (direct 0x1CC24 both modes)
movs r0, #0xf0
cmp r2, r0
beq press_f0
movs r0, #0xfb
cmp r2, r0
beq press_fb
movs r0, #0xfc
cmp r2, r0
beq press_fc
movs r0, #0xfd
cmp r2, r0
beq press_fd
movs r0, #0xfe
cmp r2, r0
beq press_fe
b check_release

press_f0:
movw r4, #0x{OVERRIDES[0xF0]:04x}
movs r5, #1
b press_common
@ Android: write usage into report[5..6] only (FUN_00023700 native sink).
@ r3 holds FE on entry but is dead on press path; reuse as scratch usage.
press_fb:
cbnz r1, press_fb_win
movw r3, #0x{ANDROID_USAGES[0xFB]:04x}
strh r3, [r6, #{REPORT_USAGE_OFF}]
b skip_call
press_fb_win:
movw r4, #0x{OVERRIDES[0xFB]:04x}   @ Win: F9 browser back
movs r5, #1
b press_common
press_fc:
cbnz r1, press_fc_win
movw r3, #0x{ANDROID_USAGES[0xFC]:04x}
strh r3, [r6, #{REPORT_USAGE_OFF}]
b skip_call
press_fc_win:
movw r4, #0x{OVERRIDES[0xFC]:04x}   @ Win: F10 browser home
movs r5, #1
b press_common
press_fd:
cbnz r1, press_fd_win
movw r3, #0x{ANDROID_USAGES[0xFD]:04x}
strh r3, [r6, #{REPORT_USAGE_OFF}]
b skip_call
press_fd_win:
movw r4, #0x{OVERRIDES[0xFD]:04x}   @ Win: F11 browser search
movs r5, #1
b press_common
press_fe:
cbnz r1, press_fe_win
@ 2026-12-04: slot9 Android = LeftAlt+Tab is a KEYBOARD report, not Consumer.
@ This cave is after keyboard assembly, so emit nothing here; gate-F cave
@ injects E2+2B into the keycode array before keyboard assembly instead.
b skip_call
press_fe_win:
movw r4, #0x{OVERRIDES[0xFE]:04x}   @ Win: F12 ThinkVantage
movs r5, #1

press_common:
movs r2, #0
strb r2, [r6, #{REPORT_USAGE_OFF}]
strb r2, [r6, #6]
b do_call

check_release:
cmp r2, #0                          @ FC == 0 ?
bne skip_call                       @ FC!=0: nothing to do (press handled above)
movs r0, #0xf0                      @ FE == 0xF0 (microphone release) ?
cmp r3, r0
beq release
@ dst 0xF6..0xFA are report-override path (no paired usage=0 release)
movs r0, #0xfb                      @ FE in 0xFB..0xFE ?
cmp r3, r0
beq release
movs r0, #0xfc
cmp r3, r0
beq release
movs r0, #0xfd
cmp r3, r0
beq release
movs r0, #0xfe
cmp r3, r0
beq release
b skip_call
release:
cbnz r1, release_call               @ Android: factory already cleared report
                                    @ when FC==0; no 0x1CC24 call.
b skip_call
release_call:
movs r5, #1                         @ Win: r4=0 => usage=0 (standard release)

do_call:
cmp r5, #0
beq skip_call
strh r4, [sp, #4]                   @ 16-bit usage buffer
movw r0, #0x{USAGE_PAGE_RAM & 0xffff:04x}
movt r0, #0x{USAGE_PAGE_RAM >> 16:04x}
ldrh r0, [r0]
str r0, [sp]                        @ [sp] = usage page
movw r0, #0x{HID_CONTEXT & 0xffff:04x}
movt r0, #0x{HID_CONTEXT >> 16:04x}
movs r1, #{REPORT_ID}
movs r2, #{USAGE_LEN}
add r3, sp, #4
bl 0x{CONSUMER_SEND:x}              @ factory Consumer consumer, svc #0xae

skip_call:
add sp, #8
pop {{r0, r1, r2, r3, r4, r5, r6, lr}}
@ replay 0x23752: movs r2,#0; strb r2,[r0]; strb r2,[r0,#7]; bx lr
movs r2, #0
strb r2, [r0]
strb r2, [r0, #7]
bx lr
"""


def check_epilogue(code: bytes) -> List[str]:
    """洞尾复现原指令 + bx lr；并静态校验原厂消费出口调用契约。"""
    errs: List[str] = []
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    bx, _ = ks.asm("bx lr", CAVE_BASE + len(code) - 2)
    if not code.endswith(bytes(bx)):
        errs.append("洞尾缺少 bx lr")
    tail8, _ = ks.asm("movs r2, #0\nstrb r2, [r0]\nstrb r2, [r0, #7]",
                      CAVE_BASE + len(code) - 8)
    if bytes(tail8) != code[len(code) - 8:len(code) - 2]:
        errs.append("洞尾缺少原 0x23752 语义复现 movs r2,#0; strb r2,[r0]; strb r2,[r0,#7]")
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
    # report[5] 覆写 strh：4 处覆写(dst F7/F8 Win-only + F9/FA) + 3 处 Android
    # report[5..6] 原生出口(槽 6/7/8；槽9 Alt+Tab 走键盘注入) = 7。
    strh = [i for i in insns if i.mnemonic.startswith("strh") and "#5]" in i.op_str]
    expect_strh = len(REPORT_OVERRIDE_DSTS) + 2 + len(ANDROID_USAGES)
    if len(strh) != expect_strh:
        errs.append(f"report[5] 覆写 strh 数量应为 {expect_strh}，实际 {len(strh)}")
    # slot 3 麦克风 + slot 6-9（原厂 F9..F12）共用 1 处直调原厂出口：恰好 1 处 bl 0x1CC24
    # 所有直调 usage 必须是 16-bit 立即数（含原厂 F4 麦克风 0x00BB）
    # capstone 把 0x0183 规范化为 0x183，故按整数值比较
    movw_vals = set()
    for i in insns:
        if i.mnemonic == "movw" and "#" in i.op_str:
            try:
                movw_vals.add(int(i.op_str.split("#")[1].strip(), 16))
            except ValueError:
                pass
    for dst in DIRECT_CALL_DSTS:
        if OVERRIDES[dst] not in movw_vals:
            errs.append(f"dst 0x{dst:02X} 的配置派生 usage 0x{OVERRIDES[dst]:04X} 未出现在洞里")
    # Android 四值必须作为洞内 movw 常量出现（直接写进 report[5..6]）
    for dst, usage in ANDROID_USAGES.items():
        if usage not in movw_vals:
            errs.append(f"dst 0x{dst:02X} 的 Android usage 0x{usage:04X} 未出现在洞里")
    calls = [i for i in insns if i.mnemonic in ("bl", "blx") and
             f"0x{CONSUMER_SEND:x}" in i.op_str.lower()]
    if len(calls) != 1:
        errs.append(f"调用原厂 0x{CONSUMER_SEND:X} 应恰好 1 处，实际 {len(calls)}")
    # press 清 report[5]/[6]，避免 9 字节键盘报告带错误 usage
    if not any(i.mnemonic == "strb" and "#6]" in i.op_str for i in insns):
        errs.append("缺少 press 时清零 report[6] 的指令")
    # release 必须读 FE
    if not any(i.mnemonic == "ldrb" and i.op_str.endswith("[r1, #2]") for i in insns):
        errs.append("缺少读取 FE@0x200020FE 的指令，无法成对发 release")
    return errs


def build() -> Tuple[BleMediaUsagePlan | None, List[str]]:
    ks = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    try:
        enc, _ = ks.asm(_ASM, CAVE_BASE)
        bw, _ = ks.asm(f"b.w 0x{CAVE_BASE:X}", HOOK_ADDR)
    except Exception as exc:  # noqa: BLE001
        return None, [f"BLE 媒体消费出口洞汇编失败：{exc}"]
    code, hook = bytes(enc), bytes(bw)
    errs: List[str] = []
    if len(hook) != HOOK_SIZE:
        errs.append(f"hook 长度异常：{len(hook)} != {HOOK_SIZE}")
    if CAVE_BASE + len(code) > CAVE_END:
        errs.append(f"洞越界：0x{CAVE_BASE+len(code):X} > 0x{CAVE_END:X}")
    if CAVE_BASE < gate_f_storage.BLE_HOTKEY_CAVE + 0x400:
        errs.append("洞区与第一段 BLE 前序洞（0x2E800..0x2EC00）重叠")
    if not (CAVE_RANGE[0] <= CAVE_BASE and CAVE_END <= CAVE_RANGE[1]):
        errs.append(f"洞不在用户给定第一段 0x{CAVE_RANGE[0]:X}..0x{CAVE_RANGE[1]:X} 内")
    errs.extend(check_epilogue(code))
    if errs:
        return None, errs
    return BleMediaUsagePlan(code, hook), []


def apply(orig: bytes, plan: BleMediaUsagePlan) -> bytes:
    if len(orig) < CAVE_END:
        raise BleMediaUsageError("固件过小，无法覆盖 BLE 媒体消费出口洞")
    if bytes(orig[HOOK_ADDR:HOOK_ADDR + HOOK_SIZE]) != HOOK_EXPECT:
        raise BleMediaUsageError(
            f"报告生成尾部 hook 0x{HOOK_ADDR:X} 前置字节不匹配："
            f"实际 {bytes(orig[HOOK_ADDR:HOOK_ADDR+HOOK_SIZE]).hex(' ')}，"
            f"期望 {HOOK_EXPECT.hex(' ')}")
    if any(b != 0xFF for b in orig[CAVE_BASE:CAVE_BASE + len(plan.code)]):
        raise BleMediaUsageError(f"洞 @0x{CAVE_BASE:X} 非全 FF，拒绝覆盖")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: BleMediaUsagePlan,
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


def report_lines(plan: BleMediaUsagePlan) -> List[str]:
    return [
        f"BLE 媒体消费出口洞 @0x{CAVE_BASE:X}（{len(plan.code)} B），"
        f"hook @0x{HOOK_ADDR:X}（{len(plan.hook)} B：b.w 0x{CAVE_BASE:X}）",
        f"hook 原字节 {HOOK_EXPECT.hex(' ')} = movs r2,#0; strb r2,[r0]，"
        "洞尾原样复现后 bx lr，lr 保持 FUN_0002376c 调用者返回地址",
        "根因：旧方案把 Consumer usage 写进 9 字节键盘报告的 keycode 槽位"
        "（FUN_00023700 → 0x24288 blx r2, r1=9），并非 Consumer 出口",
        f"照原厂 D 段 0x2A400 直调 0x{CONSUMER_SEND:X}："
        f"r0=0x{HID_CONTEXT:X}, r1={REPORT_ID}, r2={USAGE_LEN}, "
        f"r3=&usage16, [sp]=[0x{USAGE_PAGE_RAM:X}]，内部 svc #0xae 发 2 字节标准 Consumer 报告",
        "直调集合 FC in {0xF0,0xFB..0xFE}：slot3 麦克风 0x00BB（原厂 F4）；"
        f"slot6..9 按 BLE Win/Android 标记 0x{OS_FLAG:X} 双模式，且两模式最终消费出口不同（2026-12-04 定案）："
        "flag!=0(Win) 走 D 段 0x2A400 同款标准 Consumer 出口 0x1CC24，"
        "发 0x00BC/0x00B6/0x00B7/0x00B8（原厂 F9..F12）；"
        "flag==0(Android) 槽6/7/8 走本洞所在 FUN_00023700 的原生 report[5..6] 出口（9 字节通道），"
        "写原厂媒体层真值 0x0224/0x0223/0x0221（后退/主页/搜索，与日志前3键逐字节一致），"
        "不调 0x1CC24、不清 report[5..6]（旧版清掉后发空报告 10 00 00）。"
        "槽9 Android=LeftAlt+Tab 是标准键盘接口(E2+2B)，本洞让出 Consumer、由门F洞在键盘组装前注入键码数组。"
        "取证：hid_codes.csv 2026-12-04 12:50 原厂 F9-F12 媒体层实名抓包 + dump_usage_tables.log 表A idx6/7/8。"
        "极性取证：J-Link 在线 Win 态读 0x01 + 0x23228(0xAA写1)/0x2330C(0xBB写0) "
        "+ 0x1EA64 cbnz 分流 + 0x23716 表A/表B 切换 + flash usage 表 0x4A6CE/0x4A6D0/0x4A6D2/0x4A6DA。"
        "usage 由配置槽派生，16-bit 直接传入（0x1CC24 内部 ldrh）",
        "直调 press 发 usage、release（FC=0 且 FE 属直调集合）发 usage=0，成对；"
        "press 同时清零 report[5..6]，杜绝 9 字节键盘报告带出错误 usage",
        "2026-12-04 定案：Android 侧 FC=F6/F7/F8 属原厂 F9/F10/F11 路径，"
        "洞零干预，交还原厂表A 出 0x0224/0x0223/0x0221"
        "（返回/主页/搜索）；F12 的 CE 走私有通道本就没碰，Alt+Tab 保持正确。"
        "2026-12-04 Win fix：dst F7/F8（配置槽 0xFB/0xFC 上一轨/下一轨）"
        "在 Win 表B idx7/idx8 会错成 0x00E2 静音 / 0x00EA 音量−，"
        "故仅 flag!=0 时覆写 report[5..6] 为 0x00B6/0x00B5；Android 立即退回原厂。"
        "dst F9/FA 保留 report[5..6] 覆写（0x00CD/0x00B7）；"
        "原厂静音/音量/亮度与第一层媒体完全保持",
        "洞在报告生成函数尾部，不在扫描循环内；不读扫描硬件、不碰门 E 配置表、"
        "不改 FC/FE、不写诊断 RAM；2.4G 侧不动",
        "静态通过≠实机生效：需刷机按 41/51/61/71（原厂 F9 后退/F10 主页/F11 搜索/F12）抓包确认",
    ]


__all__ = ["BleMediaUsagePlan", "BleMediaUsageError", "HOOK_ADDR", "HOOK_SIZE",
           "HOOK_EXPECT", "CAVE_BASE", "CAVE_END", "MEDIA_REPORT", "MEDIA_FE",
           "HID_CONTEXT", "USAGE_PAGE_RAM", "CONSUMER_SEND", "OVERRIDES",
           "OS_FLAG", "ANDROID_USAGES",
           "DIRECT_CALL_DSTS", "REPORT_OVERRIDE_DSTS", "WIN_ONLY_OVERRIDE_DSTS",
           "build", "apply", "verify", "check_epilogue", "report_lines"]
