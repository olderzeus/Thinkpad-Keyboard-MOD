"""设备身份（BLE 唯一码 / 2.4G 配对 ID）读写工具。

存储位置：主 Flash 用户区 ``0x78000..0x7AFFF`` 的记录流，记录格式::

    [len] [type] [marker] [len^type^marker] + len 字节数据

- ``0C 04 F3 FB``（type 4，len 12）记录的数据前 **6 字节** = BLE 静态地址（小端）；
- ``0C 03 F3 FC``（type 3，len 12）记录的数据 12 字节 = 2.4G 对码 ID。

同一记录在用户区里可能有多条（工厂块 + 运行时追加），**蓝牙 ID 必须全部改写**，
否则“哪条生效”不确定；2.4G 配对 ID 同理。
"""
from __future__ import annotations

from typing import List, Optional, Tuple

USER_LO = 0x78000
USER_HI = 0x7B000

BLE_MAGIC = bytes((0x0C, 0x04, 0xF3, 0xFB))
G24_MAGIC = bytes((0x0C, 0x03, 0xF3, 0xFC))
BLE_ID_LEN = 6
G24_ID_LEN = 12


class DeviceIdError(ValueError):
    """身份码解析/校验失败。"""


def _payload_offsets(data: bytes, magic: bytes, length: int,
                     lo: int = USER_LO, hi: int = USER_HI) -> List[int]:
    """返回 magic 之后 payload 的起始偏移列表（限定在用户区）。"""
    out: List[int] = []
    end = min(hi, len(data))
    i = data.find(magic, lo, end)
    while i != -1:
        payload = i + len(magic)
        if payload + length <= end:
            out.append(payload)
        i = data.find(magic, i + 1, end)
    return out


def ble_id_offsets(data: bytes) -> List[int]:
    return _payload_offsets(data, BLE_MAGIC, BLE_ID_LEN)


def g24_id_offsets(data: bytes) -> List[int]:
    return _payload_offsets(data, G24_MAGIC, G24_ID_LEN)


def default_ble_id(img: bytes) -> Optional[bytes]:
    """基线镜像里的 BLE 唯一码（取第一条记录）。"""
    offs = ble_id_offsets(img)
    return img[offs[0]:offs[0] + BLE_ID_LEN] if offs else None


def default_g24_id(img: bytes) -> Optional[bytes]:
    offs = g24_id_offsets(img)
    return img[offs[0]:offs[0] + G24_ID_LEN] if offs else None


def apply_ble_id(img: bytearray, value: bytes) -> int:
    """把用户区**所有** 0C04F3FB 记录后的 6 字节替换为 value；返回替换条数。"""
    if len(value) != BLE_ID_LEN:
        raise DeviceIdError(f"蓝牙 ID 必须是 {BLE_ID_LEN} 字节，实际 {len(value)}")
    offs = ble_id_offsets(bytes(img))
    for off in offs:
        img[off:off + BLE_ID_LEN] = value
    return len(offs)


def apply_g24_id(img: bytearray, value: bytes) -> int:
    """把用户区**所有** 0C03F3FC 记录后的 12 字节替换为 value；返回替换条数。"""
    if len(value) != G24_ID_LEN:
        raise DeviceIdError(f"2.4G 配对 ID 必须是 {G24_ID_LEN} 字节，实际 {len(value)}")
    offs = g24_id_offsets(bytes(img))
    for off in offs:
        img[off:off + G24_ID_LEN] = value
    return len(offs)


def format_hex(value: bytes) -> str:
    return " ".join(f"{b:02X}" for b in value)


def parse_hex(text: str, length: int, what: str) -> bytes:
    """把 ``B8 0F 36 08 0E D3`` / ``B80F36080ED3`` 解析成字节串。"""
    cleaned = "".join(ch for ch in (text or "") if ch not in " \t-:_,;")
    if not cleaned:
        raise DeviceIdError(f"{what}不能为空")
    if len(cleaned) % 2:
        raise DeviceIdError(f"{what}的十六进制位数为奇数：{text!r}")
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError as exc:
        raise DeviceIdError(f"{what}不是合法十六进制：{text!r}") from exc
    if len(raw) != length:
        raise DeviceIdError(
            f"{what}必须是 {length} 字节（{length * 2} 位十六进制），"
            f"实际 {len(raw)} 字节")
    return raw


def describe(img: bytes) -> Tuple[Optional[bytes], int, Optional[bytes], int]:
    """返回 (BLE ID, 条数, 2.4G ID, 条数)。"""
    bo = ble_id_offsets(img)
    go = g24_id_offsets(img)
    ble = img[bo[0]:bo[0] + BLE_ID_LEN] if bo else None
    g24 = img[go[0]:go[0] + G24_ID_LEN] if go else None
    return ble, len(bo), g24, len(go)
