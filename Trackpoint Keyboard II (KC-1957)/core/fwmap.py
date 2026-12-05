"""固件改写引擎（M2）—— 固件矩阵映射 + layer0 键码重映射。

本模块负责**普通层（layer0）**逐键重映射：把某物理键在 BLE / 2.4G 两张
键码表中的条目改成新的 HID 键码。

- Fn 第二层热键（`fn_hotkey`）见 `core/fwhook.py`（代码钩子：按 Fn 状态选表）。
- Ctrl/Fn 互换由**逐键自定义**实现（含 GPIO Fn → LCtrl），没有独立的全局选项。
- GPIO 键不经过矩阵键码表：本模块接受「GPIO Fn → LCtrl」的定义但不写矩阵表；
  其落地需要 GPIO 注入路径，生成报告中会明确列出（见 `gpio_redefinition_report`）。
- 蓝牙设备名称（GAP Device Name）改写见本文件末尾「蓝牙设备名称」一节：
  固件 @0x21228 的 ANSI 字符串，0x00 结尾。

> **阶段 1 起，生成流程改用 `core/fwmod.py`**：键码表/掩码按 cfg 全量整块生成，
> 并加入二次 MOD 拦截与后置校验。本文件的 `apply_profile_layer0()`（差异覆盖）
> 与 `gpio_redefinition_report()` 保留为 M2 遗留 API 与单测用，UI 不再调用。

固件事实（已实测确认）：
- BLE 键码表 @0x2CBF0，128 字节 = 16 行 × 8 列（index = r*8 + c）。
- 2.4G 键码表 @0x4A6FA，同布局（与 BLE 仅 r12c2 一处不同）。
- 有效位掩码：BLE @0x1E840（1=有效）、2.4G @0x4A6A6（0=有效，互补）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Tuple

# ---------------------------------------------------------------------------
# 固件地址常量
# ---------------------------------------------------------------------------
BLE_TABLE = 0x2CBF0
G24_TABLE = 0x4A6FA
TABLE_SIZE = 128          # 16 × 8
ROWS, COLS = 16, 8

BLE_MASK = 0x1E840
G24_MASK = 0x4A6A6

# layer0 可写键码范围：键盘页 0x04–0xE7（含修饰键 0xE0–0xE7 等）
ALLOWED_MIN, ALLOWED_MAX = 0x04, 0xE7

# 2026-11-30：Fn 的 key_id 定为 0xFF（旧 0xAF 作废）。0xFF 虽在键盘页之外，
# 但作为「把某键重定义为 Fn」的 layer0 目标必须放行（写 0xFF 到键码表槽，
# 固件按 Fn 层键处理）。0xAF 恢复为普通键码，不再有特殊语义。
FN_KEY_ID = 0xFF
# 0xAF 落在固件内部哨兵区（2.4G Consumer 槽 0xA0–0xB4），不是标准 HID 上报码；
# 旧方案曾把它当 Fn，2026-11-30 起 Fn 改为 0xFF，0xAF 恢复为禁止目标。
FORBIDDEN_TARGETS = {0xAF: "固件内部哨兵码（Consumer 槽），不是可上报键码"}

# GPIO 键可表达的重定义：预定义为 GPIO 的 Fn(0xFF) 可以改成 LCtrl(0xE0)。
# GPIO 不经过 16×8 键码表，因此这类条目不写矩阵表，只作为「定义」被接受；
# 真正落地需要 GPIO 注入路径（历史 v6 已完成并验证：2.4G 伪键 0xDF→0xE0、
# BT 报告修饰位注入），当前工具先接受定义并在生成报告里说明。
GPIO_FN_AS_LCTRL = (FN_KEY_ID, 0xE0)

# ---------------------------------------------------------------------------
# 蓝牙设备名称（GAP Device Name）
# ---------------------------------------------------------------------------
# KC1957_88.bin 实测（0x21228 起）：
#   0x21228  54 72 ... 49 49   "TrackPoint Keyboard II"  22 字节 ASCII
#   0x2123E  00 00             字符串终止 + 对齐填充
#   0x21240  70 B5             Thumb 函数序言 push {r4,r5,r6,lr} —— 已是代码
# 因此可写字段 = 0x21228..0x2123F 共 24 字节；22 字节名称 + 0x00 只占 23 字节，
# 不会覆盖 0x21240 起的代码。
BLE_NAME_OFFSET = 0x21228
BLE_NAME_FIELD_SIZE = 24
BLE_NAME_ENCODING = "cp936"           # Windows 简体中文 ANSI（ASCII 与之完全兼容）
DEFAULT_BLE_NAME = "TrackPoint Keyboard II"
BLE_NAME_MAX_BYTES = len(DEFAULT_BLE_NAME.encode(BLE_NAME_ENCODING))  # 22
# 字段后紧邻的代码序言，用于结构性前置检查（不依赖固件哈希）
BLE_NAME_AREA_GUARD = b"\x70\xb5"


class BleNameError(ValueError):
    """蓝牙设备名称非法 / 固件名称区不符合预期。"""


class FwError(ValueError):
    """固件改写错误。"""


@dataclass(frozen=True)
class Change:
    """单处字节改动。"""

    offset: int
    old: int
    new: int
    label: str


def load_firmware(path: str) -> bytearray:
    """读入固件为可变字节数组，并校验长度覆盖所需表区。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if len(data) < G24_TABLE + TABLE_SIZE:
        raise FwError(
            f"固件过小（{len(data)} 字节），无法覆盖键码表 0x{G24_TABLE:X}")
    return bytearray(data)


def _idx(r: int, c: int) -> int:
    return r * COLS + c


def fw_index_of_key(fw: bytes, key_id: int) -> Tuple[int, int]:
    """在 BLE 键码表中反查 key_id 所在的固件矩阵 (row, col)。

    要求唯一命中；找不到或重复都会抛 FwError（避免误改多个槽）。
    """
    tbl = fw[BLE_TABLE:BLE_TABLE + TABLE_SIZE]
    hits = [(i // COLS, i % COLS) for i, v in enumerate(tbl) if v == key_id]
    if not hits:
        raise FwError(f"固件键码表中找不到 key_id=0x{key_id:02X}")
    if len(hits) > 1:
        raise FwError(
            f"key_id=0x{key_id:02X} 在键码表中出现 {len(hits)} 次：{hits}")
    return hits[0]


def is_present(fw: bytes, r: int, c: int) -> bool:
    """该矩阵位是否为有效键（BLE 掩码对应位=1）。"""
    return bool((fw[BLE_MASK + r] >> c) & 1)


def matrix_of_address(address: Optional[int]) -> Optional[Tuple[int, int]]:
    """盘体 .cfg 的 `key_address`（(row<<4)|col 编码）→ 固件矩阵 (row,col)。

    0xFF（GPIO，如 Fn）/ None（空槽）返回 None，不参与矩阵键码改写。
    """
    if address is None or address == 0xFF:
        return None
    r = (address >> 4) & 0x0F
    c = address & 0x0F
    if r >= ROWS or c >= COLS:
        return None
    return r, c


def _mask_changes(fw: bytes, r: int, c: int) -> List[Change]:
    """按 (r,c) 计算并（如需）修正有效位：BLE 1=有效、2.4G 0=有效（互补）。

    正常键在出厂掩码里已有效，因此通常无改动（幂等）。
    """
    out: List[Change] = []
    bit = 1 << c
    boff = BLE_MASK + r
    if not (fw[boff] & bit):
        out.append(Change(boff, fw[boff], fw[boff] | bit, "BLE-mask"))
    goff = G24_MASK + r
    if fw[goff] & bit:
        out.append(Change(goff, fw[goff], fw[goff] & (~bit & 0xFF), "2.4G-mask"))
    return out


def check_target(new_code: int) -> None:
    """校验「输出目标键码」是否合法，非法则抛 FwError。

    Fn(0xFF) 是层键目标：虽超出键盘页 0x04–0xE7，仍特例放行
    （「任何键可重定义为 Fn」口径，固件按 Fn 处理）。
    """
    if new_code == FN_KEY_ID:
        return
    if not (ALLOWED_MIN <= new_code <= ALLOWED_MAX):
        raise FwError(
            f"目标键码 0x{new_code:02X} 不在标准键盘页范围 "
            f"0x{ALLOWED_MIN:02X}–0x{ALLOWED_MAX:02X}")
    if new_code in FORBIDDEN_TARGETS:
        raise FwError(
            f"目标键码 0x{new_code:02X} 非法：{FORBIDDEN_TARGETS[new_code]}")


def plan_layer0(fw: bytes, key_id: int, new_code: int) -> List[Change]:
    """计算把 key_id 重映射为 new_code 的字节改动（不写入）。"""
    check_target(new_code)
    r, c = fw_index_of_key(fw, key_id)
    out: List[Change] = []
    for base, label in ((BLE_TABLE, "BLE"), (G24_TABLE, "2.4G")):
        off = base + _idx(r, c)
        out.append(Change(off, fw[off], new_code, label))
    return out


def apply_changes(fw: bytearray, changes: List[Change]) -> None:
    for ch in changes:
        fw[ch.offset] = ch.new


def apply_profile_layer0(fw: bytearray, board, profile) -> List[Change]:
    """按**盘体 .cfg 的 key_address** 计算矩阵索引与掩码，写入 layer0 重映射。

    - 键的固件矩阵位置来自板体定义（`key_address` = (row<<4)|col），
      不再反查键码表；因此除 GPIO 键（address=0xFF）外的任意键都能定位。
    - 同时按 (r,c) 计算有效位掩码（BLE 1=有效 / 2.4G 0=有效）；正常键通常无改动。
    - **GPIO Fn → LCtrl 的定义被接受**（不报错、不写矩阵表）；其余 GPIO 条目
      仍抛 FwError。GPIO 定义的落地状态由 `gpio_redefinition_report()` 汇总。
    """
    # 2026-11-30：Profile ref 改为电气地址 key_address（0xFF=GPIO）。
    # 按 address 建索引；同时保留 key_id 索引以兼容未迁移的旧方案。
    cells_by_addr = {}
    cells_by_id = {}
    for c in board.present_keys():
        if c.address is not None and c.address not in cells_by_addr:
            cells_by_addr[c.address] = c
        if c.key_id is not None and c.key_id not in cells_by_id:
            cells_by_id[c.key_id] = c

    def _cell_of(ref: str):
        try:
            v = int(ref, 16)
        except (TypeError, ValueError):
            return None, None
        # 新口径优先：ref 是地址
        c = cells_by_addr.get(v)
        if c is not None:
            return v, c
        c = cells_by_id.get(v)
        return (v, c) if c is not None else (v, None)

    planned: List[Change] = []
    for ref, val in profile.remap.layer0.items():
        try:
            new = int(val, 16)
        except (TypeError, ValueError):
            raise FwError(f"layer0 条目非法：{ref!r} → {val!r}")
        kid, cell = _cell_of(ref)
        # Fn(0xFF) 是层键目标，必须放行（不能被下面的媒体槽范围吞掉）
        if (new > ALLOWED_MAX and new != FN_KEY_ID
                and (0xF0 <= new <= 0xFF or 0x0100 <= new <= 0x0104)):
            # 2026-11-24 范围收敛：只忽略「旧方案残留的媒体槽」
            # （0x00F0–0x00FF 原厂 F1–F12 / 0x0100–0x0104 播放控制）。
            # 其它越界值仍按非法处理（由 check_target 抛错）。
            continue
        check_target(new)
        if cell is None:
            raise FwError(f"盘体定义中找不到键 {ref}")
        rc = matrix_of_address(cell.address)
        if rc is None:
            # GPIO 键不经过矩阵键码表。预定义为 GPIO 的 Fn 允许改成 LCtrl
            # （Ctrl/Fn 互换由逐键自定义实现），定义被接受但不写矩阵表。
            if (cell.key_id, new) == GPIO_FN_AS_LCTRL:
                continue
            raise FwError(
                f"键 {ref}（key_id=0x{cell.key_id:02X}）是 GPIO 键（address=0xFF），"
                f"不经过矩阵键码表；当前只支持把 GPIO Fn 重定义为 "
                f"LCtrl(0xE0)，其余目标需 GPIO 注入路径支持。")
        r, c = rc
        idx = _idx(r, c)
        for base, label in ((BLE_TABLE, "BLE"), (G24_TABLE, "2.4G")):
            off = base + idx
            planned.append(Change(off, fw[off], new, label))
        planned.extend(_mask_changes(fw, r, c))
    apply_changes(fw, planned)
    return planned


def gpio_redefinition_report(board, profile) -> List[str]:
    """汇总 GPIO 键的 layer0 条目及其落地状态（供生成报告展示）。

    返回说明列表；空 = 方案里没有 GPIO 重定义。这里不做任何字节写入，
    只把「定义已接受 / 需要 GPIO 注入路径」如实告知用户。
    """
    cells_by_addr = {}
    for c in board.present_keys():
        if c.address is not None and c.address not in cells_by_addr:
            cells_by_addr[c.address] = c
    out: List[str] = []
    for ref, val in profile.remap.layer0.items():
        try:
            new = int(val, 16)
            v = int(ref, 16)
        except (TypeError, ValueError):
            continue
        # GPIO 键 ref = 0xFF（电气地址）；用地址查
        cell = cells_by_addr.get(v)
        if cell is None or not cell.is_gpio:
            continue
        if (cell.key_id, new) == GPIO_FN_AS_LCTRL:
            out.append(
                f"{ref}：GPIO Fn → LCtrl(0xE0) 定义已记录；该键不经过矩阵"
                f"键码表，需 GPIO 注入路径（2.4G 伪键 0xDF→0xE0 + BT "
                f"修饰位注入）才能生效，当前版本未写入对应固件字节。")
        else:
            out.append(
                f"{ref}：GPIO 键目标 0x{new:02X} 不受支持"
                f"（仅 GPIO Fn → LCtrl(0xE0) 可定义）。")
    return out


def diff_offsets(orig: bytes, patched: bytes) -> List[int]:
    """返回两个字节串间所有不同字节的偏移（用于校验）。"""
    n = min(len(orig), len(patched))
    return [i for i in range(n) if orig[i] != patched[i]]


# ===========================================================================
# 蓝牙设备名称
# ===========================================================================
def validate_ble_name(text: str) -> None:
    """校验名称：非空、可用 ANSI(cp936) 编码、编码后字节数 ≤ 原厂值、无控制字符。

    长度按**编码后的字节数**计算（中文在 cp936 下占 2 字节），不是字符数。
    """
    if not isinstance(text, str):
        raise BleNameError("蓝牙名称必须是字符串")
    if not text:
        raise BleNameError("蓝牙名称不能为空")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise BleNameError("蓝牙名称不能包含控制字符")
    try:
        raw = text.encode(BLE_NAME_ENCODING)
    except UnicodeEncodeError as exc:
        raise BleNameError(
            f"字符 {text[exc.start]!r} 无法用 ANSI({BLE_NAME_ENCODING}) 编码，"
            f"请改用 ASCII 或简体中文字符") from exc
    if b"\x00" in raw:
        raise BleNameError("蓝牙名称不能包含内嵌的 0x00")
    if len(raw) > BLE_NAME_MAX_BYTES:
        raise BleNameError(
            f"蓝牙名称过长：{len(raw)} 字节 > 原厂上限 {BLE_NAME_MAX_BYTES} 字节")


def encode_ble_name(text: str) -> bytes:
    """校验并返回 ANSI 编码字节（不含末尾 0x00）。"""
    validate_ble_name(text)
    return text.encode(BLE_NAME_ENCODING)


def fit_ble_name(text: str) -> str:
    """给编辑框用：截到「可编码且不超过字节上限」的最长前缀。

    超长或含非法字符时直接截断（而不是拒绝输入），保证编辑框里永远不会
    出现超过原厂名称长度的 ANSI 字节数。
    """
    if not isinstance(text, str):
        return ""
    for i in range(len(text), -1, -1):
        try:
            validate_ble_name(text[:i])
        except BleNameError:
            continue
        return text[:i]
    return ""


def ble_name_bytes(text: str) -> bytes:
    """构造要写入字段的完整 24 字节：ANSI 名称 + 0x00，其余补 0x00。"""
    return encode_ble_name(text).ljust(BLE_NAME_FIELD_SIZE, b"\x00")


def verify_ble_name_area(fw: bytes) -> None:
    """写入前的**结构性前置检查**（不依赖固件哈希）。

    检查字段后面仍是代码序言、字段是「非空内容 + 0x00 填充」、有效内容
    不超过原厂长度。任何一项不符都拒绝改写，避免把别的数据当名字覆盖。
    """
    off, size = BLE_NAME_OFFSET, BLE_NAME_FIELD_SIZE
    if len(fw) < off + size + len(BLE_NAME_AREA_GUARD):
        raise BleNameError("固件过小，不包含蓝牙名称字段")
    guard = bytes(fw[off + size: off + size + len(BLE_NAME_AREA_GUARD)])
    if guard != BLE_NAME_AREA_GUARD:
        raise BleNameError(
            f"0x{off + size:X} 处不是预期的代码序言 "
            f"({guard.hex(' ') if guard else '空'} ≠ "
            f"{BLE_NAME_AREA_GUARD.hex(' ')})，"
            f"该固件可能不是本工具适用的布局，已拒绝改写蓝牙名称")
    field = bytes(fw[off:off + size])
    z = field.find(0)
    if z <= 0:
        raise BleNameError("固件蓝牙名称字段为空或缺少 0x00 终止符")
    if any(field[z:]):
        raise BleNameError("固件蓝牙名称字段在 0x00 之后仍有非零数据，格式异常")
    if z > BLE_NAME_MAX_BYTES:
        raise BleNameError(
            f"固件蓝牙名称字段有效长度 {z} 字节 > 上限 "
            f"{BLE_NAME_MAX_BYTES} 字节，格式异常")


def read_ble_name(fw: bytes) -> str:
    """从固件读回蓝牙名称（按 ANSI 解码，用于报告/校验）。"""
    off, size = BLE_NAME_OFFSET, BLE_NAME_FIELD_SIZE
    raw = bytes(fw[off:off + size]).split(b"\x00", 1)[0]
    return raw.decode(BLE_NAME_ENCODING, errors="replace")


def plan_ble_name(fw: bytes, text: str) -> List[Change]:
    """计算蓝牙名称字段的字节改动（不写入）。名称与固件一致时返回空列表。

    完全一致时不做结构性前置检查 —— 「只改键、不改名称」的场景不应因为
    名称区的布局校验而受影响；只有真的要写这个区域时才做 `verify_ble_name_area`。
    """
    target = ble_name_bytes(text)
    off = BLE_NAME_OFFSET
    if bytes(fw[off:off + BLE_NAME_FIELD_SIZE]) == target:
        return []
    verify_ble_name_area(fw)
    return [Change(off + i, fw[off + i], b, "BLE-name")
            for i, b in enumerate(target) if fw[off + i] != b]


def apply_ble_name(fw: bytearray, text: str) -> List[Change]:
    """把蓝牙名称写入固件 0x21228（ANSI + 0x00，剩余补 0）。

    返回实际发生变化的字节列表；名称与固件当前值一致时为 0 处改动
    （完全不触碰设备独有区）。写入范围严格限定在 0x21228..0x2123F。
    """
    changes = plan_ble_name(fw, text)
    if changes:
        off = BLE_NAME_OFFSET
        fw[off:off + BLE_NAME_FIELD_SIZE] = ble_name_bytes(text)
    return changes
