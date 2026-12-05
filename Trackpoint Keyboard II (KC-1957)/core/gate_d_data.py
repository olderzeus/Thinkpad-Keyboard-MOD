"""门 D 数据层 —— 第一层键码表 / 双应用掩码 / 媒体槽标准定义。

**纯数据模块**：只生成字节并做静态校验，不改代码区、不刷机、不接入默认生成路径。
门 A 证据（`logs/gateA/GATE_A_REPORT.md`）+ 门 C 实测（`docs/GATE_C_CALIBRATION.md`）
+ 门控改造设计（`docs/GATE_D_MEDIA_GATE_DESIGN.md`）是本模块唯一的事实来源；
作废的 hook/cave 站点与私有媒体标记路径一律不引用。

**2026-12-01 用户最终口径：配置先行、HOOK 逐步补齐。**
第一层媒体目标按最终标准定义写入**统一槽号 0xF0–0xFB（F1–F12 共 12 槽全量）**，
不按当前已兑现 HOOK 的槽数裁剪。旧方案 A 把槽翻译成各模式 dst（仅 5 槽可用）并
拒绝其余 7 槽，属于「按 HOOK 现状裁剪配置」，已废止。现在：

1. 12 槽一律写入槽号 `0xF0+n`，两侧字节相同；槽号→dst 的翻译与对应 HOOK
   按实现步骤逐步补齐，未补齐前该槽不生效属预期，不影响配置正确性。
2. `MEDIA_REUSABLE` / `MEDIA_COMBO` / `MEDIA_UNAVAILABLE` 仅作「当前原厂链
   覆盖情况」参考并写入报告，不再用于拒绝或改写写入值。
3. BLE 与 2.4G 各自输出一张表 + 一张掩码，掩码极性相反，分别校验，禁止共用。
4. 原厂媒体替换表（BLE 0x2CC78 / 2.4G 0x4A6E2 / Consumer 0x4A6B8）保持不动，
   后置校验确认零改动。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from core import ble_media_id, fn_media, fwmap
from core.board import FN_KEY_ID, BoardDef, KeyCell
from core.layout import key_ref, same_as_default, same_as_default_ref
from core.profile import Profile

# ---------------------------------------------------------------------------
# 固件地址（门 A 只读取证已确认）
# ---------------------------------------------------------------------------
BLE_TABLE = fwmap.BLE_TABLE              # 0x2CBF0，128 B
G24_TABLE = fwmap.G24_TABLE              # 0x4A6FA，128 B
TABLE_SIZE = fwmap.TABLE_SIZE
ROWS, COLS = fwmap.ROWS, fwmap.COLS
BLE_MASK = fwmap.BLE_MASK                # 0x1E840，16 B，1=有效
G24_MASK = fwmap.G24_MASK                # 0x4A6A6，16 B，0=有效

PROTECTED_START = 0x78000                # 0x78000..EOF 设备独有区，零触碰

# 原厂媒体替换表：本模块只校验它们未被改动，绝不写入
MEDIA_TABLES: Tuple[Tuple[int, int, str], ...] = (
    (0x2CC78, 32, "BLE 媒体 src→dst 表"),
    (0x4A6E2, 24, "2.4G 媒体 src→dst 表"),
    (0x4A6B8, 21, "2.4G Consumer usage 表"),
)

# 第一层可写键盘页范围
PLAIN_MIN, PLAIN_MAX = 0x04, 0xE7
# 0xAF 落在固件内部哨兵区（Consumer 槽），不是可上报键码；Fn 已改为 0xFF。
PLAIN_FORBIDDEN = {0xAF: "固件内部哨兵码（Consumer 槽），不是可上报键码"}

# 门 C 标定（2026-11-26 蓝牙实测 + 11-30 2.4G 交叉验证）+ 2026-12-02 新 HOOK：
# 仅作「已兑现 dst 的槽」参考写进报告，**不参与写入值决定**（15 槽统一写槽号 0xF0+n）。
# 槽号→dst 的翻译与对应 HOOK 按实现步骤逐步补齐。
#
# dst 真值分两类：
#   槽 0/1/2/4/5：原厂 F1/F2/F3/F5/F6 替换链已覆盖，dst 可直接落回原厂 usage 表；
#   槽 10/11/12：2026-12-02 新增播放控制，原厂运行时表无标准 usage，须靠新 HOOK：
#     - BLE：dst 0xF6/0xF7/0xF8 落回 usage 表 idx6/7/8（错误值），
#       再由 gate_ble_media_usage 洞在 FUN_00023700 尾部覆写为标准 usage；
#     - 2.4G：dst 0xAA/0xA3/0xA2 直接走原厂 0x4A6B8 表 A0–B4 分支出标准 usage。
MEDIA_REUSABLE: Dict[int, Tuple[int, int]] = {
    # n: (BLE dst, 2.4G dst)      Consumer usage
    0: (0xF1, 0xA7),   # 静音         0x00E2（原 F1）
    1: (0xF2, 0xA9),   # 音量 -       0x00EA（原 F2）
    2: (0xF3, 0xA8),   # 音量 +       0x00E9（原 F3）
    # 2026-12-02 补：麦克风照原厂 F4 实现（0x3D→替换表 0xD1→D 段 0xBB）。
    # BLE dst=0xF0，在 gate_ble_media_usage 洞里按原厂参数直调 0x1CC24 发 usage 0x00BB。
    # 2.4G 侧 dst 保持 0x00：原厂 2.4G usage 表 0x4A6B8 无 0x00BB，dst 查表不可达，
    # 改由 gate_g24_firstlayer 第一层洞照 FUN_00044550 A0-B4 出口格式直写
    # report[9..10]=0x00BB + dirty|2（literal 取证 f4mic_literal_probe.log）。
    3: (0xF0, 0x00),   # 麦克风开关   0x00BB（原 F4；BLE 走 0x1CC24，2.4G 第一层洞直写）
    4: (0xF4, 0xA1),   # 亮度 -       0x0070（原 F5）
    5: (0xF5, 0xA0),   # 亮度 +       0x006F（原 F6）
    10: (0xF6, 0xAA),  # 播放器       0x0183（新 HOOK）
    11: (0xF7, 0xA3),  # 上一轨       0x00B6（新 HOOK）
    12: (0xF8, 0xA2),  # 下一轨       0x00B5（新 HOOK）
    # 2026-12-03 2.4G 补齐：播放暂停/停止，2.4G Consumer 表 A6=0x00CD / A4=0x00B7。
    13: (0xF9, 0xA6),  # 播放/暂停    0x00CD
    14: (0xFA, 0xA4),  # 停止         0x00B7
    # 2026-12-04 二次修正（实机推翻 C1..C5 斜率外推）：全部改走 **Consumer 通道**。
    # 本表给的是 **Win 侧** dst；Android 侧由 gate_f_storage.G24_ANDROID_DST_TABLE
    # @0x4B240 覆盖（原厂替换表 0x4A6E2 真值 AD/AC/AB/C5），洞内按 0x200001FC
    # 现读现选（==0 -> Win；!=0 -> Android，与 BLE 0x20001D7B 极性相反）。
    #
    # 取证结论（logs/gateF/g24_win_path.log）：
    #   1. 原厂 Win 路径（0x414AA..0x41520）tbb 表 @0x414EE = 1b×8,12，键码
    #      0x3A..0x45（F1..F12）**全部落 0x41524 原样放行**；只替换 7 个特殊码
    #      （0x05->0x99 0x0E->0x47 0x13->0x48 0x16->0x9A 0x21->0xDB 0x29->0xB5
    #      0x46->0xB9）。故 2.4G 固件 Win 侧不存在 F9..F12 媒体层。
    #   2. 0x4A6E2 是完整 12 对表（三份基线一致）：F1=A7 F2=A9 F3=A8 F4=FE
    #      F5=A1 F6=A0 F7=FE F8=FE F9=AD F10=AC F11=AB F12=C5。**仅 Android 路径A 使用**。
    #   3. 全片只有一张 Consumer 表 @0x4A6B8（21 项 A0..B4），无 0x00BB、无 0x00BC。
    #   4. C5 就是原厂「F12 媒体」码（实机：槽 0xF9 出 Android F12 媒体功能）——
    #      说明 C1..C5 是 F8..F12 的媒体序列，**不是** 设置/蓝牙/键盘/收藏。
    #   5. report[0x0B]（B5–C8 分支）经 0x40FE0..0x4107C 原样打包进 2.4G 私有报文，
    #      由接收端 dongle 消费，键盘固件内无下游翻译表 —— 这正是「私有功能」的正路：
    #      键盘侧只负责把原厂私有码交进 0x44650 分支，语义由 dongle 决定。
    # 2026-12-04 20:5x 定案（用户：私有功能不需要我们定义，必须原厂消费出来）：
    #   Win / Android 一律用**原厂自己对 F9..F12 的答案** AD/AC/AB/C5，
    #   AD/AC/AB 落 0x44610 Consumer 分支（0x0224/0x0223/0x0221），
    #   C5 落 0x44650 私有分支（report[0x0B] -> 2.4G 私有报文 -> dongle）。
    #   不再为 Win 另造 B1/C2..C5 等值：那是猜测，两轮实机已否。
    6: (0xFB, 0xAD),   # 设置/返回    原厂真值 AD -> Consumer 0x0224 后退
    7: (0xFC, 0xAC),   # 蓝牙/主页    原厂真值 AC -> Consumer 0x0223 主页
    8: (0xFD, 0xAB),   # 键盘/搜索    原厂真值 AB -> Consumer 0x0221 搜索
    9: (0xFE, 0xC5),   # 收藏/列表    原厂真值 C5 -> 私有 report[0x0B]，交 dongle 消费
}
# 原厂语义是系统组合键，不是媒体功能
MEDIA_COMBO: Dict[int, str] = {}
# ---------------------------------------------------------------------------
# 2.4G **Windows** 侧槽 6..9 的用法真值（u16 Consumer usage）
#
# 2026-12-04 第五轮定案（用户：原厂怎么给就怎么用，不要再造值）：
#   原厂对 F9–F12 媒体层给出的 Windows 答案是 D 段标准 usage
#   0x00BC / 0x00B6 / 0x00B7 / 0x00B8（后退 / 主页 / 搜索 / ThinkVantage），
#   这正是 BLE 侧 2026-12-02 实机定案后发出的四个值（core/ble_media_id.py
#   槽 6..9 = 0x00BC/0x00B6/0x00B7/0x00B8，注释：AL 类 0x0224/0x0223/0x0221/
#   0x022A 在 Windows 通用 HID 不识别，只见无意义 RAW HID）。
#   Android 侧才是 AL 类 0x0224/0x0223/0x0221（+ 私有 C5）。
#
# 洞内实现：不查 0x4A6B8（该表 21 项 A0..B4 无 0x00BC），直接照麦克风槽 0xF3
# 的写法把 usage 写进 report[9..10] + dirty|2，松开按匹配清零。
# 注意：不能把 0xBC/0xB6/0xB7/0xB8 当**键码**交给 FUN_00044550——它们落在
# B5–C8 私有分支，只写 report[0x0B]（2.4G 私有报文），用途完全不同。
WIN_DSGMT_USAGE: Dict[int, int] = {
    6: 0x00BC,   # 后退（原厂 D4）
    7: 0x00B6,   # 主页（原厂 D5）
    8: 0x00B7,   # 搜索（原厂 D6）
    9: 0x00B8,   # ThinkVantage（原厂 D7）
}
# 原厂无可用媒体输出：dst 哨兵 / 越界 / AL 类 usage 在 Windows 不显示
MEDIA_UNAVAILABLE: Dict[int, str] = {
    # 槽 3 麦克风已在 BLE 侧兑现（照原厂 F4 走 0x1CC24），移出不可用清单
}


class DataError(ValueError):
    """数据层结构性错误。"""


@dataclass(frozen=True)
class DataIssue:
    """阻断项 / 提示项，字段与 fwmod.Issue 同形，便于汇总展示。"""

    level: str      # "error" / "warning"
    code: str
    message: str


@dataclass(frozen=True)
class DataLayerPlan:
    """按 cfg 与方案静态生成的矩阵数据（两侧各自成表）。"""

    ble_table: bytes
    g24_table: bytes
    ble_mask: bytes              # 16 B，1=有效
    g24_mask: bytes              # 16 B，0=有效（与 ble_mask 逐位互补）
    defined_slots: int
    fn_slots: Tuple[int, ...]    # 生效为 Fn 的矩阵槽（表写 0x00、掩码打开）
    media_slots: Tuple[Tuple[int, int, int], ...]  # (矩阵槽 idx, BLE dst, 2.4G dst)
    gpio_notes: Tuple[str, ...]  # GPIO 键不进矩阵，逐条说明

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        """本模块负责的全部写入区（用于写入与差分白名单）。"""
        return (
            (BLE_TABLE, self.ble_table, "BLE 键码表"),
            (G24_TABLE, self.g24_table, "2.4G 键码表"),
            (BLE_MASK, self.ble_mask, "BLE 有效位掩码"),
            (G24_MASK, self.g24_mask, "2.4G 有效位掩码"),
        )


# ---------------------------------------------------------------------------
# 单键生效值解析
# ---------------------------------------------------------------------------
def _parse_plain_code(raw) -> Optional[int]:
    """把 2 位 hex 解析为键盘页键码；其它写法返回 None。"""
    if isinstance(raw, int):
        return raw if 0 <= raw <= 0xFF else None
    s = str(raw).strip()
    body = s[2:] if s.lower().startswith("0x") else s
    if not body or len(body) > 2:
        return None
    try:
        value = int(body, 16)
    except ValueError:
        return None
    return value if 0 <= value <= 0xFF else None


def _media_slot_code(raw, app: str = "ble") -> Tuple[Optional[int], Optional[str]]:
    """解析媒体目标 → 落表字节。

    2026-12-01 用户口径：配置先按最终标准写入，不因当前 HOOK 只兑现 5 槽
    就裁剪/拒绝其余槽。未补齐的槽在报告里标注，但**配置字节照写**。

    2026-12-02 BLE 根因修复：BLE 侧专用 ID 独立编码 0xB0–0xBE（配置槽号
    0xF0+n 减 0x40），避开原厂 Fn 媒体目标 0xF1–0xF5（详见 gate_ble_early_map）。
    2.4G 侧保持统一槽号 0xF0+n 不变（用户本轮只要求蓝牙侧）。
    """
    slot = fn_media.parse_media_target(raw)
    if slot is None:
        return None, None                      # 不是媒体目标
    if slot.kind != "fkey":
        return None, (
            f"{fn_media.short_label(slot.n)}属于旧播放控制路径，"
            "不是 F1–F12 标准媒体槽，不能写入第一层")
    marker = fn_media.MARKER_BASE + slot.n
    if app == "ble":
        special = ble_media_id.marker_to_special_ble(marker)
        if special is None:
            return None, f"槽 {slot.n} 无 BLE 专用 ID 分配"
        return special, None
    return marker, None


def resolve_code(cell: KeyCell, profile: Optional[Profile],
                 app: str = "ble") -> Tuple[Optional[int], Optional[str]]:
    """该键第一层在指定应用中的**写入字节**；拒绝时给出原因。

    ``app`` 取 ``"ble"`` / ``"g24"``：普通键与媒体槽两侧都写同一标准字节。
    设定等于原定义视为「不变」，直接返回 cfg 的 key_id（Fn 由调用方按 0x00 处理）。
    """
    ref = key_ref(cell)
    raw = profile.remap.layer0.get(ref) if profile is not None else None
    if raw is None or same_as_default(cell, raw):
        # 2026-12-02 回归修复：cfg 默认媒体 marker（0xF0..0xFE）同样必须
        # 走 BLE 专用 ID 映射。否则 A4/A3/A2/A6 的默认 0xF0..0xF3 会原样
        # 落进 BLE 键码表，被原厂当 FC&0xF 查表 → 静音出计算器、整体错位。
        # 2.4G 侧维持原样（本轮只修蓝牙）。
        if app == "ble" and fn_media.slot_by_marker(cell.key_id) is not None:
            special = ble_media_id.marker_to_special_ble(cell.key_id)
            if special is not None:
                return special, None
        return cell.key_id, None

    code, err = _media_slot_code(raw, app)
    if err is not None:
        return None, err
    if code is not None:
        return code, None

    code = _parse_plain_code(raw)
    if code is None:
        return None, f"layer0 条目 {ref}={raw!r} 不是可写入的单字节键码"
    # 2026-12-01 用户最终口径：任意 key_address 的 layer0=0xFF 都是 Fn 源。
    # 即使 cfg 默认不是 Fn，也要按 Fn 落表（表 0x00、掩码打开），不能按
    # 普通键码范围拒绝。
    if code == FN_KEY_ID:
        return code, None
    if not (PLAIN_MIN <= code <= PLAIN_MAX):
        return None, (
            f"layer0 条目 {ref}=0x{code:02X} 超出键盘页范围 "
            f"0x{PLAIN_MIN:02X}–0x{PLAIN_MAX:02X}")
    if code in PLAIN_FORBIDDEN:
        return None, f"layer0 条目 {ref}=0x{code:02X} {PLAIN_FORBIDDEN[code]}"
    return code, None


# ---------------------------------------------------------------------------
# 全量生成
# ---------------------------------------------------------------------------
def build(board: BoardDef, profile: Optional[Profile]
          ) -> Tuple[Optional[DataLayerPlan], List[DataIssue]]:
    """按 `key_address` 全量生成两侧键码表与互补掩码；不触碰任何代码区。

    - GPIO(0xFF) 不进矩阵；
    - 未定义槽：表 0x00、掩码关闭；
    - Fn 槽：表 0x00、掩码打开（0xAF 不能作为上报键码）；
    - 媒体槽：两侧写同一统一槽号 `0xF0+n`（12 槽全量），掩码打开，
      并记入 `media_slots` 供报告展示。
    """
    issues: List[DataIssue] = []
    ble_table = bytearray(TABLE_SIZE)
    g24_table = bytearray(TABLE_SIZE)
    bits = bytearray(ROWS)
    seen: Dict[Tuple[int, int], KeyCell] = {}
    fn_slots: List[int] = []
    media_slots: List[Tuple[int, int, int]] = []
    gpio_notes: List[str] = []
    defined = 0

    for cell in board.present_keys():
        ref = key_ref(cell)
        if cell.is_gpio:
            gpio_notes.append(f"{ref}（GPIO，不进矩阵）")
            continue
        rc = fwmap.matrix_of_address(cell.address)
        if rc is None:
            issues.append(DataIssue(
                "error", "bad-address",
                f"键 {ref} 的 key_address={cell.address!r} 不是合法矩阵坐标"))
            continue
        r, c = rc
        if (r, c) in seen:
            issues.append(DataIssue(
                "error", "duplicate-address",
                f"键 {ref} 与 {key_ref(seen[(r, c)])} 占用同一矩阵槽 r{r}c{c}"))
            continue
        seen[(r, c)] = cell

        ble_code, err = resolve_code(cell, profile, "ble")
        g24_code, err2 = resolve_code(cell, profile, "g24")
        if err is not None or err2 is not None:
            issues.append(DataIssue("error", "invalid-layer0",
                                    f"{ref}：{err or err2}"))
            continue
        idx = r * COLS + c
        if ble_code == FN_KEY_ID:
            ble_table[idx] = 0x00
            g24_table[idx] = 0x00
            fn_slots.append(idx)
        else:
            ble_table[idx] = ble_code
            g24_table[idx] = g24_code
            if profile is not None:
                raw = profile.remap.layer0.get(ref)
                if raw is not None and fn_media.parse_media_target(raw) is not None:
                    media_slots.append((idx, ble_code, g24_code))
        bits[r] |= 1 << c
        defined += 1

    if issues:
        return None, issues

    ble_mask = bytes(bits)
    g24_mask = bytes((~b) & 0xFF for b in bits)
    plan = DataLayerPlan(
        ble_table=bytes(ble_table), g24_table=bytes(g24_table),
        ble_mask=ble_mask, g24_mask=g24_mask,
        defined_slots=defined, fn_slots=tuple(fn_slots),
        media_slots=tuple(media_slots), gpio_notes=tuple(gpio_notes))
    return plan, []


# ---------------------------------------------------------------------------
# 写入与静态校验
# ---------------------------------------------------------------------------
def apply(orig: bytes, plan: DataLayerPlan) -> bytes:
    """把数据层四区写入固件副本；返回新字节串，不修改入参。"""
    need = max(G24_TABLE + TABLE_SIZE, G24_MASK + ROWS)
    if len(orig) < need:
        raise DataError(f"固件过小（{len(orig)} B），无法覆盖数据层区 0x{need:X}")
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: DataLayerPlan,
           *, extra_allowed: Tuple[Tuple[int, int], ...] = ()
           ) -> List[DataIssue]:
    """逐字节校验写入结果：四区一致、掩码互补、白名单外与保护区零改动。

    ``extra_allowed`` 供上层把「蓝牙名称」等其它模块的合法写入区加入白名单；
    本模块自身从不写这些区域。
    """
    issues: List[DataIssue] = []
    if len(patched) != len(orig):
        return [DataIssue("error", "size-changed",
                          f"输出长度 {len(patched)} ≠ 输入 {len(orig)}")]

    allowed = [(off, off + len(data)) for off, data, _ in plan.regions()]
    allowed.extend((start, start + size) for start, size in extra_allowed)

    def is_allowed(pos: int) -> bool:
        return any(lo <= pos < hi for lo, hi in allowed)

    outside = [i for i, (a, b) in enumerate(zip(orig, patched)) if a != b
               and not is_allowed(i)]
    if outside:
        sample = ", ".join(f"0x{i:X}" for i in outside[:8])
        issues.append(DataIssue(
            "error", "diff-outside-whitelist",
            f"有 {len(outside)} 处改动落在数据层允许区之外（如 {sample}）"))

    for off, data, label in plan.regions():
        if bytes(patched[off:off + len(data)]) != data:
            issues.append(DataIssue("error", "region-mismatch",
                                    f"{label} @0x{off:X} 与生成值不一致"))

    if any((a ^ b) != 0xFF for a, b in zip(plan.ble_mask, plan.g24_mask)):
        issues.append(DataIssue(
            "error", "mask-not-complementary", "BLE / 2.4G 掩码未逐位互补"))

    if len(patched) > PROTECTED_START and patched[PROTECTED_START:] != orig[PROTECTED_START:]:
        issues.append(DataIssue(
            "error", "protected-touched",
            f"保护区 0x{PROTECTED_START:X}..EOF 被改动（严格禁止）"))

    for off, size, label in MEDIA_TABLES:
        if (len(patched) >= off + size
                and bytes(patched[off:off + size]) != bytes(orig[off:off + size])):
            issues.append(DataIssue(
                "error", "media-table-touched",
                f"{label} @0x{off:X} 不应被数据层改动"))
    return issues


def report_lines(plan: DataLayerPlan) -> List[str]:
    """供生成报告展示的静态摘要。"""
    def _hook_state(n: int) -> str:
        if n in MEDIA_REUSABLE:
            return f"原厂链已覆盖 dst 0x{MEDIA_REUSABLE[n][0]:02X}/0x{MEDIA_REUSABLE[n][1]:02X}"
        if n in MEDIA_COMBO:
            return f"原厂链为 {MEDIA_COMBO[n]}（待新 HOOK）"
        return f"原厂链未覆盖：{MEDIA_UNAVAILABLE.get(n, '未标定')}（待新 HOOK）"

    # media_slots 记录 (idx, BLE 落表字节, 2.4G 落表字节)。
    # BLE 落表已是专用 ID 0xB0+n，槽号用 2.4G 的统一槽号 0xF0+n 反推。
    media = ", ".join(
        f"r{idx // COLS}c{idx % COLS}→槽 0x{g:02X}[BLE专用0x{b:02X}]"
        f"[{_hook_state(g - fn_media.MARKER_BASE)}]"
        for idx, b, g in plan.media_slots)
    return [
        f"BLE 键码表 @0x{BLE_TABLE:X} / 2.4G 键码表 @0x{G24_TABLE:X}："
        f"按 cfg 全量生成，{plan.defined_slots} 槽有效",
        f"掩码：BLE @0x{BLE_MASK:X}（1=有效）/ 2.4G @0x{G24_MASK:X}（0=有效），逐位互补",
        "第一层媒体（15 槽配置先行全量写入）：BLE 专用 ID 0xB0..0xBE"
        "（配置槽号 0xF0+n 减 0x40，由 gate_ble_early_map 在 0x1E700/0x1E8D8 "
        "两处翻译回 dst）；"
        f"2.4G 保持统一槽号 0xF0..0xFE：{media or '无'}",
        f"Fn 槽（表写 0x00）：{len(plan.fn_slots)} 个；GPIO 不进矩阵：{len(plan.gpio_notes)} 个",
        "原厂媒体替换表保持不动；HOOK 覆盖情况仅作报告标注，不影响配置写入",
    ]
