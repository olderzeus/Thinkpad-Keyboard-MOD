"""门 F 第二层数据层 —— 把 profile.fn_hotkey 写进两份独立的子表。

**纯数据模块**：只生成字节 + 静态校验，不改代码区、不刷机、不接默认刷写路径。
事实来源：`docs/GATE_F_DETAIL_DESIGN.md`、`docs/CAVE_LAYOUT_RULES.md`、
门 C/门 D 已实机验证的媒体 dst 口径、`core/gate_f_storage.py` 的落址常量、
`core/gate_f_map.py` 的电气地址→索引映射。

**2026-12-03 分区规则**：两模式配置数据独立存储（内容同源、物理分置）：
    BLE : mods @0x2E400 / target @0x2E500  （第一段，BLE 固件之后）
    2.4G: mods @0x4B000 / target @0x4B100  （第二段，2.4G 固件之后）
由同一 profile 生成两份相同内容，但互不覆盖，可各自演进。

子表布局（按电气索引 idx=(addr>>4)*8+(addr&0xF) 寻址，各 128 B）：
    mods    位图 bit0=Ctrl bit1=Alt bit2=Win bit3=Shift（媒体恒 0）
    target  目标单字节，统一编码：
            0x00        无定义（整层跳过）
            0x04..0xE7  热键 HID 键码
            0xF0..0xFE  媒体槽号（新 15 槽完整保留）
            0xFF        Fn 标记（仅编码保留，不产生输出）

**target 存的是统一槽号，不是任何一模式的 dst**。槽号→dst 的翻译由各模式代码
各自查表完成（BLE 表 @0x2E600，2.4G 表 @0x4B210），数据本体不绑定任何模式。

保留键（F1–F12/Esc/Del/Ctrl/Alt/Win/Shift/Fn）不得定义第二层，生成期拒绝。
无第二层定义时两表全 0，hook 读 target==0 不做任何改写 → 整层等价关闭。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from core import fn_media, gate_f_map, gate_f_storage
from core.board import FN_KEY_ID, BoardDef, KeyCell
from core.layout import key_ref
from core.profile import FnHotkey, Profile

# 保留键：不参与第二层定义（key_id 口径）
RESERVED_KEY_IDS = frozenset(
    set(range(0x3A, 0x46))          # F1–F12
    | {0x29, 0x4C}                  # Esc, Del
    | set(range(0xE0, 0xE8))        # Ctrl/Shift/Alt/Win 左右
    | {FN_KEY_ID}                   # Fn
)

MOD_BITS: Dict[str, int] = {"Ctrl": 0x01, "Alt": 0x02, "Win": 0x04, "Shift": 0x08}


class GateFDataError(ValueError):
    """第二层数据层结构性错误。"""


@dataclass(frozen=True)
class DataIssue:
    level: str      # "error" / "warning"
    code: str
    message: str


@dataclass
class Layer2Plan:
    mods: bytes
    target: bytes
    entries: Tuple[Tuple[int, int, int, int, str], ...] = ()  # (idx, addr, mods, target, code, label)
    skipped: Tuple[str, ...] = ()

    def regions(self) -> Tuple[Tuple[int, bytes, str], ...]:
        # 两模式各一份：BLE 在第一段、2.4G 在第二段，物理独立。
        return (
            (gate_f_storage.BLE_MODS_TABLE, self.mods, "BLE 第二层 mods 子表"),
            (gate_f_storage.BLE_TARGET_TABLE, self.target, "BLE 第二层 target 子表"),
            (gate_f_storage.L2_BASE + 0x000, self.mods, "2.4G 第二层 mods 子表"),
            (gate_f_storage.L2_BASE + 0x100, self.target, "2.4G 第二层 target 子表"),
        )


def _resolve_target(hk: FnHotkey) -> Tuple[Optional[int], Optional[int], Optional[str]]:
    """返回 (target_byte, kind, label)；拒绝时 (None, None, reason)。

    媒体目标写统一槽号 0xF0+n（12 槽全保留），不再写 BLE dst、不再按
    MEDIA_REUSABLE 拒绝；槽号→dst 的翻译交给各模式代码查各自的转换表。
    """
    slot = fn_media.parse_media_target(hk.target)
    if slot is not None:
        if slot.kind != "fkey":
            return None, None, f"媒体槽 {fn_media.short_label(slot.n)} 属旧播放控制路径，不可用于第二层"
        code = fn_media.MARKER_BASE + slot.n        # 0xF0 + n, n=0..11
        return code, 2, fn_media.short_label(slot.n)
    # 普通 HID 键码（2 位）
    s = str(hk.target or "").strip()
    body = s[2:] if s.lower().startswith("0x") else s
    if not body or len(body) > 2:
        return None, None, f"第二层目标 {hk.target!r} 不是 2 位 HID 码或 4 位媒体槽码"
    try:
        code = int(body, 16)
    except ValueError:
        return None, None, f"第二层目标 {hk.target!r} 解析失败"
    if not (0x04 <= code <= 0xE7):
        return None, None, f"第二层目标 0x{code:02X} 超出键盘页 0x04–0xE7"
    return code, 1, f"HID 0x{code:02X}"


def gate_d_media_reusable() -> Dict[int, Tuple[int, int]]:
    """门 D 已实机验证的 5 个可复用媒体 dst（延迟导入避免循环）。

    供转换表构建与报告查询；数据层写 target 时不再用它过滤 12 槽。
    """
    from core import gate_d_data
    return gate_d_data.MEDIA_REUSABLE


def build(board: BoardDef, profile: Optional[Profile]) -> Tuple[Optional[Layer2Plan], List[DataIssue]]:
    """按 profile.fn_hotkey 全量生成两张 128 B 子表（kind 由 target 编码隐含）。"""
    issues: List[DataIssue] = []
    size = gate_f_map.TABLE_SIZE
    mods = bytearray(size)
    target = bytearray(size)
    entries: List[Tuple[int, int, int, int, str]] = []
    skipped: List[str] = []

    if profile is None or not profile.remap.fn_hotkey:
        return Layer2Plan(bytes(mods), bytes(target)), []

    # ref（唯一 key_address）→ cell 索引；不认 key_id 写法
    addr_of: Dict[str, Tuple[int, KeyCell]] = {}
    for cell in board.present_keys():
        if cell.is_gpio or cell.address is None:
            continue
        addr_of[f"0x{cell.address:02X}"] = (int(cell.address), cell)

    for ref, hk in profile.remap.fn_hotkey.items():
        if hk.kind == "off" or not hk.target:
            continue
        found = addr_of.get(ref)
        if found is None:
            issues.append(DataIssue("error", "l2-ref-not-found",
                                    f"第二层条目 {ref} 在该盘体找不到对应按键"))
            continue
        addr, cell = found
        if cell.key_id in RESERVED_KEY_IDS:
            issues.append(DataIssue("error", "l2-reserved-key",
                                    f"第二层条目 {ref}（key_id=0x{cell.key_id:02X}）"
                                    f"是保留键，不允许定义第二层"))
            continue
        idx = gate_f_map.address_to_index(addr)
        if idx is None:
            issues.append(DataIssue("error", "l2-bad-address",
                                    f"第二层条目 {ref} 电气地址 0x{addr:02X} 不是合法 16×8 坐标"))
            continue
        tgt, k, label = _resolve_target(hk)
        if tgt is None:
            issues.append(DataIssue("error", "l2-bad-target",
                                    f"第二层条目 {ref}：{label}"))
            continue
        m = 0
        if k == 1:  # 热键才写 mods；媒体恒 0
            for name in hk.mods:
                m |= MOD_BITS.get(name, 0)
        mods[idx] = m
        target[idx] = tgt
        entries.append((idx, addr, m, tgt, k, label))

    if issues:
        return None, issues
    return Layer2Plan(bytes(mods), bytes(target),
                      tuple(entries), tuple(skipped)), []


def apply(orig: bytes, plan: Layer2Plan) -> bytes:
    """把四张子表写入固件副本；不修改入参。"""
    checks = [gate_f_storage.check_region(orig)]
    if any(i.level == "error" for i in checks[0]):
        raise GateFDataError("; ".join(i.message for i in checks[0] if i.level == "error"))
    out = bytearray(orig)
    for off, data, _label in plan.regions():
        out[off:off + len(data)] = data
    return bytes(out)


def verify(orig: bytes, patched: bytes, plan: Layer2Plan,
           *, extra_allowed: Tuple[Tuple[int, int], ...] = ()) -> List[DataIssue]:
    """逐字节校验：四表一致、白名单外零改动、保护区零触碰。"""
    issues: List[DataIssue] = []
    if len(patched) != len(orig):
        return [DataIssue("error", "size-changed", f"长度变化 {len(orig)}→{len(patched)}")]
    allowed = [(off, off + len(data)) for off, data, _ in plan.regions()]
    allowed.extend(extra_allowed)

    def is_allowed(pos: int) -> bool:
        return any(lo <= pos < hi for lo, hi in allowed)

    outside = [i for i, (a, b) in enumerate(zip(orig, patched)) if a != b and not is_allowed(i)]
    if outside:
        issues.append(DataIssue("error", "diff-outside-whitelist",
                                f"白名单外改动 {len(outside)} 处（如 "
                                f"{', '.join(f'0x{x:X}' for x in outside[:8])}）"))
    for off, data, label in plan.regions():
        if bytes(patched[off:off + len(data)]) != data:
            issues.append(DataIssue("error", "region-mismatch", f"{label} @0x{off:X} 不一致"))
    protected = gate_f_storage.PROTECTED_START
    if patched[protected:] != orig[protected:]:
        issues.append(DataIssue("error", "protected-touched", "保护区 0x78000..EOF 被改动"))
    return issues


def report_lines(plan: Layer2Plan) -> List[str]:
    lines = [
        f"BLE 第二层表 @0x{gate_f_storage.BLE_MODS_TABLE:X}/"
        f"0x{gate_f_storage.BLE_TARGET_TABLE:X}，"
        f"2.4G 第二层表 @0x{gate_f_storage.L2_BASE:X}/0x{gate_f_storage.L2_BASE+0x100:X}"
        f"（各 mods/target {gate_f_map.TABLE_SIZE} B，独立两份）",
        f"第二层定义 {len(plan.entries)} 条：",
    ]
    for idx, addr, m, tgt, k, label in plan.entries:
        r, c = divmod(idx, gate_f_map.STRIDE)
        lines.append(f"  · 电气 0x{addr:02X}(r{r}c{c}) idx={idx} "
                     f"类型={'媒体' if k == 2 else '热键'} target=0x{tgt:02X} "
                     f"mods=0x{m:02X} ← {label}")
    if not plan.entries:
        lines.append("  （无第二层定义，两表全 0，运行时整层关闭）")
    return lines
