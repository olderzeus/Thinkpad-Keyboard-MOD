"""固件 MOD 编排器 —— 阶段 1/2/3（合规检查 → 蓝牙名 → 全量表/掩码 → 位置 hook
→ Fn 层 256B 块 + 选择 hook → 后置校验）。

设计依据：`docs/FIRMWARE_MOD_FLOW.md` v2.2 §9（2026-11-14 用户拍板）。

本模块是**纯 Python**（无 Qt），只负责生成补丁字节，不负责刷写：

    ① 合规性检查   check_definition() / check_source() / classify_stage2()
    ② 蓝牙设备名称 fwmap.apply_ble_name()   @0x21228（24 B）
    ③ 全量生成     build_matrix()         两表 128 B + 两掩码 16 B，整块替换
    ④ 位置 hook    fwstage2.plan()        步骤 4/5，按 cfg row/col 生成机器码
    ⑤ 后置校验     verify_stage1() + fwstage2.verify() + fwstage3.verify()
                                       差异白名单 / 保护区零触碰 / 语义复核
    ⑥ Fn 层块      fwstage3.plan()        256B 块（四态语义）+ 9 站点 → 7 cave

`stage=1` 只跑 ①–③ + 校验；`stage=2` 追加 ④；`stage=3` 追加 ⑥。

⚠ **2026-11-24 起阶段 2/3 全部废弃，默认 `stage=1`。**
阶段 2 的 GPIO Fn/LCtrl 位置 hook 与阶段 3 的 Fn 层 / 媒体 / Consumer 链
经多轮真机验证均不成立，其推导前提（地址、状态字节、报告链）已整体作废。
`stage=2/3` 仅作为历史代码存档保留，显式传参仍可调用，但**不代表可用**，
不得据此生成用于实机的固件。重新分析时请从头采集证据，不要引用本模块
或 `docs/` 里的旧结论。

用户口径（勿回退）：
- 一律**拒绝对已打补丁固件二次 MOD**：不同设置的 MOD 可能带不同 HOOK/CAVE。
- `0x78000` 到文件末尾**严格保护、全程零触碰**（实测该段 10541 个非 0xFF 字节）。
- 键码表与掩码按 cfg 的生效定义**全量生成、整块替换**，不做差异覆盖。
- GPIO Fn 被重定义为 LCtrl 且无第二个 Fn ⇒ `confirm`，确认后不处理 Fn 第二层定义。
- 表/掩码区与参考机基线不同**默认放宽**（只提示不阻断）；
  `--strict-region-baseline` 才恢复严格阻断。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set, Tuple

from core import fn_media, fwmap, fwstage2, fwstage3
from core.board import FN_KEY_ID, GPIO_SENTINEL, BoardDef, KeyCell
from core.layout import key_ref, same_as_default, same_as_default_ref

STAGE = 1            # 2026-11-24：只做第一层矩阵键重定义（蓝牙名 + 两表两掩码 + 校验）
# 阶段 2（GPIO Fn/LCtrl 位置 hook）与阶段 3（Fn 层 / 媒体 / Consumer 链）
# 已实机证伪、结论整体作废，默认路径不再调用；代码仅作历史存档。
# UI / CLI / 刷写流程一律走 stage=1。显式 stage=2/3 仅供翻阅旧实现，
# 且 GPIO 键重定义会在 check_definition() 被直接阻断。

# ---------------------------------------------------------------------------
# 固件结构常量（实测自 KC1957_88.bin，512 KiB）
# ---------------------------------------------------------------------------
FW_SIZE = 0x80000
PROTECTED_START = 0x78000          # 0x78000..EOF 严格保护

NAME_GUARD_OFFSET = fwmap.BLE_NAME_OFFSET + fwmap.BLE_NAME_FIELD_SIZE  # 0x21240
NAME_GUARD_BYTES = fwmap.BLE_NAME_AREA_GUARD                            # 70 B5
ORIGINAL_NAME_FIELD = b"TrackPoint Keyboard II\x00\x00"

# 原厂字节锚点：站点被写过 = 已打补丁。
# 阶段 3（6 处：BLE 三站点 + 2.4G 取表一站点 + HOOK-3 @0x23AC6
# + HOOK-4 @0x41282）来自 fwstage3.original_site_bytes()；阶段 2（5 处位置 hook + 池槽）来自
# fwstage2.original_site_bytes()。跨设备实测（KC1957_88 / KC410K_88 / WK8855_88）
# 这些**代码区**字节完全一致，可作为「拒绝二次 MOD」的结构判据。
ORIGINAL_SITE_BYTES: Dict[int, bytes] = {
    **fwstage3.original_site_bytes(),
    **fwstage2.original_site_bytes(),
}

# 代码洞穴 / trampoline 空闲区：原厂全 0xFF，非全 FF 说明已被写过
IDLE_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x4AA00, 0x4B000),
    (0x50000, 0x50500),
)

# 四个数据区的**参考机区域基线摘要**（只作提示，默认不作为阻断判据）。
# 2026-11-14 用户口径：默认放宽「设备表/掩码区与参考机不同」的判定。
# 实测 KC410K_88.bin 的 BLE 键码表 / 2.4G 键码表 / BLE 掩码就与参考机不同，
# 但名称字段、5 个 hook 站点、cave 空闲区全部正常 ⇒ 属合法跨设备差异，
# 若拿它当二次 MOD 判据会把原厂固件误拒。需要严格复核时显式传
# strict_region_baseline=True（CLI --strict-region-baseline）。
ORIGINAL_REGION_SHA256: Dict[str, Tuple[int, int, str]] = {
    "BLE 键码表": (fwmap.BLE_TABLE, fwmap.TABLE_SIZE,
                "1f7f1611db4bbd8fa4ce8b40a0d651db5414061d800f9ee962098d96876cbb0e"),
    "2.4G 键码表": (fwmap.G24_TABLE, fwmap.TABLE_SIZE,
                  "70647e6ef85e7c3247546607a64f2ecd325dba9963c9b2e787581793c01c78ff"),
    "BLE 有效位掩码": (fwmap.BLE_MASK, fwmap.ROWS,
                   "d1c61671489753ab0b552ad8949652d9024e14f49454392c4a799d532fdc509c"),
    "2.4G 有效位掩码": (fwmap.G24_MASK, fwmap.ROWS,
                    "e15deb023b4b9931954e13960993c101989f77a8b5504fa4e5ef77734e5eef8d"),
}

# 允许出现差异的区间（阶段 1 + 阶段 2 + 阶段 3）
WRITABLE_REGIONS: Tuple[Tuple[int, int, str], ...] = (
    (fwmap.BLE_NAME_OFFSET, fwmap.BLE_NAME_FIELD_SIZE, "蓝牙设备名称"),
    (fwmap.BLE_TABLE, fwmap.TABLE_SIZE, "BLE 键码表"),
    (fwmap.G24_TABLE, fwmap.TABLE_SIZE, "2.4G 键码表"),
    (fwmap.BLE_MASK, fwmap.ROWS, "BLE 有效位掩码"),
    (fwmap.G24_MASK, fwmap.ROWS, "2.4G 有效位掩码"),
) + fwstage2.writable_regions() + fwstage3.writable_regions()

GPIO_ALLOWED_EFFECTIVE = frozenset({FN_KEY_ID, 0xE0})   # Fn / LCtrl


class ModError(ValueError):
    """MOD 流程错误（供 CLI 使用；库内一般用 Issue 表达）。"""


@dataclass(frozen=True)
class Issue:
    level: str      # "error" 阻断 / "confirm" 需用户确认 / "warning" 提示
    code: str
    message: str


@dataclass(frozen=True)
class MatrixPlan:
    """按 cfg 生效定义全量生成的矩阵数据。"""

    table: bytes                # 128 B，两表共用同一份内容
    ble_mask: bytes             # 16 B，1=有效
    g24_mask: bytes             # 16 B，0=有效（与 ble_mask 逐位互补）
    defined_slots: int          # 打开的矩阵槽数
    fn_slots: Tuple[int, ...]   # 生效语义为 Fn 的槽（键码写 0x00）
    gpio_cells: Tuple[str, ...]  # 不进矩阵的 GPIO 键说明


@dataclass
class ModResult:
    status: str                 # "ok" / "blocked" / "need_confirm"
    data: Optional[bytes] = None
    issues: List[Issue] = field(default_factory=list)
    report: List[str] = field(default_factory=list)
    diffs: List[int] = field(default_factory=list)
    plan: Optional[MatrixPlan] = None
    stage: int = STAGE
    stage2: Optional[fwstage2.Stage2Plan] = None
    stage3: Optional[fwstage3.Stage3Plan] = None
    decision: Optional[fwstage2.Decision] = None


# ---------------------------------------------------------------------------
# ① 合规性检查：定义侧
# ---------------------------------------------------------------------------
def _parse_layer0_value(raw) -> Optional[int]:
    """把 layer0 值解析成**真正写进 1 字节矩阵表的字节**；非法值返回 None。

    接受的写法：

    * 2 位 hex（``0x04``/``0xE0``）：键盘页 HID 码，原样写入；
    * 4 位槽码 ``0x00F0–0x00FB``（原厂 F1–F12）与 ``0x0100–0x0104``
      （播放控制 5 键），以及它们的 Consumer usage 别名：由
      ``core.fn_media.parse_media_target()`` 解析成**单字节私有标记**
      （原厂 ``0xF0–0xFB`` / 播放 ``0xE8–0xEC``）后写入。

    其它 4 位/16 位 Consumer 码（如 ``0x0221``）写不进 1 字节槽，
    一律返回 None 并列入生成报告的「未生效」条目。
    """
    if isinstance(raw, int):
        return raw if 0 <= raw <= 0xFF else None
    slot = fn_media.parse_media_target(raw)
    if slot is not None:
        return slot.marker
    s = str(raw).strip()
    body = s[2:] if s.lower().startswith("0x") else s
    if not body or len(body) > 2:
        return None
    try:
        value = int(body, 16)
    except ValueError:
        return None
    return value if 0 <= value <= 0xFF else None


def effective_code(cell: KeyCell, profile) -> Optional[int]:
    """该键**生效定义**的键码（cfg key_id 叠加 layer0）；非法定义返回 None。

    与 `core.layout.effective_layer0()` 口径一致：「设定 == 原定义」视为不变。
    """
    ref = key_ref(cell)
    raw = profile.remap.layer0.get(ref) if profile is not None else None
    if raw is None:
        return cell.key_id
    value = _parse_layer0_value(raw)
    if value is None:
        return None
    if same_as_default(cell, raw):
        return cell.key_id
    return value


def check_definition(board: BoardDef, profile, *, stage: int = STAGE
                     ) -> Tuple[List[Issue], dict]:
    """MOD 前最终检查：盘体 + 方案，按**生效定义**复核。

    返回 (issues, meta)。`confirm` 项必须由调用方弹窗取得确认后才能继续。
    """
    issues: List[Issue] = []
    for item in board.mod_errors():
        issues.append(Issue("error", "board-" + item.code, item.message))

    fn_cells: List[KeyCell] = []
    gpio_cells: List[KeyCell] = []
    invalid: List[str] = []
    for cell in board.present_keys():
        code = effective_code(cell, profile)
        if code is None:
            raw = profile.remap.layer0.get(key_ref(cell)) if profile else None
            invalid.append(f"{key_ref(cell)} → {raw!r}")
            continue
        if code == FN_KEY_ID:
            fn_cells.append(cell)
        if cell.is_gpio:
            gpio_cells.append(cell)
            if code not in GPIO_ALLOWED_EFFECTIVE:
                issues.append(Issue(
                    "error", "effective-gpio-not-allowed",
                    f"GPIO 键 {key_ref(cell)} 重定义后的生效语义 0x{code:02X} "
                    f"不是 Fn(0xFF) / LCtrl(0xE0)：GPIO 不经过矩阵键码表。"))

    for text in invalid:
        issues.append(Issue(
            "error", "layer0-not-a-byte",
            f"layer0 条目 {text} 不是可写入的单字节键码：支持 2 位 HID 码 "
            f"或 17 个媒体槽码（原厂 0x00F0–0x00FB + 播放控制 0x0100–0x0104）；"
            f"其它 16 位 Consumer 码写不进 1 字节矩阵表。"))

    # 2026-11-26 新需求：Fn 来源 = 集合 OR，不要求唯一。
    # GPIO + 任意矩阵键可同时为 Fn，只是提示，不再阻断生成。
    if len(fn_cells) > 1:
        where = "、".join(f"r{c.row}c{c.col}" for c in fn_cells)
        issues.append(Issue(
            "warning", "effective-fn-multi-source",
            f"按生效定义统计，Fn(0xFF) 有 {len(fn_cells)} 个（{where}）："
            f"新架构按 OR 并行有效；来源由 cfg 中 key_id=0xFF 自动识别，"
            f"无需单独标定。"))

    # 2026-11-24：阶段 2 的 GPIO 位置 hook 已实机证伪、整体作废。
    # GPIO 键不经过矩阵键码表，只改 layer0 会得到「看似生效、实则无效」的假补丁。
    if stage < 2:
        gpio_redefined = [
            c for c in gpio_cells
            if effective_code(c, profile) not in (None, FN_KEY_ID)]
        if gpio_redefined:
            issues.append(Issue(
                "error", "gpio-remap-deprecated",
                "GPIO 键（" + "、".join(key_ref(c) for c in gpio_redefined)
                + "）的重定义依赖已废弃的阶段 2 hook，该 hook 实机无效。"
                "当前工具只支持第一层矩阵键重定义；请移除 GPIO 键上的改动后再生成。"))

    # GPIO Fn → LCtrl 且没有任何 Fn 来源：新需求下合法，第二层数据照常生成，
    # 但运行时整层门控恒假（不生效）。只提示，不阻断。
    gpio_fn_to_lctrl = any(
        c.is_gpio and c.key_id == FN_KEY_ID
        and effective_code(c, profile) not in (None, FN_KEY_ID)
        for c in board.present_keys())
    if gpio_fn_to_lctrl and not fn_cells:
        issues.append(Issue(
            "warning", "no-fn-source",
            "GPIO Fn 已重定义为 LCtrl，且方案中没有任何矩阵 Fn 来源："
            "第二层数据仍会照常生成，但运行时整层门控恒假、不生效；"
            "第一层完全正常。这是合法配置。"))

    if profile is not None:
        # 2026-11-24 范围收敛：旧方案里 layer0 的媒体槽（>0xE7）已被移除，
        # fwmap 会跳过写入；这里给出明确提示，避免用户困惑「为什么没生效」。
        legacy_media = []
        for r, v in (profile.remap.layer0 or {}).items():
            try:
                if int(str(v), 16) > 0xE7:
                    legacy_media.append(r)
            except (TypeError, ValueError):
                pass
        if legacy_media:
            issues.append(Issue(
                "warning", "layer0-media-not-written",
                f"方案里有 {len(legacy_media)} 条第一层媒体设置"
                f"（{'、'.join(sorted(legacy_media))}）。UI 已按新需求恢复媒体候选，"
                f"但门 B 的数据层固件实现尚未落地，这些条目当前不会写入固件。"
                f"设计见 docs/GATE_B_DESIGN.md §3。"))

    if profile is not None and profile.remap.fn_hotkey:
        # 类型由目标派生：媒体槽码 → media，其余 → hotkey。
        kinds = [hk.kind for hk in profile.remap.fn_hotkey.values()]
        n_hotkey = kinds.count("hotkey")
        n_media = kinds.count("media")
        issues.append(Issue(
            "warning", "fn-layer-not-written",
            f"方案里有 {len(profile.remap.fn_hotkey)} 条 Fn 第二层定义"
            f"（热键 {n_hotkey} / 媒体 {n_media}）。"
            f"UI 已按新需求恢复编辑与保存，但门 B 的行为层固件实现尚未落地，"
            f"当前阶段 {stage} 不会把它们写入固件；请勿据此期待第二层生效。"
            f"设计见 docs/GATE_B_DESIGN.md。"))
    if any(c.is_matrix for c in fn_cells):
        if stage < 2:
            issues.append(Issue(
                "warning", "stage1-no-matrix-fn-hook",
                "本盘体的 Fn 位于矩阵：其扫描状态写回 hook 属于阶段 2，"
                "本次只打开该槽的掩码位并把键码写为 0x00。"))
        else:
            issues.append(Issue(
                "warning", "stage2-deprecated",
                "本盘体的 Fn 位于矩阵，但阶段 2 的扫描 hook 已实机证伪并整体废弃；"
                "本次调用仍会写出旧 hook，不保证任何按键行为，请勿用于实机。"))

    meta = {"fn_cells": fn_cells, "gpio_cells": gpio_cells,
            "invalid_layer0": invalid, "gpio_fn_to_lctrl": gpio_fn_to_lctrl}
    return issues, meta


# ---------------------------------------------------------------------------
# 阶段 2：按生效定义判定 Fn / LCtrl 的位置（步骤 4/5 的前置）
# ---------------------------------------------------------------------------
def classify_stage2(board: BoardDef, profile, meta: dict
                    ) -> Tuple[fwstage2.Decision, List[Issue]]:
    """把「Fn 在哪、GPIO 是什么」翻译成阶段 2 的 hook 决策。

    一律按**生效定义**（cfg `key_id` 叠加 layer0），不看 cfg 静态标签。
    GPIO 键至多 1 个（硬件只有 1 路 P0.6），故 Fn/LCtrl 不可能同在 GPIO。
    """
    issues: List[Issue] = []
    fn_cells = meta["fn_cells"]
    gpio_cells = meta["gpio_cells"]

    fn_in_gpio = any(c.is_gpio for c in fn_cells)
    matrix_fn = [c for c in fn_cells if c.is_matrix]
    fn_in_matrix = bool(matrix_fn)
    fn_row, fn_col = -1, -1
    if fn_in_matrix:
        cell = matrix_fn[0]
        rc = fwmap.matrix_of_address(cell.address)
        if rc is None:
            issues.append(Issue(
                "error", "fn-address-invalid",
                f"矩阵 Fn 键 {key_ref(cell)} 的 key_address={cell.address!r} "
                f"不是合法的 16×8 坐标，无法生成扫描 hook。"))
        else:
            fn_row, fn_col = rc
            if rc[0] >= fwmap.ROWS or rc[1] >= fwmap.COLS:
                issues.append(Issue(
                    "error", "fn-address-out-of-range",
                    f"矩阵 Fn 槽 r{rc[0]}c{rc[1]} 越界（16×8）。"))

    gpio_is_lctrl = any(
        effective_code(c, profile) == 0xE0 for c in gpio_cells)
    gpio_is_fn = any(
        effective_code(c, profile) == FN_KEY_ID for c in gpio_cells)

    # 2026-11-30：Fn 多源（GPIO + 任意多个矩阵键）按 OR 并行有效，
    # 不再要求唯一；来源由 cfg 的 key_id=0xFF 自动识别，无需 routing 配置。
    if len(gpio_cells) > 1:
        issues.append(Issue(
            "error", "gpio-too-many-effective",
            f"生效定义下有 {len(gpio_cells)} 个 GPIO 键，硬件只有 1 路 P0.6。"))

    if fn_in_gpio:
        fn_where = "GPIO(P0.6)"
    elif fn_in_matrix:
        fn_where = f"矩阵 r{fn_row}c{fn_col}"
    else:
        fn_where = "无 Fn 键（已确认跳过 Fn 第二层）"
    if not gpio_cells:
        gpio_where = "无 GPIO 键"
    elif gpio_is_fn:
        gpio_where = "GPIO 生效为 Fn(0xFF)"
    elif gpio_is_lctrl:
        gpio_where = "GPIO 生效为 LCtrl(0xE0)"
    else:
        gpio_where = f"GPIO 生效为其它码（{len(gpio_cells)} 个）"

    summary = (f"Fn={fn_where}", f"LCtrl/GPIO：{gpio_where}",
               f"GPIO 键数={len(gpio_cells)}")
    decision = fwstage2.Decision(
        fn_in_gpio=fn_in_gpio, fn_in_matrix=fn_in_matrix,
        fn_row=fn_row, fn_col=fn_col,
        gpio_is_lctrl=gpio_is_lctrl, gpio_count=len(gpio_cells),
        summary=summary)
    return decision, issues


# ---------------------------------------------------------------------------
# ① 合规性检查：源固件侧（干跑）
# ---------------------------------------------------------------------------
def check_source(fw: bytes, *, allow_nondefault_name: bool = False,
                 strict_region_baseline: bool = False) -> List[Issue]:
    """结构性前置检查 + **一律拒绝二次 MOD**。

    阻断判据（默认）：固件大小、hook 站点原厂字节、cave/trampoline 空闲区、
    蓝牙名称字段、名称区后的代码序言。这些都与设备独有数据无关。

    四段「参考机区域基线摘要」**默认只给 warning，不阻断**（用户口径：
    默认放宽设备表/掩码区不同判定）。理由：这些区本身就是要被阶段 1
    全量重写的目标，不同设备/变体固件的原值本就可能不同，不能用参考机
    指纹拒绝它们。若确需严格复核，传 strict_region_baseline=True。

    注意：放宽后二次 MOD 仍由「站点字节 + cave 空闲区 + 名称字段」拦住；
    阶段 1 是全量替换、幂等，纯数据重跑不会累积意外；真正危险的
    HOOK/CAVE 覆盖由站点与空闲区判据负责。
    """
    issues: List[Issue] = []
    if len(fw) != FW_SIZE:
        issues.append(Issue(
            "error", "size",
            f"固件大小 {len(fw)} 字节（0x{len(fw):X}），期望 0x{FW_SIZE:X}（512 KiB）。"))
        return issues

    for off, expected in ORIGINAL_SITE_BYTES.items():
        got = bytes(fw[off:off + len(expected)])
        if got != expected:
            issues.append(Issue(
                "error", "already-patched-site",
                f"原厂字节锚点 0x{off:X} 已被改写 "
                f"（{got.hex(' ')} ≠ {expected.hex(' ')}）：该固件已打过补丁，拒绝二次 MOD。"))

    for start, end in IDLE_RANGES:
        chunk = fw[start:end]
        if any(b != 0xFF for b in chunk):
            issues.append(Issue(
                "error", "already-patched-cave",
                f"代码洞穴区 0x{start:X}..0x{end - 1:X} 已被写入"
                f"（{sum(b != 0xFF for b in chunk)} 个非 0xFF 字节）："
                f"已有 HOOK/CAVE，拒绝二次 MOD。"))

    name_field = bytes(fw[fwmap.BLE_NAME_OFFSET:
                          fwmap.BLE_NAME_OFFSET + fwmap.BLE_NAME_FIELD_SIZE])
    if not allow_nondefault_name and name_field != ORIGINAL_NAME_FIELD:
        shown = name_field.split(b"\x00", 1)[0].decode(
            fwmap.BLE_NAME_ENCODING, errors="replace")
        issues.append(Issue(
            "error", "already-patched-name",
            f"蓝牙名称字段已是 {shown!r}，不是原厂默认值："
            f"可能已被改过名，按『一律拒绝二次 MOD』阻断。"))
    if bytes(fw[NAME_GUARD_OFFSET:NAME_GUARD_OFFSET + 2]) != NAME_GUARD_BYTES:
        issues.append(Issue(
            "error", "name-guard",
            f"0x{NAME_GUARD_OFFSET:X} 不是预期的代码序言 "
            f"{NAME_GUARD_BYTES.hex(' ')}，固件布局不符，拒绝改写。"))

    for label, (off, size, digest) in ORIGINAL_REGION_SHA256.items():
        got = hashlib.sha256(bytes(fw[off:off + size])).hexdigest()
        if got != digest:
            if strict_region_baseline:
                issues.append(Issue(
                    "error", "already-patched-region",
                    f"{label} @0x{off:X} 与参考机区域基线不一致："
                    f"严格模式（--strict-region-baseline）下拒绝二次 MOD。"))
            else:
                issues.append(Issue(
                    "warning", "region-baseline-diff",
                    f"{label} @0x{off:X} 与参考机区域基线不同"
                    f"（跨设备/变体固件的表或掩码原值可能本就不同）。"
                    f"默认放宽，不阻断；本次将按 cfg 全量重写该区。"))
    return issues


# ---------------------------------------------------------------------------
# ③ 全量生成键码表与掩码
# ---------------------------------------------------------------------------
def build_matrix(board: BoardDef, profile) -> Tuple[Optional[MatrixPlan], List[Issue]]:
    """按 cfg 的 `key_address` 与生效定义，生成 128 B 表 + 两张 16 B 掩码。

    - GPIO(0xFF) 键不进矩阵；
    - 未定义槽：表 `0x00`、掩码**关闭**（BLE 清 0 / 2.4G 置 1）；
    - 生效语义为 Fn 的槽：表写 `0x00`（`0xFF` 是层键，不是可上报 HID 码）、掩码**打开**；
    - 两掩码逐位互补（BLE 1=有效、2.4G 0=有效）。
    """
    issues: List[Issue] = []
    table = bytearray(fwmap.TABLE_SIZE)
    bits = bytearray(fwmap.ROWS)
    seen: Dict[Tuple[int, int], KeyCell] = {}
    fn_slots: List[int] = []
    gpio_notes: List[str] = []
    defined = 0

    for cell in board.present_keys():
        ref = key_ref(cell)
        if cell.is_gpio:
            code = effective_code(cell, profile)
            gpio_notes.append(
                f"{ref}（GPIO，生效语义 "
                f"{('非法' if code is None else f'0x{code:02X}')}）")
            continue
        rc = fwmap.matrix_of_address(cell.address)
        if rc is None:
            issues.append(Issue(
                "error", "bad-address",
                f"键 {ref} 的 key_address={cell.address!r} 不是合法的矩阵坐标。"))
            continue
        r, c = rc
        if (r, c) in seen:
            issues.append(Issue(
                "error", "duplicate-address",
                f"键 {ref} 与 {key_ref(seen[(r, c)])} 使用同一矩阵槽 r{r}c{c}。"))
            continue
        seen[(r, c)] = cell

        code = effective_code(cell, profile)
        if code is None:
            issues.append(Issue(
                "error", "layer0-not-a-byte",
                f"layer0 条目 {ref} → "
                f"{(profile.remap.layer0.get(ref) if profile else None)!r} "
                f"不是可写入的单字节键码（2 位 HID 码 / 原厂多媒体槽码）。"))
            continue
        idx = r * fwmap.COLS + c
        if code == FN_KEY_ID:
            table[idx] = 0x00
            fn_slots.append(idx)
        else:
            table[idx] = code
        bits[r] |= 1 << c
        defined += 1

    if issues:
        return None, issues

    ble_mask = bytes(bits)
    g24_mask = bytes((~b) & 0xFF for b in bits)
    plan = MatrixPlan(
        table=bytes(table), ble_mask=ble_mask, g24_mask=g24_mask,
        defined_slots=defined, fn_slots=tuple(fn_slots),
        gpio_cells=tuple(gpio_notes))
    return plan, []


# ---------------------------------------------------------------------------
# ④ 后置校验
# ---------------------------------------------------------------------------
def _region_of(offset: int) -> Optional[str]:
    for start, size, name in WRITABLE_REGIONS:
        if start <= offset < start + size:
            return name
    return None


def verify_stage1(orig: bytes, patched: bytes, plan: MatrixPlan,
                  profile) -> Tuple[List[Issue], List[str], List[int]]:
    """差异白名单 + 保护区零触碰 + 表/掩码语义复核。"""
    issues: List[Issue] = []
    report: List[str] = []
    if len(patched) != len(orig):
        issues.append(Issue("error", "size-changed",
                            f"输出大小 {len(patched)} ≠ 输入 {len(orig)}。"))
        return issues, report, []

    diffs = fwmap.diff_offsets(orig, patched)

    outside = [i for i in diffs if _region_of(i) is None]
    if outside:
        sample = ", ".join(f"0x{i:X}" for i in outside[:8])
        issues.append(Issue(
            "error", "diff-outside-whitelist",
            f"有 {len(outside)} 处改动落在允许区间之外（如 {sample}）。"))

    if patched[PROTECTED_START:] != orig[PROTECTED_START:]:
        issues.append(Issue(
            "error", "protected-touched",
            f"保护区 0x{PROTECTED_START:X}..EOF 被改动，严格禁止。"))
    else:
        report.append(f"保护区 0x{PROTECTED_START:X}..EOF：零触碰"
                      f"（{len(orig) - PROTECTED_START} 字节逐字节一致）")

    if bytes(patched[NAME_GUARD_OFFSET:NAME_GUARD_OFFSET + 2]) != NAME_GUARD_BYTES:
        issues.append(Issue("error", "name-guard-broken",
                            "名称区后的代码序言 70 B5 被破坏。"))

    for off, size, label in ((fwmap.BLE_TABLE, fwmap.TABLE_SIZE, "BLE 键码表"),
                             (fwmap.G24_TABLE, fwmap.TABLE_SIZE, "2.4G 键码表")):
        if bytes(patched[off:off + size]) != plan.table:
            issues.append(Issue("error", "table-mismatch",
                                f"{label} 与按 cfg 全量生成的内容不一致。"))
    if bytes(patched[fwmap.BLE_MASK:fwmap.BLE_MASK + fwmap.ROWS]) != plan.ble_mask:
        issues.append(Issue("error", "mask-mismatch", "BLE 掩码与生成值不一致。"))
    if bytes(patched[fwmap.G24_MASK:fwmap.G24_MASK + fwmap.ROWS]) != plan.g24_mask:
        issues.append(Issue("error", "mask-mismatch", "2.4G 掩码与生成值不一致。"))
    if any((a ^ b) != 0xFF for a, b in zip(plan.ble_mask, plan.g24_mask)):
        issues.append(Issue("error", "mask-not-complementary",
                            "两张掩码没有逐位互补。"))

    if profile is not None and profile.ble_name:
        if fwmap.read_ble_name(patched) != profile.ble_name:
            issues.append(Issue("error", "name-mismatch",
                                "读回的蓝牙名称与方案不一致。"))

    counts: Dict[str, int] = {}
    for i in diffs:
        name = _region_of(i) or "区间外"
        counts[name] = counts.get(name, 0) + 1
    report.append(f"总改动：{len(diffs)} 字节；按区统计：" +
                  ("、".join(f"{k} {v} B" for k, v in sorted(counts.items()))
                   if counts else "无"))
    report.append(f"文件大小：{len(patched)} 字节（未变化）")
    return issues, report, diffs


# ---------------------------------------------------------------------------
# 编排入口
# ---------------------------------------------------------------------------
def generate(src: str, board: BoardDef, profile, *,
             confirmations: Optional[Set[str]] = None,
             allow_nondefault_name: bool = False,
             strict_region_baseline: bool = False,
             stage: int = STAGE) -> ModResult:
    """固件 MOD 全流程。不写文件：成功时返回 `data`，由调用方原子落盘。

    `stage=1`（默认）只做步骤 1–3 + 后置校验，即纯第一层矩阵键重定义。
    `stage=2` / `stage=3` 为已废弃的历史路径，仅存档，请勿用于实机。

    `confirmations` 是已被用户确认的 `Issue.code` 集合；存在未确认的
    `confirm` 项时返回 `status="need_confirm"`，**不产生任何字节**。
    """
    if stage not in (1, 2, 3):
        return ModResult("blocked", issues=[Issue(
            "error", "stage", f"不支持的生成阶段 {stage}（只能是 1、2 或 3）。")])
    confirmations = set(confirmations or ())
    try:
        with open(src, "rb") as fh:
            orig = fh.read()
    except OSError as exc:
        return ModResult("blocked", issues=[Issue("error", "read", str(exc))])

    def_issues, meta = check_definition(board, profile, stage=stage)
    src_issues = check_source(
        orig, allow_nondefault_name=allow_nondefault_name,
        strict_region_baseline=strict_region_baseline)
    issues = def_issues + src_issues
    errors = [i for i in issues if i.level == "error"]
    if errors:
        return ModResult("blocked", issues=issues, stage=stage)

    decision, class_issues = classify_stage2(board, profile, meta)
    class_errors = [i for i in class_issues if i.level == "error"]
    if class_errors:
        return ModResult("blocked", issues=issues + class_errors,
                         stage=stage, decision=decision)
    issues += [i for i in class_issues if i.level != "error"]

    pending = [i for i in issues if i.level == "confirm"
               and i.code not in confirmations]
    if pending:
        return ModResult("need_confirm", issues=issues, stage=stage,
                         decision=decision)

    plan, build_issues = build_matrix(board, profile)
    if build_issues:
        return ModResult("blocked", issues=issues + build_issues,
                         stage=stage, decision=decision)
    assert plan is not None

    patched = bytearray(orig)
    try:
        name_changes = fwmap.apply_ble_name(patched, profile.ble_name)
    except (fwmap.BleNameError, fwmap.FwError) as exc:
        return ModResult("blocked", issues=issues + [
            Issue("error", "ble-name", str(exc))], stage=stage,
            decision=decision)

    # 整块替换（不做 old 值逐槽差异覆盖）
    patched[fwmap.BLE_TABLE:fwmap.BLE_TABLE + fwmap.TABLE_SIZE] = plan.table
    patched[fwmap.G24_TABLE:fwmap.G24_TABLE + fwmap.TABLE_SIZE] = plan.table
    patched[fwmap.BLE_MASK:fwmap.BLE_MASK + fwmap.ROWS] = plan.ble_mask
    patched[fwmap.G24_MASK:fwmap.G24_MASK + fwmap.ROWS] = plan.g24_mask

    # 步骤 4/5：位置判定 hook（row/col 生成期编进机器码；状态统一写回
    # 0x20001E0F（Fn 状态字节，1=按下））。前置检查用 orig，因为阶段 1
    # 完全不触碰 hook 站点 / 池槽 / 洞穴区。
    stage2_plan = None
    if stage >= 2:
        stage2_plan, s2errs = fwstage2.plan(orig, decision, plan)
        if s2errs:
            return ModResult("blocked", issues=issues + [
                Issue("error", "stage2-precheck", m) for m in s2errs],
                plan=plan, stage=stage, decision=decision)
        fwstage2.apply(patched, stage2_plan)

    # 步骤 6：Fn 层 256 B 块（四态语义）+ Fn 层选择 hook（9 站点 → 7 cave）。
    # 前置检查用 orig（阶段 1/2 不触碰这些站点 / cave / 256B 块）。
    stage3_plan = None
    if stage >= 3:
        stage3_plan, s3errs = fwstage3.plan(orig, board, profile, plan)
        if s3errs:
            return ModResult("blocked", issues=issues + [
                Issue("error", "stage3-precheck", m) for m in s3errs],
                plan=plan, stage=stage, stage2=stage2_plan, decision=decision)
        fwstage3.apply(patched, stage3_plan)

    verify_issues, verify_report, diffs = verify_stage1(
        orig, bytes(patched), plan, profile)
    if stage2_plan is not None:
        for msg in fwstage2.verify(bytes(patched), stage2_plan):
            verify_issues.append(Issue("error", "stage2-verify", msg))
    if stage3_plan is not None:
        for msg in fwstage3.verify(bytes(patched), stage3_plan):
            verify_issues.append(Issue("error", "stage3-verify", msg))
    if verify_issues:
        return ModResult("blocked", issues=issues + verify_issues,
                         report=verify_report, diffs=diffs, plan=plan,
                         stage=stage, stage2=stage2_plan, stage3=stage3_plan,
                         decision=decision)
    if not diffs:
        return ModResult("blocked", issues=issues + [Issue(
            "error", "no-op",
            "按当前方案生成的固件与原厂固件逐字节相同，不写出『假补丁』。")],
            report=verify_report, plan=plan, stage=stage,
            stage2=stage2_plan, stage3=stage3_plan, decision=decision)

    warnings = [i for i in issues if i.level == "warning"]
    confirmed = [i for i in issues if i.level == "confirm"]
    report = [f"阶段 {stage}：合规检查 → 蓝牙名 → 全量表/掩码"
              + (" → 位置判定 hook" if stage >= 2 else "")
              + (" → Fn 层 256B 块 + 选择 hook" if stage >= 3 else "")
              + " → 后置校验，全部通过。"]
    report += verify_report
    report.append(
        f"矩阵全量生成：打开 {plan.defined_slots}/128 槽，"
        f"关闭 {128 - plan.defined_slots} 槽；两掩码逐位互补")
    l0_media = [(ref, fn_media.parse_media_target(v))
                for ref, v in profile.remap.layer0.items()
                if fn_media.parse_media_target(v) is not None]
    if l0_media:
        report.append(f"第一层媒体键 {len(l0_media)} 条（写单字节标记，运行时解码）：")
        for ref, slot in l0_media:
            if slot.kind == "fkey":
                tail = f"→ F{slot.n + 1} 键码 0x{slot.fkey:02X}"
            else:
                tail = (f"→ 2.4G 0x{slot.g24_code:02X} / "
                        f"BLE 0x{slot.ble_code:02X}")
            report.append(f"  · {ref} → 0x{slot.code:04X} "
                          f"= {fn_media.short_label(slot.n)}，"
                          f"固件字节 0x{slot.marker:02X} {tail}")
    if plan.fn_slots:
        report.append("Fn 槽（键码写 0x00、掩码打开）：" +
                      "、".join(f"r{i // 8}c{i % 8}" for i in plan.fn_slots))
    if plan.gpio_cells:
        report.append("GPIO 键（不进矩阵）：" + "、".join(plan.gpio_cells))
    report.append(f"蓝牙设备名称：{profile.ble_name}"
                  f"（{'写入 ' + str(len(name_changes)) + ' 字节' if name_changes else '原厂名，未改动'}）")
    if stage >= 2 and stage2_plan is not None:
        report.append("步骤 4/5 位置判定 hook：")
        report.extend("  · " + n for n in stage2_plan.notes)
        report.append(
            f"  · hook 集合：{'、'.join(decision.hooks) or '无（情形 A，零 hook）'}；"
            f"写入 {len(stage2_plan.changes)} 段 / "
            f"{sum(len(c.data) for c in stage2_plan.changes)} 字节")
    if stage >= 3 and stage3_plan is not None:
        report.append("步骤 6 Fn 层 256B 块 + 选择 hook：")
        report.extend("  · " + n for n in stage3_plan.notes)
        report.append(
            f"  · 写入 {len(stage3_plan.changes)} 段 / "
            f"{sum(len(c.data) for c in stage3_plan.changes)} 字节"
            f"（键码表 128B + mods 位图 128B + 7 个 cave + 9 站点 bl）")
        if stage3_plan.skipped:
            report.append(f"  · 未生效条目 {len(stage3_plan.skipped)} 条（逐条说明）：")
            report.extend("      - " + s for s in stage3_plan.skipped)
    for item in confirmed:
        report.append("已确认：" + item.code +
                      " ⇒ 本次不处理任何 Fn 附加的第二层定义")
    for item in warnings:
        report.append("提示：" + item.message)
    if profile.remap.fn_hotkey:
        if stage >= 3:
            report.append(f"Fn 第二层定义 {len(profile.remap.fn_hotkey)} 条："
                          f"已写入 Fn 层 256B 块（四态语义，见上）")
        else:
            report.append(f"Fn 第二层定义 {len(profile.remap.fn_hotkey)} 条："
                          f"本次（阶段 {stage}）不写入，阶段 3 才实施")
    if stage >= 3 and stage3_plan is not None:
        report.append(
            "阶段边界：本次已写入 Fn 层 256B 块（键码表 + mods 位图）+ "
            "Fn 层选择 hook（BLE 三站点 + 2.4G 取表一站点 + HOOK-3 @0x23AC6 "
            "+ HOOK-4 @0x41282 + BLEMED @0x1EADC + WRITER @0x2A440 "
            "+ G24KEEP @0x41520，共 9 站点 bl → 7 个 cave）；"
            "该路径沿用历史 v6/v8 静态验证结论，**尚未实机验证**。"
            "BT mods 已由 HOOK-3 实现，与 2.4G mods 共同构成 mods 双模式生效；"
            "原厂 Fn+F1..F12 走私有标记 0xF0–0xFB 解码成 0x3A–0x45；"
            "播放控制 5 键方案码 0x0100–0x0104 / 固件标记 0xE8–0xEC，"
            "2.4G 解成 A2–A6、BLE 解成 D 码"
            "（静态复核，实机未验证）。")
    elif stage >= 2:
        if stage2_plan is not None and stage2_plan.active:
            report.append("阶段边界：本次已写入步骤 4/5 的位置 hook（未实机验证）；"
                          "Fn 层 256 B 数据区、第二层热键 hook 与 mods 双模式注入"
                          "属阶段 3，本次不写入。")
        else:
            report.append("阶段边界：本盘体属情形 A（Fn 在 GPIO），步骤 4/5 "
                          "无需任何 hook；Fn 层 256 B 数据区、第二层热键 hook 与 "
                          "mods 双模式注入属阶段 3，本次不写入。")
    else:
        report.append("阶段边界：本固件不含任何 HOOK / CAVE / Fn 层 256 B 数据；"
                      "GPIO 判定与矩阵 Fn 扫描 hook（步骤 4/5）、Fn 层块与"
                      "mods 双模式注入留待阶段 2/3。")
    return ModResult("ok", data=bytes(patched), issues=issues,
                     report=report, diffs=diffs, plan=plan,
                     stage=stage, stage2=stage2_plan, stage3=stage3_plan,
                     decision=decision)


def format_issues(issues: Sequence[Issue]) -> str:
    """把 issue 列表格式化成可读文本（CLI / 对话框共用）。"""
    icon = {"error": "✗", "confirm": "?", "warning": "!"}
    return "\n".join(f"{icon.get(i.level, '·')} [{i.code}] {i.message}"
                     for i in issues)
