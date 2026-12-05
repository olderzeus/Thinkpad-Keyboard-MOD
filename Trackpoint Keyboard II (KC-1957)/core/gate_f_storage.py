"""门 F 第二层表落址与写入范围（只生成，不刷机）。

用户口径（2026-12-01 第 3 点）：
    第二层表放在哪块空闲区属固件写入范围问题，使用我之前给你提供的两部分可用空间。

用户此前给定的两段可用空间（见 `core/gate_e_ble.CAVE_RANGE_FIRST/SECOND`）：
    第一段 0x2E000..0x3DFFF  —— 门 E V7 占用 0x2E000（门控洞）、
                                0x2E100（Fn 配置表）、0x2E300（帧末采集洞）。
    第二段 0x4B000..0x6AFFF  —— 四镜像实测全 FF、零对齐 literal 指向。

**2026-12-03 分区规则（docs/CAVE_LAYOUT_RULES.md）**：洞与配置数据按宿主应用归位，
配置数据在前、洞在后，两模式配置数据独立存储。因此：
    BLE 第二层数据（mods/target/dst）+ BLE 热键洞 → 第一段 0x2E400 起；
    2.4G 第二层数据（mods/target/dst/fnmap）+ 2.4G 洞 → 第二段 0x4B000 起。
三个已实机验证的 BLE 媒体洞（报告门控 / 专用 ID / media usage）已于 2026-12-03
全部迁入第一段：0x2EA00 / 0x2EB00 / 0x2EC00（洞体位置无关、长度与 hook 不变）。
第二段原址 0x4B900 / 0x4BD00 / 0x4BE00 回 FF，释放给 2.4G；专用 ID 洞的 dst
表引用同步到第一段 0x2E600（见 gate_ble_early_map）。

本模块只负责：
1. 固化两段第二层表的落址常量与写入范围（含与保护区 0x78000 的关系）；
2. 校验四份镜像候选区全 FF、长度覆盖、不重叠门 E 洞与设备独有区；
3. 提供「原厂可 copy 的标记组装」数据（第 1 点结论的机器可读形式），
   供门 F 行为层后续生成查表，不在本轮写任何代码洞 / hook。

**只读+数据准备**：不改原厂媒体替换表、不刷机、不接默认生成路径。
事实来源：`docs/GATE_F_SCAN_HID_ANALYSIS.md` §2/3、`logs/gateA/dump_media_tables.txt`、
四镜像 0x4B000..0x6AFFF 全 FF 实测（`logs/GATE_F_L2_CAVE_CHECK.txt`）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple

from core import fwmap, gate_f_map

# ---------------------------------------------------------------------------
# 落址常量：两段空闲区
# ---------------------------------------------------------------------------
# 第一段（BLE 固件之后）：门 E 洞 0x2E000/0x2E100/0x2E300，之后归 BLE 第二层。
CAVE_FIRST_FIRST = 0x2E000
CAVE_FIRST_LAST = 0x3DFFF           # 用户给定上界（含）
CAVE_FIRST_END = CAVE_FIRST_LAST + 1      # 0x3E000
# 第二段（2.4G 固件之后）：2.4G 第二层数据 + 洞；原 BLE 洞暂留区另标注。
CAVE_SECOND_FIRST = 0x4B000
CAVE_SECOND_LAST = 0x6AFFF          # 用户给定上界（含）
CAVE_SECOND_END = CAVE_SECOND_LAST + 1   # 0x6B000

# 第二层表：按电气地址映射的表索引寻址，128 槽。
# 两张独立子表各 128 B（见下方 SUBTABLES）：
#   mods   @ +0x000  位图：bit0=Ctrl bit1=Alt bit2=Win bit3=Shift（与键帽 w/c/a/^ 对应，
#                    顺序按用户键帽行4；注入到两侧修饰路径时按各应用 modifier bit 重排）
#   target @ +0x100  目标单字节，自带类型编码（三段互斥，无需独立 kind 表）：
#                    0x00         = 无定义（整层跳过）
#                    0x04..0xE7   = 热键 HID 键码
#                    0xF0..0xFE   = 媒体槽号（新 15 槽），高 nibble = F
# 判据（BLE hook）：target & 0xF0 == 0xF0 → 媒体；target == 0 → 无定义；其余 → 热键。
# 注意：高 nibble=F 是 BLE 侧判据；2.4G 可复用媒体 dst 是 0xA0..0xA9（A 段），
#       两侧结论不得直接套用，2.4G 实现时须另定判据或改存槽编号。
#
# **2026-12-03 起两模式配置数据独立存储**（此前两模式公用 0x4B000/0x4B100）：
#   BLE：mods @0x2E400 / target @0x2E500 / dst @0x2E600（第一段）；热键洞
#        2026-12-04 由 0x2E800 迁到 0x2F000，0x2E800 仅作数据区终点/全 FF 登记
#   2.4G：mods @0x4B000 / target @0x4B100 / dst @0x4B210，fnmap @0x4B300（第二段）
# 两份数据由同一 profile 生成、内容相同，但物理分置，互不覆盖。

L2_SUB_SIZE = gate_f_map.TABLE_SIZE   # 128

# ---- BLE 第一段（0x2E000..0x3DFFF，门 E 洞之后）----
BLE_L2_BASE = 0x2E400                  # BLE mods
BLE_MODS_TABLE = BLE_L2_BASE           # 0x2E400
BLE_TARGET_TABLE = BLE_L2_BASE + 0x100 # 0x2E500
BLE_DST_TABLE = BLE_L2_BASE + 0x200    # 0x2E600 槽号→BLE dst
BLE_DST_TABLE_SIZE = 16                # 15 槽有效 + 1 保留，按 16 B 对齐
BLE_HOTKEY_CAVE = 0x2E800              # BLE 第二层热键洞（0x2E800 起，预留 0x180 余量）
BLE_L2_END = BLE_HOTKEY_CAVE           # BLE 数据本体 + 保留对齐区的终点

# ---- 2.4G 第二段（0x4B000..0x6AFFF）----
L2_BASE = 0x4B000                      # 2.4G mods（保留旧名，语义收窄为 2.4G 专用）
L2_TOTAL = L2_SUB_SIZE * 2             # 256 B
L2_END = L2_BASE + L2_TOTAL            # 0x4B100
# 槽号→2.4G dst 转换表：dst 是 A 段（0xA0..0xA9），与 BLE 的 F 段不同，绝不共用。
G24_DST_TABLE = L2_BASE + 0x210        # 0x4B210
G24_DST_TABLE_SIZE = 16
# 2.4G 槽 6..9（配置槽 0xF6..0xF9）的 **Android 覆盖表**，4 B，槽 6/7/8/9 各 1 B。
# 原厂替换表 0x4A6E2 对 F9/F10/F11/F12 的真值是 AD/AC/AB/C5——那是 Android
# （0x200001FC != 0）语义：AD/AC/AB 落 Consumer 表 0x4A6B8 得 0x0224/0x0223/0x0221
# （返回/主页/搜索），C5 落私有 report[0x0B]。Win（flag==0）下原厂走特殊码/键盘回退，
# 本方案改用私有功能序号 C2/C3/C4/C5（C1=Win+A 实机锚点，C5=F12 原厂锚点，斜率 1）。
# 洞内按 flag 现读现选，两张表并存，互不覆盖。
G24_ANDROID_DST_TABLE = L2_BASE + 0x240   # 0x4B240
G24_ANDROID_DST_SIZE = 4                  # 槽 6..9 各 1 B
# 2.4G **Windows** 槽 6..9 的原厂 D 段 Consumer usage（u16 x 4）：
#   0x00BC 后退 / 0x00B6 主页 / 0x00B7 搜索 / 0x00B8 ThinkVantage。
# 与 BLE Windows 侧发送的 usage 真值同源（core/ble_media_id.py 槽 6..9，
# 2026-12-02 实机定案：「AL 类 0x0224/0x0223/0x0221/0x022A 在 Windows 不识别，
# 改原厂 F9–F12 的 D 段标准 usage」）。
# 2.4G Consumer 表 0x4A6B8（21 项 A0..B4）**没有 0x00BC**，且 0xBC 当键码会落
# B5–C8 私有分支（report[0x0B]），所以洞内直写 report[9..10]（与麦克风槽同款）。
G24_WIN_USAGE_TABLE = L2_BASE + 0x250     # 0x4B250（已退役：Win 槽6..9 改交原厂 Fn 层，保留空位）
G24_WIN_USAGE_SIZE = 8                    # 4 槽 x u16
# Fn 源电气索引位图：idx=(addr>>4)*8+(addr&0xF)，值 1=该电气键为 Fn 源。
# 由 cfg 的 key_id=0xFF 矩阵键推导（GPIO 源由 P0.6 实时态直读，不进此表）。
FN_SRC_MAP = L2_BASE + 0x300           # 0x4B300
FN_SRC_MAP_SIZE = gate_f_map.TABLE_SIZE  # 128

SUBTABLES: Tuple[Tuple[str, int, str], ...] = (
    ("mods", 0x000, "第二层修饰键位图"),
    ("target", 0x100, "第二层目标统一槽号"),
)

# 保护区：0x78000..EOF 设备独有区零触碰
PROTECTED_START = 0x78000

# 与原厂媒体替换表的关系：本轮只 copy 语义，不改这些表
FACTORY_MEDIA_TABLES: Tuple[Tuple[int, int, str], ...] = (
    (0x2CC78, 32, "BLE 媒体 src→dst"),
    (0x4A6E2, 24, "2.4G 媒体 src→dst"),
    (0x4A6B8, 21, "2.4G Consumer usage"),
)


class StorageError(ValueError):
    """第二层表落址/写入范围错误。"""


@dataclass(frozen=True)
class StorageIssue:
    level: str
    code: str
    message: str


def subtable_offset(name: str) -> int:
    for n, off, _label in SUBTABLES:
        if n == name:
            return L2_BASE + off
    raise StorageError(f"未知子表：{name!r}")


def _all_ff(fw: bytes, base: int, size: int) -> bool:
    return len(fw) >= base + size and all(b == 0xFF for b in fw[base:base + size])


def check_region(fw: bytes) -> List[StorageIssue]:
    """校验两段落址合法：长度覆盖、全 FF、在给定范围内、不碰保护区。

    BLE 区在 0x2E400..0x2E800（第一段），2.4G 区在 0x4B000..0x4B380（第二段）；
    两份配置数据分置、互不重叠。三个 BLE 媒体洞 2026-12-03 已迁入第一段
    0x2EA00/0x2EB00/0x2EC00，其占用区由各洞模块自行校验全 FF，不在本函数范围。
    """
    out: List[StorageIssue] = []
    need = max(L2_END, BLE_L2_END)
    if len(fw) < need:
        out.append(StorageIssue("error", "l2-region-truncated",
                                f"固件 {len(fw)} B 不足以覆盖第二层表 0x{need:X}"))
        return out
    # 范围与保护区
    if not (CAVE_SECOND_FIRST <= L2_BASE and L2_END <= CAVE_SECOND_END):
        out.append(StorageIssue("error", "l2-region-out-of-range",
                                f"2.4G 第二层表 0x{L2_BASE:X}..0x{L2_END:X} "
                                f"超出第二段 0x{CAVE_SECOND_FIRST:X}..0x{CAVE_SECOND_END:X}"))
    if not (CAVE_FIRST_FIRST <= BLE_L2_BASE and BLE_L2_END <= CAVE_FIRST_END):
        out.append(StorageIssue("error", "ble-l2-region-out-of-range",
                                f"BLE 第二层表 0x{BLE_L2_BASE:X}..0x{BLE_L2_END:X} "
                                f"超出第一段 0x{CAVE_FIRST_FIRST:X}..0x{CAVE_FIRST_END:X}"))
    if L2_BASE >= PROTECTED_START or BLE_L2_BASE >= PROTECTED_START:
        out.append(StorageIssue("error", "l2-region-in-protected",
                                "第二层表落址落在 0x78000 之后保护区"))
    # 两段配置数据均须全 FF
    for name, off, label in SUBTABLES:
        ble_base = BLE_L2_BASE + off
        if not _all_ff(fw, ble_base, L2_SUB_SIZE):
            out.append(StorageIssue("error", "ble-l2-region-not-ff",
                                    f"BLE {label} @0x{ble_base:X} 非全 FF，拒绝覆盖已有数据"))
        g24_base = L2_BASE + off
        if not _all_ff(fw, g24_base, L2_SUB_SIZE):
            out.append(StorageIssue("error", "l2-region-not-ff",
                                    f"2.4G {label} @0x{g24_base:X} 非全 FF，拒绝覆盖已有数据"))
    # 槽号→dst 转换表区也须全 FF
    for base, size, code, label in (
        (BLE_DST_TABLE, BLE_DST_TABLE_SIZE, "ble-l2-dst-table-not-ff", "BLE 槽号→dst 转换表"),
        (G24_DST_TABLE, G24_DST_TABLE_SIZE, "l2-g24-region-not-ff", "2.4G 槽号→dst 转换表"),
        (G24_ANDROID_DST_TABLE, G24_ANDROID_DST_SIZE, "l2-g24-region-not-ff",
         "2.4G 槽6..9 Android 覆盖表"),
        (FN_SRC_MAP, FN_SRC_MAP_SIZE, "l2-g24-region-not-ff", "Fn 源电气位图"),
    ):
        if not _all_ff(fw, base, size):
            out.append(StorageIssue("error", code,
                                    f"{label} @0x{base:X} 非全 FF，拒绝覆盖"))
    # BLE 热键洞区须全 FF（0x2E800 起，为本模块登记的洞区上限）
    if not _all_ff(fw, BLE_HOTKEY_CAVE, 0x200):
        out.append(StorageIssue("error", "ble-hotkey-cave-not-ff",
                                f"BLE 热键洞区 @0x{BLE_HOTKEY_CAVE:X} 非全 FF，拒绝覆盖"))
    return out


def check_all_images(paths: Dict[str, bytes]) -> List[StorageIssue]:
    """对多份镜像逐一校验落址；标签进入问题文案。"""
    out: List[StorageIssue] = []
    for label, fw in paths.items():
        for issue in check_region(fw):
            out.append(StorageIssue(issue.level, issue.code,
                                    f"[{label}] {issue.message}"))
    return out


@dataclass(frozen=True)
class FactoryMarkPath:
    """原固件里一个 F 槽的「标记组装 → HID 发送」路径，供门 F copy。"""

    slot: int              # 0..11 = F1..F12
    fkey: str
    ble_src: int           # 键码表里的 F 键码 key_id
    ble_dst: int           # BLE 替换表 dst（0x2CC78）
    g24_src: int
    g24_dst: int           # 2.4G 替换表 dst（0x4A6E2）
    g24_report: str        # FUN_00044550 的写入分支
    usage: str             # Consumer usage 或 "—"
    reusable: bool         # 第二层媒体目标能否直接复用此槽


# 门 C 实测 + 本轮伪代码逐键研读的原厂路径真值。
# 复用判据：不修改原厂替换表 / usage 表即可产生 Windows 可见效果。
FACTORY_FKEY_PATHS: Tuple[FactoryMarkPath, ...] = (
    FactoryMarkPath(0, "F1", 0x3A, 0xF1, 0x3A, 0xA7,
                    "A0–B4 → Consumer usage 16bit（+9/+10，dirty|2）", "0x00E2 静音", True),
    FactoryMarkPath(1, "F2", 0x3B, 0xF2, 0x3B, 0xA9,
                    "A0–B4 → Consumer usage 16bit", "0x00EA 音量−", True),
    FactoryMarkPath(2, "F3", 0x3C, 0xF3, 0x3C, 0xA8,
                    "A0–B4 → Consumer usage 16bit", "0x00E9 音量+", True),
    FactoryMarkPath(3, "F4", 0x3D, 0xD1, 0x3D, 0xFE,
                    "FE 哨兵 → 无输出（FUN_00044550 未命中任何分支）", "—", False),
    FactoryMarkPath(4, "F5", 0x3E, 0xF4, 0x3E, 0xA1,
                    "A0–B4 → Consumer usage 16bit", "0x0070 亮度−", True),
    FactoryMarkPath(5, "F6", 0x3F, 0xF5, 0x3F, 0xA0,
                    "A0–B4 → Consumer usage 16bit", "0x006F 亮度+", True),
    FactoryMarkPath(6, "F7", 0x40, 0x40, 0x40, 0xFE,
                    "BLE: 0xE3 GUI + P 组合；2.4G: FE 哨兵无输出", "Win+P 组合键", False),
    FactoryMarkPath(7, "F8", 0x41, 0xD3, 0x41, 0xFE,
                    "BLE: 0xE3 GUI + A 组合；2.4G: FE 哨兵无输出", "Win+A 组合键", False),
    FactoryMarkPath(8, "F9", 0x42, 0xD4, 0x42, 0xAD,
                    "A0–B4 → Consumer usage 16bit（AL 类，Windows 不显示媒体）", "0x0224", False),
    FactoryMarkPath(9, "F10", 0x43, 0xD5, 0x43, 0xAC,
                    "A0–B4 → Consumer usage 16bit（AL 类）", "0x0223", False),
    FactoryMarkPath(10, "F11", 0x44, 0xD6, 0x44, 0xAB,
                    "A0–B4 → Consumer usage 16bit（AL 类）", "0x0221", False),
    # 重要修正（2026-12-01 两次）：F12 的 dst=0xC5 写入报告 +0xB（dirty|8），
    # 静态有输出；但**实机抓包证伪**（hid_codes.csv + keyboardtestutility 均抓不到
    # Fn+F12 任何报告）—— 它走厂商字节通道，不在 Consumer TLC(0x0C,0x01) 上，
    # Windows 无对应 usage 条目，不生成可见事件。故 reusable=False，不扩容。
    FactoryMarkPath(11, "F12", 0x45, 0xD7, 0x45, 0xC5,
                    "B5–C8 → 报告 +0xB 单字节（dirty|8），厂商通道 Windows 不可见",
                    "实机抓不到，非可复用媒体", False),
)


def factory_paths() -> Tuple[FactoryMarkPath, ...]:
    return FACTORY_FKEY_PATHS


def report_lines() -> List[str]:
    n_reuse = sum(1 for p in FACTORY_FKEY_PATHS if p.reusable)
    return [
        f"BLE 第二层数据落第一段：mods @0x{BLE_MODS_TABLE:X} / "
        f"target @0x{BLE_TARGET_TABLE:X} / dst @0x{BLE_DST_TABLE:X}；"
        f"热键洞 @0x{BLE_HOTKEY_CAVE:X}",
        f"2.4G 第二层数据落第二段：mods @0x{L2_BASE:X} / "
        f"target @0x{L2_BASE+0x100:X} / dst @0x{G24_DST_TABLE:X} / fnmap @0x{FN_SRC_MAP:X}",
        "两模式配置数据独立存储（各 128 B×2 + dst 16 B），物理分置、互不覆盖；"
        "0x78000 之后设备独有区零触碰",
        f"数据本体：mods/target 各 {L2_SUB_SIZE} B，按电气地址→索引寻址",
        "target 统一编码：0x00=无定义 / 0x04–0xE7=热键 / 0xF0–0xFE=媒体15槽 / 0xFF=Fn保留",
        f"槽号→dst 转换表各模式一份：BLE @0x{BLE_DST_TABLE:X}、"
        f"2.4G @0x{G24_DST_TABLE:X}（各 {BLE_DST_TABLE_SIZE} B）；"
        "0x00 dst 表示该槽暂不可实现",
        "三个已实机验证 BLE 媒体洞 2026-12-03 迁入第一段 "
        "0x2EA00/0x2EB00/0x2EC00，第二段原址回 FF 释放给 2.4G；"
        "专用 ID 洞 dst 引用 0x2E600",
        f"原厂 F 键标记路径：{len(FACTORY_FKEY_PATHS)} 个，"
        f"其中 {n_reuse} 个实机可复用（F1/F2/F3/F5/F6）",
        "F12 实机证伪：dst=0xC5 走 B5–C8 厂商字节通道，Windows 抓不到，不复用",
    ]
