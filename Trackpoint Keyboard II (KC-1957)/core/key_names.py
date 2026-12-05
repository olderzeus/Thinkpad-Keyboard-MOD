"""键名表（logical_layouts CSV）加载与查询 —— 纯 Python，无 Qt 依赖。

CSV 格式（首行表头 ID,default,shifted）：
    ID,default,shifted
    04,a,A
    AF,Fn,
    D5,Media 01,

- 以 key_id（十六进制）为键查默认/上档名称。
- 标准表保留旧版 Fn(0xAF) 等历史名称；2026-11-30 起 Fn 的 key_id 改为 0xFF，
  由 name() 特判显示。0xAF 仍保留 CSV 原值，但不再作为可写目标。
- 板体媒体标记(0xD5–0xD8)、麦克风(0xCD)、小键盘(0x5C/0x5E) 等沿用 CSV 名称。
"""

from __future__ import annotations

import csv
import io
from typing import Dict, List, Optional, Tuple

# 2026-11-30：Fn 的 key_id = 0xFF（旧 0xAF 作废）。本地常量避免与 board 循环 import。
FN_KEY_ID = 0xFF


def _read_text_any(path: str) -> str:
    """读取文本并自动识别编码。

    用户常用记事本 / Excel 把 CSV 另存为 **ANSI(GBK)**，若强行按 UTF-8 读会在
    中文处抛 ``UnicodeDecodeError`` 导致程序起不来。这里依次尝试
    UTF-8(BOM) → UTF-8 → GBK → GB18030，最后以替换字符兜底，保证**不崩**。
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 固件可写入的单字节目标判据（2026-11-15 用户口径）
# ---------------------------------------------------------------------------
# 三张表都是 128 槽、每槽 **1 字节**：
#   layer0  BLE @0x2CBF0 / 2.4G @0x4A6FA（fwmap.ALLOWED_MIN..MAX）
#   Fn 层  键码表 @0x4AC00、mods 位图 @0x4AC80
# fwmod._parse_layer0_value() 与 fwstage3._parse_target() 只接受 17 个媒体
# 槽码（原厂 0x00F0–0x00FB / 播放 0x0100–0x0104，落地单字节标记），
# 其余 4 位/16 位码一律拒绝；0x0221 这类值只能做方案层标识，**不能**作为界面可选目标。
KEYCODE_MIN, KEYCODE_MAX = 0x04, 0xE7

# FUN_00044550 会把这些单字节码劫持为内部哨兵（0xA0–0xB4 Consumer 槽、
# 0xB5–0xC8 厂商扩展报告；0xDB 扩展报告、0xDF 是 2.4G GPIO 伪键），
# 写进键码表得不到普通按键行为。2026-11-30 起 Fn 改为 0xFF，0xAF 不再是
# 「任何键可重设为 Fn」的特例，恢复为内部哨兵码并从候选里排除。
FW_INTERNAL_CODES = frozenset(range(0xA0, 0xC9)) | {0xDB, 0xDF}

# 原厂 F1–F12 媒体键码 0x3A–0x45：门 C 实机标定确认是原厂 Fn 组合的真实键码，
# 门 B 设计 §3.2 用它复用原厂媒体替换表。允许作为界面候选写入两层键码表。
# 注意 0x3A–0x45 已在 KEYCODE_MIN..MAX 内，默认就是可用的；此处仅作文档标记。
FKEY_CODE_RANGE = range(0x3A, 0x46)

# Fn 层私有多媒体标记 0xF0–0xFE（15 槽统一编码，2026-12-02 新口径）：
# 2 位写法不是真实键码，候选里通过媒体槽给出，不作为普通键码放行；0xFF=Fn 另判。
FN_MARKER_CODES = frozenset(range(0xF0, 0xFF))


def unsupported_reason(key_id: int, names: "KeyNameTable",
                      *, allow_fn: bool = True) -> str:
    """返回「不可作为界面候选」的原因；可选项返回空串。

    这是判据的**单一事实来源**：`is_supported_code()` 与右键矩阵的
    tooltip 都走这里，避免界面与固件约束各写一套而漂移。
    """
    # Fn(0xFF) 是层键目标：第一层可选（allow_fn=True），第二层排除。
    # 0xFF 虽超出键盘页 0x04–0xE7，但作为 Fn 层键由固件特殊处理，单独放行。
    if key_id == FN_KEY_ID:
        return "" if allow_fn else "Fn 是层键，不能作为 Fn 第二层目标"
    if not KEYCODE_MIN <= key_id <= KEYCODE_MAX:
        return "超出固件可写键盘页 0x04–0xE7"
    if not names.has_name(key_id):
        return "Layout CSV 无此键码定义"
    if names.name(key_id).startswith("*"):
        return "HID 保留 / 特殊项（CSV 以 * 标注）"
    if key_id in FW_INTERNAL_CODES:
        return "固件内部哨兵码（Consumer 槽 / 厂商扩展报告 / GPIO 伪键）"
    if key_id in FN_MARKER_CODES:
        return "Fn 层私有多媒体标记区（方案层请用槽码 0x00F0–0x00FB）"
    return ""


def is_supported_code(key_id: int, names: "KeyNameTable",
                      *, allow_fn: bool = True) -> bool:
    """该 2 位键码能否**直接写入固件的 1 字节槽**并得到预期行为。

    判据（与 fwmap / fwmod / fwstage3 的实际约束一致）：

    - 落在键盘页 ``0x04–0xE7``（``0x00–0x03`` 是 No Event/Error*，
      ``0xE8–0xFF`` 超出标准键盘页）；
    - 当前 Layout CSV 有可读名称，且不是作者标注的 ``*`` 保留/特殊项
      （``*Reserved`` / ``*Out`` / ``*Execute`` 等）；
    - 不属于固件内部哨兵区，也不属于 Fn 层私有标记区；
    - ``0xFF``(Fn) 只在 layer0 可选，Fn 第二层的目标排除它；``0xAF`` 是内部哨兵码。
    """
    return unsupported_reason(key_id, names, allow_fn=allow_fn) == ""


class KeyNameTable:
    """从 logical_layouts CSV 构建的 key_id → 名称 查表。"""

    def __init__(self, path: str):
        # key_id -> (default, shifted)
        self._names: Dict[int, Tuple[str, str]] = {}
        self.source = path
        self._load(path)

    def _load(self, path: str) -> None:
        text = _read_text_any(path)
        reader = csv.reader(io.StringIO(text))
        try:
            next(reader)  # 跳过表头
        except StopIteration:
            return
        for row in reader:
            if len(row) < 2:
                continue
            token = row[0].strip()
            if not token:
                continue
            try:
                kid = int(token, 16)
            except ValueError:
                continue
            default = row[1].strip()
            shifted = row[2].strip() if len(row) > 2 else ""
            self._names[kid] = (default, shifted)

    # -- 查询 ---------------------------------------------------------------
    def name(self, key_id: int, shifted: bool = False) -> str:
        """返回可读名称；无名者回退到 '0xXX'。

        2026-11-30：Fn 的 key_id 定为 0xFF（旧 0xAF 作废）。Layout CSV 里
        0xFF 叫 "Macro 24"，这里统一显示为 "Fn"，与界面/文档口径一致。
        """
        if key_id == FN_KEY_ID:
            return "Fn"
        entry = self._names.get(key_id)
        if entry is not None:
            default, shifted_name = entry
            if shifted and shifted_name:
                return shifted_name
            if default:
                return default
        return f"0x{key_id:02X}"

    def has_name(self, key_id: int) -> bool:
        entry = self._names.get(key_id)
        return bool(entry and entry[0])

    def usage_options(self) -> List[Tuple[int, str]]:
        """返回所有「有名」用法的 (key_id, 名称) 列表，按 key_id 升序。"""
        out = []
        for kid in sorted(self._names):
            default, _ = self._names[kid]
            if default:
                out.append((kid, default))
        return out

    def csv_options(self) -> List[Tuple[int, str]]:
        """返回当前 Layout CSV 的**全部有效行**：(key_id, 显示文本)，按 key_id 升序。

        「有效行」= 解析出合法十六进制 ID 的每一行（含 `default` 为空的
        保留/未定义码），即 0x00–0xFF 全 256 项，**不按盘体键集合、不按
        HID 可支持范围做任何筛选**。

        ⚠ 这是**底层全量数据**（供 `csv_grid()`、旧测试、名称解析使用）。
        界面候选列表一律改用 :meth:`supported_options()`：固件三张表每槽
        只有 1 字节，只应列出能直接写入并得到预期行为的键码。

        显示文本：
        - 有实际显示内容（default 非空）→ 原样返回名称，如 ``a`` / ``LCtrl``；
        - 无实际显示内容（default 为空）→ 以括号方式返回十六进制码 ``(0x01)``。
        """
        out = []
        for kid in sorted(self._names):
            default, _ = self._names[kid]
            out.append((kid, default if default else f"(0x{kid:02X})"))
        return out

    def supported_options(self, *,
                          allow_fn: bool = True) -> List[Tuple[int, str]]:
        """界面候选：只保留**能直接写进固件 1 字节槽**的 2 位键码。

        `allow_fn=True`（第一层 layer0）：0xFF(Fn) 可选 —— 用户口径「任何键
        都可以重设为 Fn」。`allow_fn=False`（Fn 第二层）：排除 0xFF，因为
        Fn 是层键，不是可上报键码。
        """
        return [(kid, label) for kid, label in self.csv_options()
                if is_supported_code(kid, self, allow_fn=allow_fn)]

    def csv_grid(self) -> List[List[Tuple[int, str]]]:
        """把 :meth:`csv_options` 排成 16×16 矩阵，供右键快速设定使用。

        返回 16 行 × 16 列，``grid[row][col] = (key_id, 显示文本)``，
        其中 ``key_id = row * 16 + col``（row/col 对应高/低半字节）。
        当前 Layout 若缺某个 ID，该格用 ``(kid, "(0xXX)")`` 占位。
        """
        opts = dict(self.csv_options())
        grid: List[List[Tuple[int, str]]] = []
        for row in range(16):
            line: List[Tuple[int, str]] = []
            for col in range(16):
                kid = row * 16 + col
                line.append((kid, opts.get(kid, f"(0x{kid:02X})")))
            grid.append(line)
        return grid

    def target_options(self, key_ids=None,
                       allow_fn: bool = False) -> List[Tuple[int, str]]:
        """返回「可映射目标」列表。

        - 若提供 `key_ids`（盘体 .cfg 里实际存在的键码集合），则**完全按盘体定义**
          输出 —— LCtrl 等修饰键、媒体键都会包含，因为它们在盘体里都是可重定义按键。
        - 否则回退到保守集合：`0x04–0xA4` + 修饰键 `0xE0–0xE7`。
        - `allow_fn=True`（**普通层 layer0 用**）：把 Fn(0xFF) 也列为可选目标。
          用户口径「任何键都可以重设为 Fn」——整张矩阵都可自定义，
          因此 **无论盘体 cfg 是否定义了 Fn 键，该选项都无条件可用**。

        默认 `allow_fn=False`（**Fn 第二层的目标**）：仍排除 Fn。Fn+某键
        再输出一个 Fn 没有意义，且会与层判定冲突。
        """
        out = []
        for kid in sorted(self._names):
            if kid == FN_KEY_ID:
                if allow_fn:
                    out.append((kid, "Fn"))
                continue
            if key_ids is not None:
                if kid not in key_ids:
                    continue
            else:
                if not ((0x04 <= kid <= 0xA4)
                        or (0xE0 <= kid <= 0xE7)):
                    continue
            default, _ = self._names[kid]
            if default:
                out.append((kid, default))
        if allow_fn and not any(kid == FN_KEY_ID for kid, _ in out):
            out.append((FN_KEY_ID, "Fn"))   # 名称表本身没收录 FF 时也要能选
        out.sort(key=lambda kv: kv[0])
        return out

    def __len__(self) -> int:
        return len(self._names)


# Consumer 页（0x0C）用法 —— 以原厂固件 consumer 表 @0x4A6B8 的实测为准。
# 现在只用于**名称解析**（键帽/旧方案显示、HID CODE 实时监控的 usage 命名），
# **不再作为界面候选目标**：固件三张表每槽 1 字节，0x0221 这类 16 位值
# 写不进去（2026-11-15 用户口径）。原厂 F1–F12 的 12 项功能由
# core/fn_media.py 的单字节槽码提供。详见 docs/HID_SUPPORT.md。
# 注意：按 USB HID Usage Tables / 微软 Keyboard Scan Code Spec，
#   0xE9 = Volume Increment（音量 +）、0xEA = Volume Decrement（音量 −）。
# 2026-11-15 蓝牙实机导出 hid_codes.csv 印证：0xEA → VK_VOLUME_DOWN(0xAE)、
# 0xE9 → VK_VOLUME_UP(0xAF)。此前两者标反，会让界面「音量 +」实际下发音量减。
CONSUMER_USAGES: List[Tuple[int, str]] = [
    (0xE2, "静音"),
    (0xE9, "音量+"),
    (0xEA, "音量-"),
    (0xCD, "播放/暂停"),
    (0xB5, "下一曲"),
    (0xB6, "上一曲"),
    (0xB7, "停止"),
    (0xB8, "弹出"),
    (0x6F, "亮度+"),
    (0x70, "亮度-"),
    (0x221, "搜索"),
    (0x223, "主页"),
    (0x224, "后退"),
    (0x225, "前进"),
    (0x226, "停止"),
    (0x227, "刷新"),
    (0x22A, "收藏夹"),
    (0x18A, "邮件"),
    (0x192, "计算器"),
    (0x194, "浏览器"),
]

# 无需厂商驱动、OS 原生即可生效的 Consumer 用法（推荐 / 保证项）。
CONSUMER_NATIVE = frozenset({
    0xE2, 0xE9, 0xEA, 0xCD, 0xB5, 0xB6, 0xB7, 0xB8,
    0x221, 0x223, 0x224, 0x225, 0x226, 0x227, 0x22A,
    0x18A, 0x192, 0x194,
})

# 亮度用法：2026-11-15 蓝牙实机确认键盘确实以标准 Consumer 用法上报
# （10 6F 00 / 10 70 00），但主机是否真的调节亮度仍取决于显示器 DDC/CI
# 或厂商支持；故仍单独归类为「主机动作需支持」，不是「不上报」。
CONSUMER_DRIVER = frozenset({0x6F, 0x70})
