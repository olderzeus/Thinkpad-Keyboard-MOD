"""门 F 地址映射真值自检 —— 电气 `key_address` → 固件表索引的显式映射。

用户口径（2026-12-01，第 2 点）：
    键码表 stride 在两侧都是每行 8 字节，但 cfg 的 `key_address = (row<<4)|col`
    是**电气口径**；生成期必须做地址→表索引的显式映射测试，不能靠伪代码推测。
    这个问题，与原固件保持一致的键码存储序列和修饰键数据。

本模块把这个映射**显式化、可测试化**，并用两份原厂镜像 + 两份 cfg 做真值闭环：

1. `address_to_index(addr)`：电气地址 `(row<<4)|col` → 表索引 `row*8+col`，
   显式拒绝 GPIO(0xFF)、col≥8、row≥16（stride=8 硬约束）。
2. `index_to_address(idx)`：反函数，用于报告与测试。
3. `verify_factory_map(fw, board)`：用**原固件键码表真值**验证
   `fw[BLE_TABLE+idx]` / `fw[G24_TABLE+idx]` 与该键 cfg `key_id` 的关系：
   - 两侧都等于 key_id → 命中（同一电气地址在两张表同一索引）；
   - 两侧都为 0x00 → 原厂空槽（MOD 可写，见报告）；
   - cfg `key_id=0xFF` 的矩阵 Fn 源（如 C4）→ Fn 是 MOD 语义、走门 E V7
     帧末矩阵态识别，**不写键码表**；原厂该位置存的是普通键码
     （KC1957=0x00 空槽 / WK8855=0xE0 LCtrl），两侧相等也不构成映射错误，放行；
   - 已知例外 r12c2（BLE=0xE7 / 2.4G=0x00）→ 两侧原厂本就不同，放行；
   - 其余不一致 → **error**，说明映射口径与固件实际存储不符，阻断生成。
4. `factory_modifier_slots(fw)`：从原固件表提取修饰键 0xE0–0xE7 的索引位置，
   供门 F 第二层热键写 modifier 时复用同一套存储序列（不另造映射）。

**只读模块**：不写固件、不接默认生成路径；供生成期自检与单测调用。
事实来源：`KC1957_88.bin` / `KC410K_88.bin` 原厂键码表 +
`docs/GATE_C_CALIBRATION.md`（电气口径与两侧一致性）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from core import fwmap
from core.board import BoardDef, GPIO_SENTINEL, FN_KEY_ID

# 两侧键码表 stride 硬事实（门 A 已确认；本模块以真值测试守护，不靠伪代码推测）
STRIDE = fwmap.COLS          # 8
ROWS = fwmap.ROWS            # 16
TABLE_SIZE = fwmap.TABLE_SIZE  # 128

# 已知原厂两侧差异：r12c2（电气地址 0xC2，key_id=0xE7 RWin）
# BLE 表 = 0xE7、2.4G 表 = 0x00 —— 原厂即如此，不是映射错误。
KNOWN_FACTORY_DIFF = {(12, 2): (0xE7, 0x00)}


class GateFMapError(ValueError):
    """地址映射或真值自检失败。"""


@dataclass(frozen=True)
class MapIssue:
    level: str      # "error" / "warning"
    code: str
    message: str


def address_to_index(address: Optional[int]) -> Optional[int]:
    """电气地址 `(row<<4)|col` → 固件表索引 `row*8+col`。

    - `None` / GPIO(0xFF) → None（不进矩阵表）；
    - col≥8 或 row≥16 → None（stride=8 的 16×8 矩阵放不下）；
    - 其余返回 `row*8+col`（0..127）。
    """
    if address is None or address == GPIO_SENTINEL:
        return None
    if not (0 <= address <= 0xFF):
        return None
    row = (address >> 4) & 0x0F
    col = address & 0x0F
    if row >= ROWS or col >= STRIDE:
        return None
    return row * STRIDE + col


def index_to_address(idx: int) -> Optional[int]:
    """`address_to_index` 的反函数：表索引 → 电气地址 `(row<<4)|col`。"""
    if not (0 <= idx < TABLE_SIZE):
        return None
    row, col = divmod(idx, STRIDE)
    return (row << 4) | col


def _factory_pair(fw: bytes, idx: int) -> Tuple[int, int]:
    return (fw[fwmap.BLE_TABLE + idx], fw[fwmap.G24_TABLE + idx])


def verify_factory_map(fw: bytes, board: BoardDef
                       ) -> Tuple[List[MapIssue], Dict[int, Tuple[int, int]]]:
    """用原固件真值验证电气地址→表索引映射，返回 (问题列表, 命中表)。

    命中表 ``{idx: (ble_byte, g24_byte)}`` 仅收录两侧都等于 cfg key_id 的键；
    原厂空槽与已知差异单独计数，不进命中表。出现**未解释的不一致**即 error，
    使生成期无法带着错误映射继续。
    """
    issues: List[MapIssue] = []
    hits: Dict[int, Tuple[int, int]] = {}
    empty = 0
    known = 0

    for cell in board.present_keys():
        if cell.is_gpio or cell.address is None:
            continue
        idx = address_to_index(cell.address)
        if idx is None:
            issues.append(MapIssue(
                "error", "unmappable-address",
                f"键 0x{cell.address:02X}(key_id=0x{cell.key_id:02X}) "
                f"不是合法 16×8 电气地址（stride=8）"))
            continue
        ble, g24 = _factory_pair(fw, idx)
        key = cell.key_id
        row, col = divmod(idx, STRIDE)

        # Fn 源（矩阵 key_id=0xFF）：门 E V7 走帧末矩阵态识别，不写键码表。
        # 该电气位置在原厂表存的是普通键码（KC1957=0x00 / WK8855=0xE0），
        # 与 MOD 的 Fn 值 0xFF 必然不等；这不是映射口径错误，放行并记 warning。
        if key == FN_KEY_ID:
            issues.append(MapIssue(
                "warning", "fn-source-matrix",
                f"电气地址 0x{cell.address:02X} → idx={idx}(r{row}c{col}) "
                f"key_id=0xFF 为矩阵 Fn 源，门 E V7 走帧末矩阵态识别（不写键码表）；"
                f"原厂 BLE=0x{ble:02X} / 2.4G=0x{g24:02X} 为普通键码，非映射错误"))
            continue

        if ble == key and g24 == key:
            hits[idx] = (ble, g24)
        elif ble == 0 and g24 == 0:
            empty += 1
            issues.append(MapIssue(
                "warning", "factory-empty-slot",
                f"电气地址 0x{cell.address:02X} → idx={idx}(r{row}c{col}) "
                f"在原厂两侧表均为 0x00（空槽），MOD 定义将写入新键码"))
        elif (row, col) in KNOWN_FACTORY_DIFF and (ble, g24) == KNOWN_FACTORY_DIFF[(row, col)]:
            known += 1
            issues.append(MapIssue(
                "warning", "factory-two-sided-diff",
                f"r{row}c{col}(0x{cell.address:02X}) 原厂 BLE=0x{ble:02X} / "
                f"2.4G=0x{g24:02X} 本就不同，非映射错误"))
        else:
            issues.append(MapIssue(
                "error", "factory-map-mismatch",
                f"电气地址 0x{cell.address:02X} → idx={idx}(r{row}c{col}) "
                f"期望 key_id=0x{key:02X}，原厂 BLE=0x{ble:02X} / "
                f"2.4G=0x{g24:02X}；映射口径与固件实际存储不符"))

    return issues, hits


def factory_modifier_slots(fw: bytes) -> Dict[int, int]:
    """从原厂 BLE 表提取修饰键 0xE0–0xE7 的表索引。

    门 F 第二层热键写 modifier 时，按同一套存储序列落位，不另造映射。
    两侧修饰键位置一致（r12c2 差异只涉及 0xE7，不属于本函数返回范围）。
    """
    slots: Dict[int, int] = {}
    for idx in range(TABLE_SIZE):
        code = fw[fwmap.BLE_TABLE + idx]
        if 0xE0 <= code <= 0xE7:
            slots[code] = idx
    return slots


def report_lines(issues: List[MapIssue], hits: Dict[int, Tuple[int, int]]) -> List[str]:
    err = sum(1 for i in issues if i.level == "error")
    warn = sum(1 for i in issues if i.level == "warning")
    codes: Dict[str, int] = {}
    for i in issues:
        codes[i.code] = codes.get(i.code, 0) + 1
    detail = "、".join(f"{k}={v}" for k, v in sorted(codes.items())) or "无"
    return [
        f"电气地址→表索引自检：stride={STRIDE}，16×8=128 槽；"
        f"命中 {len(hits)} 键，error={err}，warning={warn}",
        f"分类：{detail}",
        "映射公式 idx=(addr>>4)*8+(addr&0xF)，经原厂 BLE/2.4G 键码表逐键真值验证",
    ]
