"""Profile（方案）JSON 模型。

一份方案只有下列字段，没有旧格式、没有兼容分支：

    {
      "schema": "kc1957.profile/1",
      "name": "我的方案",
      "board_ref": "45N2211(X220).cfg",
      "ble_name": "TrackPoint Keyboard II",
      "remap": {
        "layer0":    { "0xA5": "0xFF", "0x04": "0x05" },
        "fn_hotkey": { "0x02": { "mods": [], "target": "0xF0" } }
      }
    }

唯一键引用 = ``key_address``（``0xNN``；GPIO = ``0xFF``）。key_id 会重复，
绝不作为引用。方案里没有 ``ref_kind`` / ``routing`` / ``kind`` /
``fnlock_default`` / ``trackpoint_speed`` / ``macros`` / ``fn_media`` /
``hotkey2`` / ``fn_behavior`` 等字段；读入任何未知字段立即报错，由配置工具
重新导出，而不是静默兼容。

数据口径（2026-12-01 用户最终口径）：
- ``layer0``：电气地址 → 生效 key_id。生效值 ``0xFF`` 则该键是 Fn 源
  （矩阵取电气地址，GPIO 取 0xFF 哨兵，多源 OR）；GPIO 生效 ``0xE0``
  则 GPIO 是 LCtrl，不再是 Fn。cfg 只读，仅提供默认布局和默认 key_id。
- ``fn_hotkey``：Fn + 该电气地址的第二层定义。只有 ``mods``（0–4 个
  Win/Ctrl/Alt/Shift）和 ``target``（HID 码或媒体槽 ``0xF0``–``0xFB``）。
  类型由 target 派生，不单独存储：媒体槽 → 忽略 mods；其余 → 热键。
- ``ble_name``：蓝牙 GAP 设备名，写固件 0x21228；空串表示尚未填写。

本模块只负责 load/save/校验结构，不触碰固件。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from core import fn_media, fwmap

SCHEMA_VERSION = "kc1957.profile/1"

_VALID_MODS = ("Win", "Ctrl", "Alt", "Shift")

# 允许出现的字段集合：多一个都报错，杜绝"兼容"入口。
_TOP_FIELDS = frozenset(("schema", "name", "board_ref", "ble_name", "remap"))
_REMAP_FIELDS = frozenset(("layer0", "fn_hotkey"))
_HOTKEY_FIELDS = frozenset(("mods", "target"))


class ProfileError(ValueError):
    """Profile 校验/解析错误。"""


def _reject_unknown(d: dict, allowed: frozenset, where: str) -> None:
    extra = sorted(set(d) - allowed)
    if extra:
        raise ProfileError(
            f"{where} 含已废弃字段：{', '.join(extra)}；"
            "方案只接受唯一 key_address 口径，请用配置工具重新导出"
        )


@dataclass
class FnHotkey:
    """单个 Fn+热键（第二层）定义：只有修饰键 + 目标键。

    ``kind`` 是内存中只读派生属性（媒体 / 热键 / 无目标），不写入 JSON，
    也不作为构造参数；类型完全由 target 决定。
    """

    mods: List[str] = field(default_factory=list)
    target: Optional[str] = None

    @property
    def is_media(self) -> bool:
        """目标是否为媒体槽码（此时 mods 一律不注入）。"""
        return fn_media.parse_media_target(self.target) is not None

    @property
    def kind(self) -> str:
        """派生类型：媒体 → media；普通目标 → hotkey；无目标 → off。"""
        if self.target is None:
            return "off"
        return "media" if self.is_media else "hotkey"

    def to_dict(self) -> dict:
        d: Dict[str, object] = {"mods": list(self.mods)}
        if self.target is not None:
            d["target"] = self.target
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "FnHotkey":
        if not isinstance(d, dict):
            raise ProfileError(f"fn_hotkey 条目必须是对象：{d!r}")
        _reject_unknown(d, _HOTKEY_FIELDS, "fn_hotkey 条目")
        mods = d.get("mods", [])
        if not isinstance(mods, list) or not all(isinstance(m, str) for m in mods):
            raise ProfileError(f"fn_hotkey.mods 必须是字符串数组：{mods!r}")
        for m in mods:
            if m not in _VALID_MODS:
                raise ProfileError(f"fn_hotkey.mods 含非法修饰键：{m!r}")
        target = d.get("target")
        if target is not None and not isinstance(target, str):
            raise ProfileError(f"fn_hotkey.target 必须是十六进制字符串：{target!r}")
        return cls(mods=list(mods), target=target)


@dataclass
class Remap:
    layer0: Dict[str, str] = field(default_factory=dict)
    fn_hotkey: Dict[str, FnHotkey] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "layer0": dict(self.layer0),
            "fn_hotkey": {k: v.to_dict() for k, v in self.fn_hotkey.items()},
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Remap":
        if not isinstance(d, dict):
            raise ProfileError(f"remap 必须是对象：{d!r}")
        _reject_unknown(d, _REMAP_FIELDS, "remap")
        layer0 = d.get("layer0") or {}
        fn_hotkey_raw = d.get("fn_hotkey") or {}
        if not isinstance(layer0, dict) or not isinstance(fn_hotkey_raw, dict):
            raise ProfileError("remap.layer0 / remap.fn_hotkey 必须是对象")
        for k, v in layer0.items():
            if not isinstance(k, str) or not isinstance(v, str):
                raise ProfileError(f"layer0 条目必须是字符串→字符串：{k!r}={v!r}")
        fn_hotkey = {k: FnHotkey.from_dict(v) for k, v in fn_hotkey_raw.items()}
        return cls(layer0=dict(layer0), fn_hotkey=fn_hotkey)


@dataclass
class Profile:
    name: str
    board_ref: str
    schema: str = SCHEMA_VERSION
    remap: Remap = field(default_factory=Remap)
    ble_name: str = fwmap.DEFAULT_BLE_NAME

    # -- 校验 ---------------------------------------------------------------
    def validate(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ProfileError("profile.name 必须是非空字符串")
        if not isinstance(self.board_ref, str) or not self.board_ref:
            raise ProfileError("profile.board_ref 必须指向一个 board 定义文件")
        if self.schema != SCHEMA_VERSION:
            raise ProfileError(
                f"不支持的 schema 版本：{self.schema!r}（需要 {SCHEMA_VERSION}）"
            )
        if not isinstance(self.ble_name, str):
            raise ProfileError("ble_name 必须是字符串")
        if self.ble_name:
            # 空串 = 编辑框尚未填写，允许保存；生成补丁时由 fwmap 严格阻断。
            try:
                fwmap.validate_ble_name(self.ble_name)
            except fwmap.BleNameError as exc:
                raise ProfileError(f"ble_name 非法：{exc}") from exc

    # -- 序列化 -------------------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "schema": self.schema,
            "name": self.name,
            "board_ref": self.board_ref,
            "ble_name": self.ble_name,
            "remap": self.remap.to_dict(),
        }

    def save(self, path: str) -> None:
        self.validate()
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)
            fh.write("\n")

    # -- 工厂 ---------------------------------------------------------------
    @classmethod
    def load(cls, path: str) -> "Profile":
        try:
            with open(path, "r", encoding="utf-8") as fh:
                d = json.load(fh)
        except FileNotFoundError as exc:
            raise ProfileError(f"找不到方案文件：{path}") from exc
        except json.JSONDecodeError as exc:
            raise ProfileError(f"方案 JSON 解析失败：{exc}") from exc
        if not isinstance(d, dict):
            raise ProfileError("方案根必须是 JSON 对象")
        p = cls.from_dict(d)
        p.validate()  # 加载即校验，拒绝结构非法/枚举非法的方案
        return p

    @classmethod
    def from_dict(cls, d: dict) -> "Profile":
        if not isinstance(d, dict):
            raise ProfileError("方案根必须是 JSON 对象")
        _reject_unknown(d, _TOP_FIELDS, "方案根")
        try:
            return cls(
                schema=str(d.get("schema", SCHEMA_VERSION)),
                name=str(d.get("name", "")),
                board_ref=str(d.get("board_ref", "")),
                remap=Remap.from_dict(d.get("remap") or {}),
                ble_name=str(d.get("ble_name", fwmap.DEFAULT_BLE_NAME)),
            )
        except (TypeError, ValueError) as exc:
            raise ProfileError(f"方案字段类型错误：{exc}") from exc

    @classmethod
    def create_default(cls, name: str, board_ref: str) -> "Profile":
        """创建一个空白方案（所有映射为空）。"""
        p = cls(name=name, board_ref=board_ref)
        p.validate()
        return p
