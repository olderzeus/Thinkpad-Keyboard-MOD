"""测试固件生成 —— 按方案走门 D/E/F 全链路，产出可刷镜像。

**唯一真值入口**：主界面「另存补丁」「刷写」（:meth:`app.main_window.MainWindow._make_patch`）
与命令行 ``tools/e2e_gate_f.py`` 共用本模块的 :func:`build_from` / :func:`build`，
保证 GUI 生成与命令行生成逐字节一致。GUI 传当前打开的方案对象（含未保存修改），
CLI 传方案 JSON 路径；二者最终都落到同一个 :func:`build_from`。

口径（2026-12-01 用户明确）：
* 后续所有步骤都按**指定的配置文件**进行（默认
  ``logs/gateF/FLASH_PROFILE_ACTUAL.json``，用户改好的那份）。
* **配置先行**：方案 JSON 原样参与生成，不精简、不裁剪；当前 HOOK 未兑现
  的槽仍按最终标准写入，覆盖情况只在报告标注，后续逐步补 HOOK。
* Fn 真值 = 方案各 key_address 的 layer0 生效 key_id（0xFF=Fn，GPIO 0xE0=LCtrl），
  由 core.fn_config 统一解析；cfg 只读，仅提供默认布局与 GPIO 存在性。
* 只生成静态产物，**不连接 J-Link、不刷机**；刷机由调用方走 flash_ops。

链路：Profile → 门 D 数据层 → 门 E V7 → 门 F 数据层(0x4B000) → 门 F BLE hook
(0x1ECC8) / 2.4G hook(0x413C4) → 静态校验 → 镜像 + 报告。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from core import (fn_config, fwmap, gate_ble_early_map,
                  gate_ble_media_usage, gate_d_data, gate_e_ble, gate_f_ble,
                  gate_f_data, gate_f_g24, gate_f_map, gate_f_report, gate_f_storage,
                  gate_g24_firstlayer)
from core.board import BoardDef
from core.board_registry import resolve_cfg
from core.profile import Profile

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PROFILE = ROOT / "logs" / "gateF" / "FLASH_PROFILE_ACTUAL.json"
DEFAULT_FW = ROOT.parent / "WK8855_88.bin"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().upper()


def _regions(plan) -> list:
    return [(off, off + len(data)) for off, data, _label in plan.regions()]


@dataclass
class TestFirmware:
    """一次测试固件生成的结果（纯数据，不碰硬件、不写盘）。"""

    image: bytes                # 完整 512 KiB 镜像（ok 时才有意义）
    ok: bool
    profile_path: Path
    fw_path: Path
    profile_name: str
    board_ref: str
    g24: bool
    image_name: str             # 建议文件名（GATE_F_Q_DUAL.bin / ..._BLE.bin）
    diff_count: int
    d_issues: list = field(default_factory=list)
    e_issues: list = field(default_factory=list)
    f_issues: list = field(default_factory=list)
    h_issues: list = field(default_factory=list)
    g_issues: list = field(default_factory=list)
    r_issues: list = field(default_factory=list)
    fl_issues: list = field(default_factory=list)
    bl_issues: list = field(default_factory=list)
    mu_issues: list = field(default_factory=list)
    es_issues: list = field(default_factory=list)
    map_err: list = field(default_factory=list)
    map_known: list = field(default_factory=list)
    map_issues: list = field(default_factory=list)
    map_hits: list = field(default_factory=list)
    cave_issues: list = field(default_factory=list)
    report: List[str] = field(default_factory=list)
    error: str = ""             # 构建失败原因（ok=False 时）
    profile_label: str = ""     # 界面显示用的方案来源（如「当前方案」/ 文件名）
    fw_label: str = ""          # 界面显示用的基线固件文件名
    fw_size: int = 0            # 基线固件大小（不依赖路径是否存在）
    fw_sha: str = ""            # 基线固件 SHA256（不依赖路径是否存在）
    ble_name: str = ""          # 本次写入方案的蓝牙名称（空=保持基线原值）
    ble_name_changes: int = 0   # 名称区实际变化的字节数
    ble_issues: list = field(default_factory=list)

    @property
    def sha256(self) -> str:
        return _sha(self.image) if self.ok else ""


class TestFirmwareError(Exception):
    """方案/盘体/固件加载失败，或某层构建失败。"""


def build(profile_path=None, fw_path=None, *, g24: bool = True) -> TestFirmware:
    """CLI 入口：按**指定方案 JSON 路径**与基线固件生成测试固件。

    ``profile_path`` 缺省取 :data:`DEFAULT_PROFILE`；``fw_path`` 缺省取
    :data:`DEFAULT_FW`。内部读完文件后统一走 :func:`build_from`，
    保证与主界面「另存补丁 / 刷写」逐字节一致。
    """
    pp = Path(profile_path).resolve() if profile_path else DEFAULT_PROFILE.resolve()
    fp = Path(fw_path).resolve() if fw_path else DEFAULT_FW.resolve()

    try:
        profile = Profile.load(str(pp))
        board = BoardDef.load(str(resolve_cfg(profile.board_ref)))
    except Exception as exc:  # noqa: BLE001 - 加载异常统一转成领域错误
        raise TestFirmwareError(f"加载方案/盘体：{exc}") from exc
    if not fp.is_file():
        raise TestFirmwareError(f"缺少固件：{fp}")
    fw = fp.read_bytes()
    return build_from(
        profile, board, fw, pp, fp, g24=g24,
        profile_label=pp.name, fw_label=fp.name,
    )


def build_from(
    profile: Profile,
    board: BoardDef,
    fw: bytes,
    profile_path,
    fw_path,
    *,
    g24: bool = True,
    profile_label: str = "",
    fw_label: str = "",
) -> TestFirmware:
    """**唯一生成实现**：给定方案对象 / 盘体 / 基线字节，产出镜像 + 报告。

    主界面把「当前打开的方案」（含未保存修改）和工具栏选中的基线直接传进来；
    CLI :func:`build` 读完 JSON 后也调用这里。任一层构建失败抛
    :class:`TestFirmwareError`。**不写任何文件、不碰硬件**。
    """
    pp = Path(profile_path)
    fp = Path(fw_path)
    profile_label = profile_label or pp.name
    fw_label = fw_label or fp.name

    # 2026-12-05: GPIO 键固定为 Fn（固件 GPIO→LCtrl 注入路径未实现）。
    # 方案里若把 GPIO 改成其它键码，直接拒绝，避免生成不生效的镜像。
    from core import fn_config as _fn_config
    _role = _fn_config.gpio_role(profile, board)
    if _role == "invalid":
        raise TestFirmwareError(
            "GPIO 键只允许 Fn：方案里把 GPIO 改成了其它键码，请先改回 Fn。")
    dplan, d_build = gate_d_data.build(board, profile)
    if dplan is None:
        raise TestFirmwareError(f"门 D 构建：{[i.message for i in d_build]}")
    eplan, e_build = gate_e_ble.build(board, profile)
    if eplan is None:
        raise TestFirmwareError(f"门 E 构建：{e_build}")
    fplan, f_build = gate_f_data.build(board, profile)
    if fplan is None:
        raise TestFirmwareError(f"门 F 数据层构建：{[i.message for i in f_build]}")
    hplan, h_build = gate_f_ble.build()
    if hplan is None:
        raise TestFirmwareError(f"门 F BLE hook 构建：{h_build}")
    rplan, r_build = gate_f_report.build()
    if rplan is None:
        raise TestFirmwareError(f"媒体报告入口修复层构建：{r_build}")
    # BLE 专用 ID 早期翻译洞（0x1E700：0xB0+n → dst；取代旧 0x1EB28 出口洞）
    # 2026-12-05: Fn + 未定义第二层的键必须无输出（原厂 Fn+S/B/P/K/\\ 组合要压掉）。
    # 抑制集合：这 5 个键码，但若任一位置的 layer0 与该码相同且已定义第二层，则不抑制
    # （用户规则：有定义优先）。
    _special = (0x05, 0x0E, 0x13, 0x16, 0x21)
    _suppress = bytearray(256)
    _defined = set()
    for _ref in (profile.remap.fn_hotkey or {}):
        try:
            _addr = int(_ref, 16)
        except (TypeError, ValueError):
            continue
        _idx = ((_addr >> 4) << 3) | (_addr & 0xF)
        if 0 <= _idx < 128:
            _defined.add(dplan.ble_table[_idx])
    for _c in _special:
        if _c not in _defined:
            _suppress[_c] = 1
    # A key that HAS a layer-2 definition must not also send its layer-1 key
    # under Fn (PrtScr leaked the system key -> screenshot app on top of media).
    _exempt = set(range(0x3A, 0x46)) | {0x29, 0x4C} | set(range(0xE0, 0xE8))
    for _c in _defined:
        if _c not in _exempt:
            _suppress[_c & 0xFF] = 1
    blplan, bl_build = gate_ble_early_map.build(bytes(_suppress))
    if blplan is None:
        raise TestFirmwareError(f"BLE 专用 ID 早期翻译洞构建：{bl_build}")
    # BLE 播放控制 usage 覆写洞（播放器/上一轨/下一轨：运行时表无标准 usage）
    mplan, m_build = gate_ble_media_usage.build()
    if mplan is None:
        raise TestFirmwareError(f"BLE 播放控制 usage 洞构建：{m_build}")
    gplan = None
    flplan = None
    if g24:
        gplan, g_build = gate_f_g24.build(board, profile)
        if gplan is None:
            raise TestFirmwareError(f"门 F 2.4G 帧末洞构建：{g_build}")
        # 2.4G 第一层媒体翻译洞（layer0 数字键重定义的媒体槽），仅 2.4G 侧需要
        flplan, fl_build = gate_g24_firstlayer.build()
        if flplan is None:
            raise TestFirmwareError(f"2.4G 第一层媒体洞构建：{fl_build}")

    # 逐层叠加
    p1 = gate_d_data.apply(fw, dplan)
    p2 = gate_e_ble.apply(p1, eplan)
    p3 = gate_f_data.apply(p2, fplan)
    p4 = gate_f_ble.apply(p3, hplan)
    p5 = gate_f_g24.apply(p4, gplan) if gplan else p4
    p6 = gate_f_report.apply(p5, rplan)
    p7 = gate_ble_early_map.apply(p6, blplan)
    p8 = gate_ble_media_usage.apply(p7, mplan)
    final = gate_g24_firstlayer.apply(p8, flplan) if flplan else p8

    # 蓝牙名称：与旧 fwmod 同口径写入 0x21228（ANSI+0x00，含 guard 前置检查）。
    # 门 D/E/F 各层都不覆盖该区，这里显式写入并把它加入每层的允许区。
    # 方案里名称为空时保持基线原值（与 fwmod.generate 口径一致）。
    if profile.ble_name:
        buf = bytearray(final)
        try:
            name_changes = fwmap.apply_ble_name(buf, profile.ble_name)
        except fwmap.BleNameError as exc:
            raise TestFirmwareError(f"蓝牙名称写入失败：{exc}") from exc
        final = bytes(buf)
    else:
        name_changes = []
    # 读回校验：镜像里的名称必须与方案一致，避免"编辑了但没生效"。
    ble_issues: list[str] = []
    if profile.ble_name:
        actual_name = fwmap.read_ble_name(final)
        if actual_name != profile.ble_name:
            ble_issues.append(
                f"蓝牙名称读回不一致：期望 {profile.ble_name!r}，实际 {actual_name!r}")
    name_allowed = ([(fwmap.BLE_NAME_OFFSET,
                      fwmap.BLE_NAME_OFFSET + fwmap.BLE_NAME_FIELD_SIZE)]
                    if name_changes else [])

    # 校验：每层允许区 = 自身 + 其它所有层 + 蓝牙名称区
    d_allowed, e_allowed = _regions(dplan), _regions(eplan)
    f_allowed, h_allowed = _regions(fplan), _regions(hplan)
    g_allowed = _regions(gplan) if gplan else []
    r_allowed = _regions(rplan)
    fl_allowed = _regions(flplan) if flplan else []
    bl_allowed = _regions(blplan)
    mu_allowed = _regions(mplan)
    d_issues = gate_d_data.verify(
        fw, final, dplan,
        extra_allowed=tuple(e_allowed + f_allowed + h_allowed + g_allowed + r_allowed
                            + fl_allowed + bl_allowed + mu_allowed + name_allowed))
    e_issues = gate_e_ble.verify(
        fw, final, eplan,
        extra_allowed=tuple(d_allowed + f_allowed + h_allowed + g_allowed + r_allowed
                            + fl_allowed + bl_allowed + mu_allowed + name_allowed))
    f_issues = gate_f_data.verify(
        fw, final, fplan,
        extra_allowed=tuple(d_allowed + e_allowed + h_allowed + g_allowed + r_allowed
                            + fl_allowed + bl_allowed + mu_allowed + name_allowed))
    h_issues = gate_f_ble.verify(
        fw, final, hplan,
        extra_allowed=tuple(d_allowed + e_allowed + f_allowed + g_allowed + r_allowed
                            + fl_allowed + bl_allowed + mu_allowed + name_allowed))
    g_issues = gate_f_g24.verify(
        fw, final, gplan,
        extra_allowed=tuple(d_allowed + e_allowed + f_allowed + h_allowed + r_allowed
                            + fl_allowed + bl_allowed + mu_allowed + name_allowed)) \
        if gplan else []
    r_issues = gate_f_report.verify(
        fw, final, rplan,
        extra_allowed=tuple(d_allowed + e_allowed + f_allowed + h_allowed + g_allowed
                            + fl_allowed + bl_allowed + mu_allowed + name_allowed))
    bl_issues = gate_ble_early_map.verify(
        fw, final, blplan,
        extra_allowed=tuple(d_allowed + e_allowed + f_allowed + h_allowed + g_allowed
                            + r_allowed + fl_allowed + mu_allowed + name_allowed))
    fl_issues = gate_g24_firstlayer.verify(
        fw, final, flplan,
        extra_allowed=tuple(d_allowed + e_allowed + f_allowed + h_allowed + g_allowed
                            + r_allowed + bl_allowed + mu_allowed + name_allowed)) \
        if flplan else []
    mu_issues = gate_ble_media_usage.verify(
        fw, final, mplan,
        extra_allowed=tuple(d_allowed + e_allowed + f_allowed + h_allowed + g_allowed
                            + r_allowed + fl_allowed + bl_allowed + name_allowed))

    # 门 F 地址映射自检（用原厂固件）。当前 X220 cfg 的默认定义与 WK8855 原厂
    # 键码不同，factory-map-mismatch 是预期的只读布局差异，不作为阻断。
    map_issues, hits = gate_f_map.verify_factory_map(fw, board)
    map_known = [m for m in map_issues if m.code == "factory-map-mismatch"]
    map_err = [m for m in map_issues
               if m.level == "error" and m.code != "factory-map-mismatch"]

    diffs = [i for i, (a, b) in enumerate(zip(fw, final)) if a != b]
    cave_issues = gate_f_storage.check_region(fw)

    ok = not (d_issues or e_issues or f_issues or h_issues or g_issues or r_issues
              or bl_issues or fl_issues or mu_issues
              or map_err or ble_issues or [i for i in cave_issues if i.level == "error"])

    image_name = "GATE_F_Q_DUAL.bin" if gplan else "GATE_F_Q_BLE.bin"
    result = TestFirmware(
        image=final, ok=bool(ok), profile_path=pp, fw_path=fp,
        profile_name=profile.name, board_ref=profile.board_ref, g24=bool(g24),
        image_name=image_name, diff_count=len(diffs),
        d_issues=d_issues, e_issues=e_issues, f_issues=f_issues,
        h_issues=h_issues, g_issues=g_issues, r_issues=r_issues,
        bl_issues=bl_issues, fl_issues=fl_issues, mu_issues=mu_issues,
        es_issues=[],  # 边沿同步洞已删除（翻译前移后原厂影子天然一致）
        map_err=map_err, map_known=map_known, map_issues=map_issues, map_hits=list(hits),
        cave_issues=cave_issues,
        profile_label=profile_label, fw_label=fw_label,
        fw_size=len(fw), fw_sha=_sha(fw),
        ble_name=profile.ble_name, ble_name_changes=len(name_changes),
        ble_issues=ble_issues,
    )
    result.report = _report(result, profile, board, dplan, fplan, hplan, gplan,
                            rplan, flplan, blplan, mplan, diffs, orig=fw)
    return result


def _report(res: TestFirmware, profile: Profile, board: BoardDef,
            dplan, fplan, hplan, gplan, rplan, flplan, blplan, mplan,
            diffs: Sequence[int], *, orig: bytes) -> List[str]:
    """生成静态验证报告（与命令行历史逐行一致）。"""
    L: list[str] = []
    add = L.append
    mode_title = "BLE + 2.4G 双侧" if res.g24 else "BLE 单侧"
    add(f"# 门 F 第二层（{mode_title} · 媒体）静态验证报告（15 槽版）")
    add("")
    add("> 静态部分证明字节写入受控、洞可反汇编、保护区零触碰；")
    add("> 运行时正确性（媒体真输出、不吞键）靠刷机抓包实测。")
    add("> 2026-12-02 新口径：15 槽媒体写统一槽号 0xF0–0xFE（F7/F8 摘除、"
        "原 F9–F12 前移为槽 6–9、新增播放控制槽 10–14）；")
    add("> target 两模式公用，各模式代码查各自的槽号→dst 转换表"
        "（BLE @0x2E600，2.4G @0x4B210）。")
    add("")
    add("## 1. 输入")
    add(f"- 方案：`{res.profile_label or res.profile_path.name}`（**用户配置原样**："
        f"layer0 {len(profile.remap.layer0)} 条、fn_hotkey "
        f"{len(profile.remap.fn_hotkey)} 条，不精简、不裁剪）")
    add(f"- 盘体：`{profile.board_ref}`（只读默认布局）")
    add(f"- Fn 来源（方案 JSON layer0 生效 key_id 为唯一真值）："
        f"{fn_config.describe(profile, board)}；"
        f"矩阵 idx={list(fn_config.matrix_indices(profile, board))}，"
        f"GPIO 角色={fn_config.gpio_role(profile, board)}")
    add(f"- 固件：`{res.fw_label or res.fw_path.name}` {res.fw_size} B "
        f"SHA256 `{res.fw_sha}`")
    add(f"- 蓝牙设备名称：`{res.ble_name or '（未配置，保持基线原值）'}` "
        f"@0x{fwmap.BLE_NAME_OFFSET:X}（ANSI+0x00）；本次改动 "
        f"{res.ble_name_changes} B，镜像内读回："
        f"`{fwmap.read_ble_name(res.image) if res.ble_name else '—'}`")
    add("- 第一层媒体：方案里 layer0 的 0xF0..0xFE 一律按统一槽号写入两侧键码表；"
        "当前原厂链覆盖情况见 §1b，未覆盖槽待后续 HOOK 补齐，**不影响配置写入**")
    add("- 第二层：方案里 fn_hotkey 全部写入 mods/target 表；"
        "热键 mods 注入与未覆盖媒体槽按实现步骤逐步补齐，**不按当前能力裁剪配置**")
    add(f"- 叠加顺序：门D数据 → 门E V7 → 门F数据(公用槽号) → 门F BLE hook + 转换表"
        + (" → 门F 2.4G 帧末单洞 + dst表 + Fn位图" if gplan else "（未叠加 2.4G 侧）")
        + " → 媒体报告入口修复洞（仅 fn 按住时清 gate/flag 放行，fn 松开 no-op）"
        + " → BLE 专用 ID 早期翻译洞（0x1E700：0xB0+n→dst，取代旧 0x1EB28 出口洞）"
        + " → BLE 媒体消费出口洞（Win-only 上一轨/下一轨 + 播放暂停/停止覆写）"
        + (" → 2.4G 第一层媒体翻译洞" if gplan else ""))
    add("")
    add("## 1b. 门 D 第一层数据层（配置按最终标准全量写入）")
    add("")
    for line in gate_d_data.report_lines(dplan):
        add(line)
    add("")
    add("## 2. 门 F 数据层")
    add("")
    for line in gate_f_data.report_lines(fplan):
        add(line)
    add("")
    add("## 3. 门 F BLE hook")
    add("")
    for line in gate_f_ble.report_lines(hplan):
        add(line)
    add("")
    if gplan:
        add("## 3b. 门 F 2.4G 帧末单洞")
        add("")
        add("> 设计原则：Fn 在矩阵中只按原固件规范标识位置"
            "（方案 JSON layer0 生效 key_id=0xFF → FN_SRC_MAP）；")
        add("> 原固件完整扫描 0x411DA..0x413C0 期间不插洞；只在帧末 0x413C4 基于扫描结果")
        add("> local_84（完整矩阵位图）+ local_98（键码列表）处理。")
        add("")
        for line in gate_f_g24.report_lines(gplan):
            add(line)
        add("")
        add("## 3b-2. 2.4G 第一层媒体翻译洞")
        add("")
        if flplan:
            for line in gate_g24_firstlayer.report_lines(flplan):
                add(line)
        else:
            add("- （BLE 单侧生成，未叠加 2.4G 第一层洞）")
        add("")

    add("## 3c. 媒体报告入口修复洞（BLE）")
    add("")
    for line in gate_f_report.report_lines(rplan):
        add(line)
    add("")
    add("## 3d. BLE 专用 ID 早期翻译洞（根因修复）")
    add("")
    for line in gate_ble_early_map.report_lines(blplan):
        add(line)
    add("")
    add("## 3e. BLE 播放控制 usage 覆写洞")
    add("")
    for line in gate_ble_media_usage.report_lines(mplan):
        add(line)
    add("")

    add("## 4. 电气地址→表索引自检")
    add("")
    for line in gate_f_map.report_lines(res.map_issues, res.map_hits):
        add(line)
    add("")
    add("## 5. 落址校验")
    add("")
    for line in gate_f_storage.report_lines():
        add(line)
    add("")
    add("## 6. 静态校验结果")
    add("")
    add(f"- 门 D 数据层：{len(res.d_issues)} 条"
        + ("" if not res.d_issues else " — " + "; ".join(i.message for i in res.d_issues)))
    add(f"- 门 E V7：{len(res.e_issues)} 条"
        + ("" if not res.e_issues else " — " + "; ".join(res.e_issues)))
    add(f"- 门 F 数据层：{len(res.f_issues)} 条"
        + ("" if not res.f_issues else " — " + "; ".join(i.message for i in res.f_issues)))
    add(f"- 门 F BLE hook：{len(res.h_issues)} 条"
        + ("" if not res.h_issues else " — " + "; ".join(res.h_issues)))
    if res.g24:
        add(f"- 门 F 2.4G 帧末洞：{len(res.g_issues)} 条"
            + ("" if not res.g_issues else " — " + "; ".join(res.g_issues)))
    add(f"- 媒体报告入口修复洞：{len(res.r_issues)} 条"
        + ("" if not res.r_issues else " — " + "; ".join(res.r_issues)))
    add(f"- BLE 专用 ID 早期翻译洞：{len(res.bl_issues)} 条"
        + ("" if not res.bl_issues else " — " + "; ".join(res.bl_issues)))
    add(f"- BLE 播放控制 usage 覆写洞：{len(res.mu_issues)} 条"
        + ("" if not res.mu_issues else " — " + "; ".join(res.mu_issues)))
    if res.g24:
        add(f"- 2.4G 第一层媒体翻译洞：{len(res.fl_issues)} 条"
            + ("" if not res.fl_issues else " — " + "; ".join(res.fl_issues)))
    add(f"- 门 F 映射自检硬 error：{len(res.map_err)} 条"
        + ("" if not res.map_err else " — " + "; ".join(m.message for m in res.map_err)))
    add(f"- 已知 cfg 默认布局差异 factory-map-mismatch：{len(res.map_known)} 条"
        "（cfg 只读，按用户布局视为预期，不作为阻断）")
    add(f"- 蓝牙名称写入 / 读回校验：{len(res.ble_issues)} 条"
        + ("" if not res.ble_issues else " — " + "; ".join(res.ble_issues)))
    add(f"- 落址校验 error：{sum(1 for i in res.cave_issues if i.level == 'error')} 条")
    add(f"- 输出大小：{len(res.image)} B（一致：{len(res.image) == res.fw_path.stat().st_size}）")
    add(f"- 总差分：{res.diff_count} B；样例 "
        f"{', '.join(f'0x{i:X}' for i in diffs[:16])}"
        f"{' …' if len(diffs) > 16 else ''}")
    add(f"- 设备区 0x78000..0x7AFFF 零改动（补丁阶段不动）："
        f"{res.image[0x78000:0x7B000] == orig[0x78000:0x7B000]}")
    add(f"- 尾部 0x7B000..EOF 零改动：{res.image[0x7B000:] == orig[0x7B000:]}")
    add(f"- **静态结论：{'通过' if res.ok else '未通过'}**")
    add("")
    add("## 7. 实机验证清单（刷机后）")
    add("")
    add("1. 刷前备份：J-Link 读回全片留档，设备独有区 0x78000..0x7AFFF 用本机数据拼接；"
        "0x7B000..EOF 取镜像本体。")
    add("2. BLE 模式，HID 监控工具清空后开始监听。")
    add("3. 第一层：按方案 layer0 重定义的键，核对媒体/键码上报；BLE 已翻译的 8 槽"
        "（静音 / 音量− / 音量+ / 亮度− / 亮度+ / 播放器 / 上一轨 / 下一轨）应对齐，"
        "其余槽按原厂链处理（配置先行、能力逐步补齐），配置字节全部按标准写入（见 §2）。")
    add("3b. 上一轨/下一轨：BLE Windows 下第二层 target 0xFB/0xFC（dst F7/F8）"
        "应上报标准 Consumer 0x00B6/0x00B5，不再发 Win 表B 错码 0x00E2/0x00EA；"
        "Android 侧 FC=F7/F8 交还原厂表A，不干预。播放器槽（target 0xFA/dst F6）"
        "为保护原厂 F9–F11 Android 媒体层，本版交还原厂，不再发 0x0183。"
        "2.4G 第一层播放控制靠 0x4A6B8 A0–B4 分支兑现；"
        "2.4G 第二层播放控制槽（slot>=0x0A）无 F 源键码，暂不兑现（配置先行）。")
    add("3c. 按住连发回归：媒体键按住应只发 1 DOWN + 1 UP（对齐 2.4G 原厂）；"
        "修复前 BLE 媒体按住 1026ms 发 34 对 DOWN/UP，靠边沿同步洞补 FE=FC 抑制。")
    add("4. 第二层（已兑现媒体槽，如 Q→静音）：按住 Fn + 目标键应上报对应媒体，"
        "目标键自身普通键码不漏出；未兑现槽待 HOOK 补齐后再验。")
    add("5. 矩阵 Fn（Fn 源键见第 1 节）：帧末洞 0x1ECC4 采完整扫描态，"
        "门 F V2 洞 0x1ECC8 只读本帧结果并写媒体缓冲，不在扫描循环内插洞。")
    add("6. 松开 Fn 后再按目标键：应恢复第一层行为。")
    add("7. 刷前先读出全片备份留档；回滚功能已删除，异常时重新刷入该备份镜像。")
    if res.g24:
        add("")
        add("### 2.4G 模式（本版新增）")
        add("")
        add("8. 切到 2.4G 模式，HID 监控清空后监听。")
        add("9. 第一层：同 BLE 第 3 步，按方案 layer0 重定义的键核对。")
        add("10. 第二层（已兑现媒体槽）：按住 GPIO Fn + 目标键，"
            "抓包看未报目标键普通键码且有对应 Consumer 信号即可。")
        add("11. 按住矩阵 Fn + 目标键（Fn 源键见第 1 节）：同上；"
            "Fn 源键应被吞（0xDF，不进报告）。")
        add("12. 松开 Fn 后再按目标键：恢复第一层行为。")
    add("")
    return L


__all__ = ["DEFAULT_FW", "DEFAULT_PROFILE", "TestFirmware", "TestFirmwareError",
           "build", "build_from"]
