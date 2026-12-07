"""主窗口 —— PySide6。

组装 UI：
- 菜单/工具栏：盘体/布局选择、方案 新建/打开/保存/另存为、重置、退出；
  第二行工具栏提供蓝牙设备名称（写入固件 0x21228 的 ANSI 字符串）；
  第三行工具栏是**内联刷写栏**（基线 / SWD 速度 / 用户配置开关 /
  另存补丁 / 刷写 / 刷其他固件 + 状态），没有独立刷写窗口，见 app.flash_ops。
- **固件生成沿用主界面已有按钮**：「另存补丁」「刷写」共用 `_make_patch()`，
  内部走 `core.test_firmware.build_from()`（门 D/E/F 全链路）；方案取
  「当前打开的方案」，固定 BLE + 2.4G 双侧。没有独立的测试固件对话框。
- 中央：居中的可滚动键盘视图（app.keyboard_view）。
- 按键设置：点击键帽弹出对话框（app.key_dialog，内部复用 key_inspector）；
  右键键帽可「清空按键设置」。
- 状态栏：当前板 / 方案名 / dirty(*) / 图例。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from core.board import BoardDef, KeyCell, BoardCfgError
from core.board_registry import (
    default_display,
    discover as discover_boards,
    display_for_file,
    display_names,
    entry_for,
    file_for,
    path_for,
    reload as reload_boards,
)
from core.key_names import KeyNameTable
from core.paths import (
    PROFILES_DIR,
    available_layouts,
    layout_path,
    profile_path,
)
from core import fwmap
from core import device_ids
from core.output_log import (
    LogPaths,
    default_log_dir,
    latest_output_log,
)
from core.layout import key_ref, same_as_default
from core.profile import FnHotkey, Profile, ProfileError

from app.keyboard_view import KeyboardView
from app.key_dialog import KeySettingsDialog
from app.profile_manager import ProfileManager
from app import flash_ops


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, parent: Optional[QtWidgets.QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle("KC-1957 键盘改造工具")
        self.resize(1280, 720)
        # 窗口图标：main.ico（项目根目录），缺失时静默跳过
        _icon = Path(__file__).resolve().parent.parent / "main.ico"
        if _icon.exists():
            self.setWindowIcon(QtGui.QIcon(str(_icon)))

        self.pm = ProfileManager(self)
        self._names: Optional[KeyNameTable] = None
        self._board: Optional[BoardDef] = None
        self._board_issues: List = []      # board.BoardIssue 列表
        self._last_patched_path: Optional[str] = None  # 最近一次生成的补丁固件
        self._hid_monitor: Optional[QtWidgets.QWidget] = None  # HID CODE 实时监控（非模态）

        self._build_menu()
        self._build_toolbar()
        self._build_flash_bar()
        self._build_central()
        self._build_status()

        # 信号
        self.pm.changed.connect(self._on_profile_changed)
        self.pm.dirty_changed.connect(lambda _: self._update_status())
        self.pm.error.connect(self._on_error)

        # 初始：默认盘体 = 注册表里第一个可用 cfg（不针对任何型号）
        default = default_display()
        self._load_board(default)
        self.pm.new(file_for(default), name="未命名方案")

    # -- 构建 ---------------------------------------------------------------
    def _build_menu(self) -> None:
        mb = self.menuBar()
        f = mb.addMenu("文件(&F)")
        f.addAction("新建方案", self._new_profile)
        f.addAction("打开方案…", self._open_profile)
        f.addAction("保存", self._save_profile)
        f.addAction("另存为…", self._save_as_profile)
        f.addSeparator()
        f.addAction("重置全部改键…", self._reset_profile)
        f.addAction("另存补丁固件…", self._save_patch)
        f.addAction("刷写（按用户配置决定是否读设备混合）", self._flash_start)
        f.addAction("打开输出日志…", self._open_output_log)
        f.addAction("打开日志目录…", self._open_log_dir)
        f.addSeparator()
        f.addAction("重新扫描盘体…", self._reload_boards)
        f.addAction("盘体合规检查…", self._show_board_issues)
        f.addSeparator()
        f.addAction("退出", self.close)

        t = mb.addMenu("工具(&T)")
        # 2026-12-01 21:xx：Fn / GPIO LCtrl 直接在按键检视器第一层定义
        # （该键设为 0xFF=Fn，GPIO 设为 0xE0=LCtrl），不再有独立对话框。
        # 固件生成/刷写沿用主界面第三行工具栏的「另存补丁」「刷写」「刷其他固件」，
        # 不再新开测试固件对话框。
        t.addAction("HID CODE 实时监控…", self._open_hid_monitor)

    def _build_toolbar(self) -> None:
        tb = self.addToolBar("主工具栏")
        tb.setMovable(False)
        lbl = QtWidgets.QLabel("盘体：")
        tb.addWidget(lbl)
        self.board_combo = QtWidgets.QComboBox()
        self.board_combo.addItems(display_names())
        self.board_combo.setCurrentText(default_display())
        self.board_combo.currentTextChanged.connect(self._on_board_changed)
        # 长名字（cfg 的 board_label）需要更宽的显示区
        self.board_combo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.AdjustToContents)
        tb.addWidget(self.board_combo)

        # 盘体后面增加 logical_layouts（键名表）选项
        _sp = QtWidgets.QWidget()
        _sp.setFixedWidth(12)
        tb.addWidget(_sp)
        layout_lbl = QtWidgets.QLabel("布局：")
        tb.addWidget(layout_lbl)
        self.layout_combo = QtWidgets.QComboBox()
        self.layout_combo.currentTextChanged.connect(self._on_layout_changed)
        tb.addWidget(self.layout_combo)

        # 顶部盘体/布局信息字体加大一号
        tf = self.font()
        tf.setPointSize(max(8, tf.pointSize() + 1))
        for w in (lbl, self.board_combo, layout_lbl, self.layout_combo):
            w.setFont(tf)

        # Ctrl/Fn 互换已由逐键自定义实现，不再有独立的全局 Fn 动作选项。
        tb.addSeparator()
        tb.addAction("新建", self._new_profile)
        tb.addAction("打开", self._open_profile)
        tb.addAction("保存", self._save_profile)
        tb.addAction("另存", self._save_as_profile)
        tb.addSeparator()
        tb.addAction("重置", self._reset_profile)
        tb.addSeparator()
        #tb.addAction("HID CODE 实时监控…", self._open_hid_monitor)
        self.btn_hid_monitor = QtWidgets.QPushButton("HID 实时监控…")
        self.btn_hid_monitor.setToolTip(
            "实时监控 HID 数据包，用于调试键盘与主机的通信；非模态窗口，可同时操作主界面。")
        self.btn_hid_monitor.clicked.connect(self._open_hid_monitor)
        tb.addWidget(self.btn_hid_monitor)

        # 顶部功能选项字体加大一号
        for _btn in tb.findChildren(QtWidgets.QToolButton):
            _btn.setFont(tf)

        # 第二行工具栏：蓝牙设备名称（MOD 改写固件 0x21228 的 ANSI 字符串）。
        # 单独一行，避免与主工具栏的盘体/布局/方案按钮挤在一起被隐藏。
        self.addToolBarBreak()
        tb2 = self.addToolBar("固件选项")
        tb2.setMovable(False)
        ble_lbl = QtWidgets.QLabel("蓝牙名称：")
        tb2.addWidget(ble_lbl)
        self.ble_name_edit = QtWidgets.QLineEdit(fwmap.DEFAULT_BLE_NAME)
        # 字符数上限兜底；真正的限制按 ANSI 编码后的字节数（见 fit_ble_name）
        self.ble_name_edit.setMaxLength(fwmap.BLE_NAME_MAX_BYTES)
        self.ble_name_edit.setFixedWidth(180)
        self.ble_name_edit.setToolTip(
            f"原厂名称：{fwmap.DEFAULT_BLE_NAME}\n"
            f"MOD 时以 ANSI({fwmap.BLE_NAME_ENCODING}) 编码 + 0x00 写入固件 "
            f"0x{fwmap.BLE_NAME_OFFSET:X}，编码后不得超过 "
            f"{fwmap.BLE_NAME_MAX_BYTES} 字节。\n"
            "非 ASCII 字符在部分主机上可能显示异常，建议优先使用 ASCII。")
        self.ble_name_edit.textChanged.connect(self._on_ble_name_changed)
        tb2.addWidget(self.ble_name_edit)
        # 名称字节数提示（ANSI 编码后长度，超限标红）
        self.ble_name_count = QtWidgets.QLabel("0/%d 字节" % fwmap.BLE_NAME_MAX_BYTES)
        self.ble_name_count.setToolTip(
            "ANSI 编码后的字节数；超过上限会被拒绝写入固件。")
        tb2.addWidget(self.ble_name_count)

        bleid_lbl = QtWidgets.QLabel("ID：")
        tb2.addWidget(bleid_lbl)
        self.ble_id_edit = QtWidgets.QLineEdit("")
        self.ble_id_edit.setToolTip("键盘的蓝牙唯一识别码")
        tb2.addWidget(self.ble_id_edit)
        tb2.addSeparator()

        g24id_lbl = QtWidgets.QLabel("2.4G配对：")
        tb2.addWidget(g24id_lbl)
        self.g24_id_edit = QtWidgets.QLineEdit("")
        self.g24_id_edit.setToolTip("键盘的2.4G配对编码")
        tb2.addWidget(self.g24_id_edit)

        for _w in (ble_lbl, bleid_lbl, g24id_lbl, self.ble_name_edit,
                   self.ble_name_count, self.ble_id_edit, self.g24_id_edit):
            _w.setFont(tf)
        self._update_ble_name_count()

        # ── 设备身份码：仅在「未勾选用户配置」时可改 ──────────────────────
        # 勾选用户配置 = 刷写时用键盘现场数据覆盖 0x78000..0x7AFFF，
        # 此时改了也会被覆盖，所以直接禁用并显示占位提示。
        self.ble_id_edit.setFixedWidth(140)
        self.g24_id_edit.setFixedWidth(240)
        self.ble_id_edit.setPlaceholderText("（保持键盘当前值）")
        self.g24_id_edit.setPlaceholderText("（保持键盘当前值）")
        self.ble_id_edit.setToolTip(
            "键盘蓝牙唯一码（6 字节，小端）。\n"
            "初始值取基线固件 0C04F3FB 记录后的 6 字节；\n"
            "仅当**未勾选**「用户配置」时生效，会改写用户区所有 0C04F3FB 记录。")
        self.g24_id_edit.setToolTip(
            "2.4G 配对 ID（12 字节）。\n"
            "初始值取基线固件 0C03F3FC 记录后的 12 字节；\n"
            "仅当**未勾选**「用户配置」时生效，会改写用户区所有 0C03F3FC 记录。")
        self._id_defaults = (None, None)

    # -- 设备身份码（BLE / 2.4G） -------------------------------------------
    def _load_ids_from_baseline(self) -> None:
        """从基线固件读取两个 ID 的初始值并填入编辑框。"""
        if not hasattr(self, "_baseline_path"):
            return
        src = self._current_baseline()
        if not src:
            self._id_defaults = (None, None)
            return
        try:
            raw = Path(src).read_bytes()
        except OSError:
            self._id_defaults = (None, None)
            return
        ble = device_ids.default_ble_id(raw)
        g24 = device_ids.default_g24_id(raw)
        self._id_defaults = (ble, g24)
        if ble is not None:
            self.ble_id_edit.setText(device_ids.format_hex(ble))
        if g24 is not None:
            self.g24_id_edit.setText(device_ids.format_hex(g24))

    def _on_user_config_toggled(self, checked: bool) -> None:
        """勾选「用户配置」时禁用 ID 编辑（现场值会覆盖，改了也不生效）。"""
        editable = not checked
        for w in (self.ble_id_edit, self.g24_id_edit):
            w.setReadOnly(not editable)
            w.setEnabled(editable)
        if not checked:
            self._load_ids_from_baseline()

    def _apply_edited_ids(self, image: bytes) -> bytes:
        """按编辑框内容改写镜像用户区的身份码（未勾选用户配置时调用）。"""
        ble, g24 = self._id_defaults
        ble_text = self.ble_id_edit.text().strip()
        g24_text = self.g24_id_edit.text().strip()
        try:
            ble_val = device_ids.parse_hex(ble_text, device_ids.BLE_ID_LEN, "蓝牙 ID")
            g24_val = device_ids.parse_hex(g24_text, device_ids.G24_ID_LEN, "2.4G 配对 ID")
        except device_ids.DeviceIdError as exc:
            raise device_ids.DeviceIdError(str(exc)) from exc
        buf = bytearray(image)
        n_ble = device_ids.apply_ble_id(buf, ble_val)
        n_g24 = device_ids.apply_g24_id(buf, g24_val)
        if n_ble == 0:
            raise device_ids.DeviceIdError(
                "镜像用户区里找不到 0C04F3FB 记录，无法写入蓝牙 ID")
        self.flash_status.setToolTip(
            f"ID 已写入：蓝牙 {n_ble} 条 / 2.4G {n_g24} 条")
        return bytes(buf)

    # -- 刷写（J-Link，主界面内联，无独立窗口） ------------------------------
    def _build_flash_bar(self) -> None:
        """第三行工具栏：基线固件 + 用户配置开关 + 另存补丁 / 刷写 / 刷其他固件 + 状态。

        「用户配置」勾选（默认）：刷入前先读键盘当前固件，把设备独有区
        （0x78000..0x7AFFF）混合进镜像再写入；不勾选：不读键盘、不备份、
        不混合，直接把镜像整片写入。两种情况都做写后读回逐字节比对。
        回滚功能已整体删除（UI / 底层 / CLI 均无）。
        """
        self.addToolBarBreak()
        tb = self.addToolBar("刷写（J-Link）")
        tb.setMovable(False)
        tf = self.font()
        tf.setPointSize(max(8, tf.pointSize() + 1))

        lbl = QtWidgets.QLabel("基线：")
        tb.addWidget(lbl)

        # 基线文件名直接显示在按钮上（与原显示标签合并），点按钮即可重新选择。
        self.btn_baseline_pick = QtWidgets.QPushButton("（未选基线固件）")
        self.btn_baseline_pick.setMinimumWidth(200)
        self.btn_baseline_pick.setToolTip(
            "点此选择原厂（未打补丁）512 KiB 固件作为补丁基线；默认取 Dev/WK8855_88.bin")
        self.btn_baseline_pick.clicked.connect(self._pick_baseline)
        tb.addWidget(self.btn_baseline_pick)
        tb.addSeparator()

        tb.addWidget(QtWidgets.QLabel("J-Link 速度"))
        self.flash_speed = QtWidgets.QComboBox()
        for khz in flash_ops.SPEED_CHOICES:
            self.flash_speed.addItem(f"{khz} kHz", khz)
        self.flash_speed.setCurrentIndex(
            max(0, flash_ops.SPEED_CHOICES.index(flash_ops.DEFAULT_SPEED_KHZ)))
        self.flash_speed.setToolTip(
            "J-Link SWD 时钟。1000 kHz 最稳；选更快速度时连接失败会自动降速重试。")
        tb.addWidget(self.flash_speed)
        tb.addSeparator()

        self.chk_user_config = QtWidgets.QCheckBox("保持键盘设置")
        self.chk_user_config.setChecked(True)   # 默认选中：刷入前混合键盘现场配置
        self.chk_user_config.setToolTip(
            "选中（默认）：刷入前先读出键盘当前固件，把设备独有区 0x78000..0x7AFFF "
            "混合进镜像再写入（保留本机配置 / 配对）。\n"
            "不选中：不读键盘、不备份、不混合，直接把镜像整片写入。\n"
            "两种情况都做写后 J-Link 校验 + 读回逐字节比对。")
        self.chk_user_config.toggled.connect(self._on_user_config_toggled)
        tb.addWidget(self.chk_user_config)

        self.btn_save_patch = QtWidgets.QPushButton("另存")
        self.btn_flash = QtWidgets.QPushButton("刷写")
        self.btn_flash_image = QtWidgets.QPushButton("刷指定固件")
        self.btn_save_patch.setToolTip(
            "① 盘体校验 ② 按当前方案生成门 D/E/F 测试固件（BLE + 2.4G 双侧）→ 另存镜像")
        self.btn_flash.setToolTip(
            "① 校验设置 ② 按当前方案生成门 D/E/F 测试固件 "
            "③ 按「用户配置」决定是否读设备混合 ④ 擦写校验 ⑤ 复位")
        self.btn_flash_image.setToolTip(
            "跳过生成，选一份完整的其他 512 KiB 镜像直接刷入；"
            "是否读键盘混合由「用户配置」决定")
        self.btn_save_patch.clicked.connect(self._save_patch)
        self.btn_flash.clicked.connect(self._flash_start)
        self.btn_flash_image.clicked.connect(self._flash_image_start)
        for b in (self.btn_save_patch, self.btn_flash, self.btn_flash_image):
            tb.addWidget(b)

        tb.addSeparator()
        self.flash_status = QtWidgets.QLabel("就绪")
        self.flash_status.setStyleSheet("color:#94a3b8;")
        tb.addWidget(self.flash_status)

        for w in (lbl, self.btn_baseline_pick, self.flash_speed,
                  self.chk_user_config, self.btn_save_patch, self.btn_flash,
                  self.btn_flash_image, self.flash_status):
            w.setFont(tf)
        for _btn in tb.findChildren(QtWidgets.QToolButton):
            _btn.setFont(tf)

        self._flash_worker: Optional[flash_ops.FlashWorker] = None
        self._baseline_path: Optional[str] = self._default_baseline()
        self._refresh_flash_bar()
        self._load_ids_from_baseline()
        self._on_user_config_toggled(self.chk_user_config.isChecked())

    @staticmethod
    def _default_baseline() -> Optional[str]:
        """默认基线：Dev/WK8855_88.bin（存在才用；不存在再退回 KC1957_88.bin）。"""
        root = Path(__file__).resolve().parents[2]
        for name in ("WK8855_88.bin", "KC1957_88.bin"):
            cand = root / name
            if cand.is_file():
                return str(cand)
        return None

    def _current_baseline(self) -> Optional[str]:
        p = self._baseline_path
        return p if p and Path(p).is_file() else None

    def _refresh_flash_bar(self) -> None:
        """刷新基线显示与两个按钮的可用性。"""
        b = self._current_baseline()
        if b is None:
            self.btn_baseline_pick.setText("（未选基线固件）")
            self.btn_baseline_pick.setStyleSheet("color:#f59e0b;")
            self.btn_baseline_pick.setToolTip("点此挑一份原厂（未打补丁）512 KiB 固件")
        else:
            self.btn_baseline_pick.setText(Path(b).name)
            self.btn_baseline_pick.setStyleSheet("color:#cbd5e1;")
            self.btn_baseline_pick.setToolTip(f"点击更换基线固件：{b}")
        ready = (b is not None and self.pm.profile is not None
                 and getattr(self, "_board", None) is not None)
        busy = self._flash_worker is not None and self._flash_worker.isRunning()
        self.btn_save_patch.setEnabled(ready and not busy)
        self.btn_flash.setEnabled(ready and not busy)
        # 「刷其他固件」不依赖基线/方案，只需设备在线；这里只在忙时禁用。
        self.btn_flash_image.setEnabled(not busy)
        self.chk_user_config.setEnabled(not busy)

    def _pick_baseline(self) -> None:
        start = self._current_baseline() or str(Path(__file__).resolve().parents[2])
        p, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择基线固件（原厂、未打补丁）", start,
            "固件 (*.bin);;所有文件 (*)")
        if p:
            self._baseline_path = p
            self._refresh_flash_bar()
            self._load_ids_from_baseline()

    def _flash_set_busy(self, on: bool, op: str = "") -> None:
        for b in (self.btn_save_patch, self.btn_flash, self.btn_flash_image,
                  self.btn_baseline_pick, self.chk_user_config):
            b.setEnabled(not on)
        self.flash_speed.setEnabled(not on)
        if on:
            self.flash_status.setText(f"正在{op}…")
            self.flash_status.setStyleSheet("color:#f59e0b;")
        else:
            self._refresh_flash_bar()

    # -- ① + ② 合规校验与固件生成（界面线程，沿用主界面按钮） ----------------
    def _make_patch(self, src: str, dst_for_log: str):
        """生成待刷镜像：盘体合规检查 + 门 D/E/F 全链路（固定双侧）。

        生成逻辑与命令行 ``tools/e2e_gate_f.py`` 共用
        ``core.test_firmware.build_from``；方案取**当前打开的方案**
        （含未保存修改），cfg 只读。返回 ``TestFirmware``
        （``.ok`` 且 ``.image`` 为整片镜像）；任何阻断/失败返回 ``None``。
        """
        errs = self._board_error_texts()
        if errs:
            QtWidgets.QMessageBox.critical(
                self, "① 设置合规性校验未通过",
                "盘体定义存在错误（不影响加载显示，但会阻断生成/刷写）：\n\n"
                + "\n".join("· " + m for m in errs)
                + "\n\n请检查盘体 .cfg 后重试。")
            return None
        if self.pm.profile is None or self._board is None:
            return None

        fw_path = Path(src)
        try:
            fw = fw_path.read_bytes()
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "读取基线固件失败", str(exc))
            return None

        # 方案来源标注：已保存显示文件名，未保存显示「当前方案（未保存）」。
        pm_path = getattr(self.pm, "path", None)
        profile_label = (Path(pm_path).name if pm_path else "当前方案（未保存）")
        if self.pm.dirty:
            profile_label += " *"

        from core import test_firmware
        try:
            result = test_firmware.build_from(
                self.pm.profile, self._board, fw,
                profile_path=Path(pm_path) if pm_path else Path(profile_label),
                fw_path=fw_path, g24=True,
                profile_label=profile_label, fw_label=fw_path.name,
            )
        except test_firmware.TestFirmwareError as exc:
            QtWidgets.QMessageBox.critical(
                self, "生成失败", f"门 D/E/F 固件生成失败：\n{exc}")
            return None

        board_label = self.board_combo.currentText() or "（未知盘体）"
        if not result.ok:
            self._write_test_log(result, src, dst_for_log, board_label)
            errors = self._test_error_texts(result)
            text = ("以下静态校验未通过，**未写出任何固件字节**：\n\n"
                    + ("\n".join("· " + m for m in errors)
                       if errors else "· 未知原因")
                    + "\n\n提示：只写用户方案定义的字节；cfg 只读，不做兼容迁移。")
            paths = getattr(self, "_last_log_paths", None)
            if paths is not None:
                text += f"\n\n完整报告已写入输出日志：\n{paths.output_log}"
            box = QtWidgets.QMessageBox(self)
            box.setWindowTitle("① 静态校验被阻断")
            box.setIcon(QtWidgets.QMessageBox.Critical)
            box.setText(text)
            box.exec()
            return None
        # 未勾选「用户配置」= 整片覆盖，此时身份码按界面改写；
        # 勾选时保留键盘现场值，不做改写。
        if not self.chk_user_config.isChecked():
            try:
                new_image = self._apply_edited_ids(result.image)
                # 镜像已变：同步 sha256 / 差分，避免日志与确认框显示旧值
                import hashlib as _hashlib
                result.image = new_image
                result.sha256 = _hashlib.sha256(new_image).hexdigest()
                result.diff_count = sum(
                    1 for a, b in zip(fw, new_image) if a != b)
            except device_ids.DeviceIdError as exc:
                QtWidgets.QMessageBox.critical(
                    self, "设备身份码无效", f"{exc}\n\n请检查「ID」与「2.4G配对」输入。")
                return None
        return result

    @staticmethod
    def _test_error_texts(result) -> List[str]:
        """汇总各层 error 供弹窗显示（e/h/g 层 issue 是字符串）。"""
        texts: List[str] = []
        for name, issues in (
            ("门D", result.d_issues), ("门E", result.e_issues),
            ("门F数据", result.f_issues), ("门F BLE", result.h_issues),
            ("门F 2.4G", result.g_issues), ("映射", result.map_err),
        ):
            for i in issues:
                msg = getattr(i, "message", str(i))
                texts.append(f"[{name}] {msg}")
        for i in result.cave_issues:
            if getattr(i, "level", "") == "error":
                texts.append(f"[落址] {getattr(i, 'message', str(i))}")
        return texts

    def _write_test_log(self, result, src: str, dst: str,
                        board_label: str) -> Optional[object]:
        """把测试固件报告写入原输出日志，并在 logs/gateF/ 留一份。"""
        from core import output_log, test_firmware
        try:
            paths = output_log.write_test_firmware_report(
                result, source=src, dst=dst, board_label=board_label)
        except OSError as exc:
            QtWidgets.QMessageBox.warning(
                self, "日志写入失败",
                f"报告未能写入输出日志：{exc}\n\n（不影响已生成的固件）")
            return None
        self._last_log_paths = paths
        # 与 CLI 同目录留档，便于贴给他人 / 对照实机抓包。
        try:
            rep = test_firmware.DEFAULT_PROFILE.parent / (
                "GATE_F_Q_DUAL_REPORT.md" if result.g24
                else "GATE_F_Q_BLE_REPORT.md")
            rep.parent.mkdir(parents=True, exist_ok=True)
            rep.write_text("\n".join(result.report) + "\n", encoding="utf-8")
        except OSError:
            pass                      # 留档失败不影响主流程
        return paths

    # -- 另存补丁 -----------------------------------------------------------
    def _save_patch(self) -> None:
        """① 校验 → ② 基于基线生成补丁 → 另存为文件。"""
        src = self._current_baseline()
        if src is None:
            QtWidgets.QMessageBox.warning(
                self, "缺少基线固件",
                "请先点刷写栏显示基线文件名的按钮，选择一份原厂（未打补丁）512 KiB 固件。")
            return
        dev_dir = str(Path(src).parent)
        dst, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "另存补丁固件", str(Path(dev_dir) / "KC-1957_88_patched.bin"),
            "固件 (*.bin);;所有文件 (*)")
        if not dst:
            return
        self.flash_status.setText("① 校验并生成测试固件…")
        self.flash_status.setStyleSheet("color:#f59e0b;")
        QtWidgets.QApplication.processEvents()
        result = self._make_patch(src, dst)
        if result is None:
            self.flash_status.setText("已取消")
            self.flash_status.setStyleSheet("color:#94a3b8;")
            return
        try:
            with open(dst, "wb") as fh:
                fh.write(result.image)
        except OSError as exc:
            QtWidgets.QMessageBox.critical(self, "写出失败", str(exc))
            self.flash_status.setText("✗ 写出失败")
            self.flash_status.setStyleSheet("color:#dc2626;")
            return
        self._last_patched_path = dst
        board_label = self.board_combo.currentText() or "（未知盘体）"
        paths = self._write_test_log(result, src, dst, board_label)
        self.flash_status.setText(f"✓ 已另存测试固件：{Path(dst).name}")
        self.flash_status.setStyleSheet("color:#22c55e;")
        self.flash_status.setToolTip(dst)
        flash_ops.append_ops_log([f"另存测试固件：{dst} SHA256={result.sha256}"])
        self._show_patch_done_dialog(dst, result, paths)
        self._refresh_flash_bar()

    # -- 刷写（六步一次走完） -------------------------------------------------
    def _flash_start(self) -> None:
        if self._flash_worker is not None and self._flash_worker.isRunning():
            return
        src = self._current_baseline()
        if src is None:
            QtWidgets.QMessageBox.warning(
                self, "缺少基线固件",
                "请先点刷写栏显示基线文件名的按钮，选择一份原厂（未打补丁）512 KiB 固件。")
            return
        # ① 合规校验 + ② 门 D/E/F 生成测试固件（界面线程，固定双侧）
        self.flash_status.setText("① 校验设置 / ② 生成测试固件…")
        self.flash_status.setStyleSheet("color:#f59e0b;")
        QtWidgets.QApplication.processEvents()
        result = self._make_patch(src, "（内存，刷写用）")
        if result is None or not result.image:
            self.flash_status.setText("已取消")
            self.flash_status.setStyleSheet("color:#94a3b8;")
            return
        patch = bytes(result.image)
        board_label = self.board_combo.currentText() or "（未知盘体）"
        self._write_test_log(result, src, "（内存，刷写用）", board_label)
        mix = self.chk_user_config.isChecked()
        if mix:
            steps = ("③ 从键盘读出当前固件（logs/flash_backup_*.bin，现场留档）\n"
                     "④ 补丁与本机现场混合（设备独有区 0x78000..0x7AFFF 用本机数据）\n"
                     "⑤ 擦除并写入 ")
        else:
            steps = "③ 不读键盘、不备份、不混合，直接写入镜像 "
        ans = QtWidgets.QMessageBox.question(
            self, "确认刷写",
            f"即将执行完整刷写流程：\n\n"
            f"基线固件：{src}\n"
            f"方案：{result.profile_label}（{result.profile_path}）\n"
            f"模式：BLE + 2.4G 双侧\n"
            f"SHA256：{result.sha256}\n"
            f"总差分：{result.diff_count} B · 静态校验通过\n\n"
            f"用户配置：{'选中（保留键盘当前配置）' if mix else '未选中（整片覆盖，不保留键盘配置）'}\n"
            + steps + f"{len(patch)} 字节 → J-Link 校验 → 读回比对\n"
            f"{'⑥' if mix else '④'} 复位键盘\n\n确定继续？",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No)
        if ans != QtWidgets.QMessageBox.Yes:
            self.flash_status.setText("已取消")
            self.flash_status.setStyleSheet("color:#94a3b8;")
            return

        speeds = flash_ops.speed_plan(int(self.flash_speed.currentData()))
        self._flash_set_busy(True, "刷写")
        self.flash_status.setToolTip("")

        def job(w: "flash_ops.FlashWorker") -> dict:
            return flash_ops.run_flash_flow(speeds=speeds, patch=patch,
                                            mix_device=mix, note=w.note)

        self._start_flash_worker("刷写", job)

    def _flash_image_start(self) -> None:
        """选一份完整 512 KiB 的其他固件镜像，跳过生成直接刷入。"""
        if self._flash_worker is not None and self._flash_worker.isRunning():
            return
        start = self._current_baseline() or str(Path(__file__).resolve().parents[2])
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "选择要刷入的其他固件镜像（完整 512 KiB）", start,
            "固件 (*.bin);;所有文件 (*)")
        if not path:
            return
        from core import fwm3 as _fwm3
        try:
            _fwm3.validate_image(Path(path).read_bytes(), what="待刷固件")
        except Exception as exc:  # noqa: BLE001
            QtWidgets.QMessageBox.critical(
                self, "镜像不合法", f"「{path}」不是合法的 512 KiB 固件镜像：\n{exc}")
            return
        mix = self.chk_user_config.isChecked()
        if mix:
            steps = ("② 从键盘读出当前固件（logs/flash_backup_*.bin，现场留档）\n"
                     "③ 设备独有区 0x78000..0x7AFFF 用本机数据混合，其余取该镜像\n"
                     "④ 写入 → 校验 → 读回比对\n"
                     "⑤ 复位键盘")
        else:
            steps = ("② 不读键盘、不备份、不混合，直接把该镜像整片写入\n"
                     "③ J-Link 校验 → 读回比对\n"
                     "④ 复位键盘")
        ans = QtWidgets.QMessageBox.question(
            self, "确认刷入其他固件",
            f"即将把指定的其他固件镜像直接刷入键盘（不按方案生成）：\n\n"
            f"镜像：{path}\n"
            f"用户配置：{'选中（保留键盘当前配置）' if mix else '未选中（整片覆盖，不保留键盘配置）'}\n\n"
            + steps + "\n\n确定继续？",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No)
        if ans != QtWidgets.QMessageBox.Yes:
            return
        speeds = flash_ops.speed_plan(int(self.flash_speed.currentData()))
        self._flash_set_busy(True, "刷其他固件")
        self.flash_status.setToolTip("")

        def job(w: "flash_ops.FlashWorker") -> dict:
            return flash_ops.run_flash_image_flow(image=path, speeds=speeds,
                                                  mix_device=mix, note=w.note)

        self._start_flash_worker("刷其他固件", job)

    def _start_flash_worker(self, op: str, job) -> None:
        worker = flash_ops.FlashWorker(op, job, self)
        worker.log.connect(self._flash_log)
        worker.done.connect(self._flash_done)
        worker.failed.connect(self._flash_failed)
        worker.finished.connect(self._flash_finished)
        self._flash_worker = worker
        worker.start()

    def _flash_log(self, msg: str) -> None:
        self.flash_status.setText(msg)
        self.flash_status.setToolTip(msg)

    def _flash_done(self, op: str, res: dict) -> None:
        mix = bool(res.get("mix_device", True))
        text = (f"✓ {op}成功：已写入 {res.get('written_bytes', 0)} 字节，"
                f"读回校验一致，键盘已复位"
                f"（{'保留键盘配置' if mix else '整片覆盖，未保留键盘配置'}）")
        self.flash_status.setText(text)
        self.flash_status.setStyleSheet("color:#22c55e;")
        self.flash_status.setToolTip(text)
        detail = "，".join(f"{k}={res[k]}" for k in
                           ("backup", "merged", "speed", "written_bytes",
                            "mix_device") if k in res)
        flash_ops.append_ops_log([f"{op}：{text}" + (f"（{detail}）" if detail else "")])
        self._refresh_flash_bar()
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("刷写成功")
        box.setIcon(QtWidgets.QMessageBox.Information)
        lines = [f"{text}。"]
        if res.get("backup"):
            lines.append(f"键盘现场留档：{res['backup']}")
        if res.get("merged"):
            lines.append(f"混合镜像留档：{res['merged']}")
        box.setText("\n".join(lines))
        box.exec()

    def _flash_failed(self, op: str, msg: str) -> None:
        self.flash_status.setText(f"✗ {op}失败")
        self.flash_status.setStyleSheet("color:#dc2626;")
        self.flash_status.setToolTip(msg)
        flash_ops.append_ops_log([f"{op} 失败：{msg}"])
        QtWidgets.QMessageBox.critical(
            self, f"{op}失败",
            msg + "\n\n写后读回比对不通过时请勿重启键盘，检查 SWD 接线后重试。")

    def _flash_finished(self) -> None:
        self._flash_set_busy(False)
        if self._flash_worker is not None:
            self._flash_worker.deleteLater()
            self._flash_worker = None
        self._refresh_flash_bar()

    # -- 蓝牙设备名称 -------------------------------------------------------
    def _on_ble_name_changed(self, text: str) -> None:
        """实时限长：截到「ANSI 编码后 ≤ 原厂字节数」的最长前缀。"""
        fit = fwmap.fit_ble_name(text)
        if fit != text:
            self.ble_name_edit.blockSignals(True)
            self.ble_name_edit.setText(fit)
            self.ble_name_edit.setCursorPosition(len(fit))
            self.ble_name_edit.blockSignals(False)
            text = fit
        if self.pm.profile is not None and self.pm.profile.ble_name != text:
            self.pm.profile.ble_name = text
            self.pm.mark_dirty()
        self._update_ble_name_count()

    def _sync_ble_name(self) -> None:
        """方案被替换/加载后，把 ble_name 回填到编辑框（不触发 dirty）。"""
        if self.pm.profile is None:
            return
        self.ble_name_edit.blockSignals(True)
        self.ble_name_edit.setText(self.pm.profile.ble_name)
        self.ble_name_edit.blockSignals(False)
        self._update_ble_name_count()

    def _update_ble_name_count(self) -> None:
        try:
            n = len(fwmap.encode_ble_name(self.ble_name_edit.text()))
        except fwmap.BleNameError as exc:
            self.ble_name_count.setText("⚠ 名称无效")
            self.ble_name_count.setStyleSheet("color:#dc2626;")
            self.ble_name_count.setToolTip(str(exc))
            return
        self.ble_name_count.setText(f"{n}/{fwmap.BLE_NAME_MAX_BYTES} 字节")
        self.ble_name_count.setStyleSheet("color:#64748b;")
        self.ble_name_count.setToolTip(
            "ANSI 编码后的字节数；上限 = 原厂名称的字节数")

    def _build_central(self) -> None:
        self.kb = KeyboardView(self)
        self.kb.key_activated.connect(self._on_key_activated)
        self.kb.clear_requested.connect(self._clear_key_settings)
        self.kb.quick_set.connect(self._on_quick_set)
        self.kb.mods_toggle.connect(self._on_mods_toggle)
        scroll = QtWidgets.QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.kb)
        self.setCentralWidget(scroll)

    def _build_status(self) -> None:
        self.status_bar = self.statusBar()
        self._st_board = QtWidgets.QLabel("")
        self._st_profile = QtWidgets.QLabel("")
        self._st_legend = QtWidgets.QLabel("蓝框 = 已改键　·　橙框 = 选中")
        self._st_legend.setStyleSheet("color:#94a3b8;")
        self.status_bar.addPermanentWidget(self._st_legend)
        self.status_bar.addPermanentWidget(self._st_profile)
        self.status_bar.addWidget(self._st_board)

    # -- 板 / 方案 ----------------------------------------------------------
    def _load_board(self, display: str) -> bool:
        entry = entry_for(display)
        if entry is None:
            QtWidgets.QMessageBox.critical(
                self, "加载盘体失败", f"未找到盘体：{display!r}")
            return False
        if entry.board is None:
            QtWidgets.QMessageBox.critical(
                self, "盘体 cfg 解析失败",
                f"{entry.filename} 不符合规范，无法解析：\n{entry.error}")
            return False
        board = entry.board
        # 只有「矩阵信息不合规」才拒绝加载显示；键宽等显示问题、多重
        # Fn/LCtrl 等定义错误都不拦，后者留到执行 MOD 前再校验。
        errs = board.load_errors()
        if errs:
            QtWidgets.QMessageBox.warning(
                self, "盘体矩阵信息不合规",
                f"{entry.filename} 的矩阵信息未通过加载检查，已拒绝加载：\n\n"
                + "\n".join("· " + i.message for i in errs)
                + "\n\n修正该 .cfg 后可用「文件 → 重新扫描盘体…」重试。")
            return False
        self._board = board
        # 加载成功后才记录全部问题（加载级 + MOD 前），避免加载失败时
        # 状态栏 / 生成前检查仍引用被拒绝的盘体。
        self._board_issues = board.issues()
        self._refresh_layout_combo(board.default_logical_layout)
        chosen = self.layout_combo.currentText() or board.default_logical_layout
        self._names = KeyNameTable(str(layout_path(chosen)))
        self.kb.set_board(board, self._names)
        self.kb.set_profile(self.pm.profile)
        self._current_display = display
        self._update_status()
        return True

    def _reload_boards(self) -> None:
        """重新扫描 boards/（用户新放入 cfg 后手动刷新）。"""
        reload_boards()
        cur = self.board_combo.currentText()
        self.board_combo.blockSignals(True)
        self.board_combo.clear()
        self.board_combo.addItems(display_names())
        if cur in display_names():
            self.board_combo.setCurrentText(cur)
        else:
            self.board_combo.setCurrentText(default_display())
        self.board_combo.blockSignals(False)
        QtWidgets.QMessageBox.information(
            self, "重新扫描盘体",
            f"共发现 {len(display_names())} 个 cfg：\n\n"
            + "\n".join("· " + n for n in display_names()))

    # -- 盘体合规 -----------------------------------------------------------
    def _board_error_texts(self) -> List[str]:
        """**执行 MOD 前**的阻断项（加载级 + 定义错误），生成补丁时调用。"""
        return [i.message for i in self._board_issues if i.level == "error"]

    def _board_constraint_summary(self) -> str:
        """状态栏一行摘要：GPIO 构成 + 加载级合规 + MOD 前检查。"""
        if self._board is None:
            return ""
        gpio = self._board.gpio_keys()
        if gpio:
            names = "/".join(f"0x{c.key_id:02X}" for c in gpio)
            form = f"GPIO：[{names}]"
        else:
            form = "GPIO：0 个"
        n_load = len(self._board.load_errors())
        tag = "合规：通过" if not n_load else f"合规：不符 {n_load} 项"
        n_mod = len(self._board.mod_errors())
        mod = ("MOD 前：通过" if not n_mod
               else f"MOD 前：不符 {n_mod} 项（生成时阻断）")
        return f"{form}　{tag}　{mod}"

    def _show_board_issues(self) -> None:
        """「盘体合规检查」：分两级列出问题（加载级 / MOD 前 / 提示）。"""
        if self._board is None:
            return
        load_errs = self._board.load_errors()
        mod_errs = [i for i in self._board.mod_issues() if i.level == "error"]
        warns = [i for i in self._board_issues if i.level == "warning"]
        if not self._board_issues:
            QtWidgets.QMessageBox.information(
                self, "盘体合规检查",
                f"盘体 {self._board.board_name} 两级检查均通过：\n\n"
                f"· 加载级：三网格逐位对齐；key_address 均在 16×8 内且不重复\n"
                f"· MOD 前：GPIO(0xFF) 键只允许 Fn(0xAF)/LCtrl(0xE0)，"
                f"至多 2 个，Fn 全盘唯一\n"
                f"· 当前 GPIO 键：{len(self._board.gpio_keys())} 个\n\n"
                f"键宽等显示问题不参与判定。")
            return
        parts = [f"盘体：{self._board.board_name}", ""]
        if load_errs:
            parts.append("【加载级】矩阵信息不合规 —— 该 cfg 不会被加载显示：")
            parts += ["· " + i.message for i in load_errs]
            parts.append("")
        if mod_errs:
            parts.append("【MOD 前】定义错误 —— 不影响加载显示，"
                         "但会阻止生成补丁固件：")
            parts += ["· " + i.message for i in mod_errs]
            parts.append("")
        if warns:
            parts.append("【提示】不影响加载与生成：")
            parts += ["· " + i.message for i in warns]
        QtWidgets.QMessageBox.information(self, "盘体合规检查", "\n".join(parts))

    def _refresh_layout_combo(self, default_name: str) -> None:
        """按可用逻辑布局填充下拉，并尽量选中盘体默认布局。"""
        names = available_layouts()
        self.layout_combo.blockSignals(True)
        self.layout_combo.clear()
        self.layout_combo.addItems(names)
        if default_name in names:
            self.layout_combo.setCurrentText(default_name)
        elif names:
            self.layout_combo.setCurrentIndex(0)
        self.layout_combo.blockSignals(False)

    def _on_layout_changed(self, name: str) -> None:
        """切换键名表（logical_layouts），重建键盘渲染。"""
        if not name or self._board is None:
            return
        try:
            names = KeyNameTable(str(layout_path(name)))
        except OSError:
            return
        self._names = names
        self.kb.set_board(self._board, names)
        self.kb.set_profile(self.pm.profile)
        self._update_status()

    def _on_board_changed(self, display: str) -> None:
        if self.pm.dirty:
            ans = QtWidgets.QMessageBox.question(
                self, "切换盘体",
                "当前方案有未保存修改，切换盘体会新建空白方案。继续？",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if ans != QtWidgets.QMessageBox.Yes:
                self.board_combo.blockSignals(True)
                self.board_combo.setCurrentText(self._current_display)
                self.board_combo.blockSignals(False)
                return
        if self._load_board(display):
            self.pm.new(file_for(display), name="未命名方案")
        else:
            # 加载被拒：下拉回退到当前盘体，避免界面与实际状态不一致
            self.board_combo.blockSignals(True)
            self.board_combo.setCurrentText(self._current_display)
            self.board_combo.blockSignals(False)

    def _new_profile(self) -> None:
        if self.pm.dirty and self.pm.profile is not None:
            ans = QtWidgets.QMessageBox.question(
                self, "新建方案",
                "当前方案有未保存修改，新建将丢弃。继续？",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if ans != QtWidgets.QMessageBox.Yes:
                return
        board_ref = file_for(self._current_display)
        self.pm.new(board_ref, name="未命名方案")

    def _open_profile(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "打开方案", str(PROFILES_DIR),
            "方案 JSON (*.json);;所有文件 (*)",
        )
        if not path:
            return
        if self.pm.dirty:
            ans = QtWidgets.QMessageBox.question(
                self, "打开方案",
                "当前方案有未保存修改，打开将丢弃。继续？",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            )
            if ans != QtWidgets.QMessageBox.Yes:
                return
        self.pm.load(path)

    def _save_profile(self) -> None:
        if self.pm.save():
            self._update_status()
            QtWidgets.QMessageBox.information(self, "已保存", f"方案已保存到：\n{self.pm.path}")

    def _save_as_profile(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "另存为", str(PROFILES_DIR),
            "方案 JSON (*.json);;所有文件 (*)",
        )
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        if self.pm.save(path):
            self._update_status()
            QtWidgets.QMessageBox.information(self, "已保存", f"方案已保存到：\n{path}")

    # -- 信号处理 -----------------------------------------------------------
    def _on_profile_changed(self) -> None:
        # Fn / GPIO LCtrl 由各键 layer0 生效 key_id 决定；方案只用 key_address，
        # 没有 key_id 引用迁移，也没有 Fn 来源对话框。
        # 方案被替换/加载：若 board_ref 与当前板不一致则切换板
        if self.pm.profile is not None:
            ref = self.pm.profile.board_ref
            target = display_for_file(ref)   # 文件名 → 显示名（数据驱动反查）
            if target is not None and target != getattr(self, "_current_display", None):
                self.board_combo.blockSignals(True)
                self.board_combo.setCurrentText(target)
                self.board_combo.blockSignals(False)
                self._load_board(target)
        self._sync_ble_name()
        self.kb.set_profile(self.pm.profile)
        self._update_status()
        if hasattr(self, "flash_status"):
            self._refresh_flash_bar()

    # -- 报告展示 -----------------------------------------------------------
    def _show_patch_done_dialog(self, dst, result, paths: Optional[LogPaths]) -> None:
        summary = (
            f"门 D/E/F（BLE + 2.4G 双侧）· SHA256 {result.sha256}\n"
            f"总差分 {result.diff_count} B · 静态校验通过"
        )
        if paths is not None:
            text = (
                f"已写出补丁固件：\n{dst}\n\n"
                f"{summary}\n\n"
                f"完整报告已写入输出日志：\n{paths.output_log}\n"
                f"（本次记录：{paths.run_path.name}）"
            )
        else:
            text = (f"已写出补丁固件：\n{dst}\n\n{summary}\n\n"
                    "（日志写入失败，完整报告未保存）")
        box = QtWidgets.QMessageBox(self)
        box.setWindowTitle("已生成")
        box.setIcon(QtWidgets.QMessageBox.Information)
        box.setText(text)
        open_log_btn = open_dir_btn = None
        if paths is not None:
            open_log_btn = box.addButton("打开输出日志", QtWidgets.QMessageBox.ActionRole)
            open_dir_btn = box.addButton("打开日志目录", QtWidgets.QMessageBox.ActionRole)
        box.addButton(QtWidgets.QMessageBox.Ok)
        box.exec()
        clicked = box.clickedButton()
        if paths is not None and clicked is open_log_btn:
            self._open_path(paths.output_log)
        elif paths is not None and clicked is open_dir_btn:
            self._open_path(paths.output_log.parent)

    def _open_hid_monitor(self) -> None:
        """打开（或激活）非模态 HID CODE 实时监控窗口。"""
        if self._hid_monitor is None:
            from app.hid_monitor_dialog import HidMonitorDialog
            self._hid_monitor = HidMonitorDialog(self, names=self._names)
        self._hid_monitor.show()
        self._hid_monitor.raise_()
        self._hid_monitor.activateWindow()

    def _open_output_log(self) -> None:
        p = latest_output_log()
        if p is None:
            QtWidgets.QMessageBox.information(
                self, "输出日志",
                "尚无输出日志（先执行一次「生成补丁固件…」）。")
            return
        self._open_path(p)

    def _open_log_dir(self) -> None:
        self._open_path(default_log_dir())

    def _open_path(self, path: Path) -> None:
        url = QtCore.QUrl.fromLocalFile(str(path))
        if not QtGui.QDesktopServices.openUrl(url):
            QtWidgets.QMessageBox.warning(self, "无法打开", f"无法打开：\n{path}")

    def _on_key_activated(self, cell: KeyCell) -> None:
        """双击键帽 → 弹出按键设置对话框。"""
        if self.pm.profile is None or self._names is None:
            return
        dlg = KeySettingsDialog(cell, self.pm.profile, self._names, self,
                                board=self._board)
        res = dlg.exec()
        self.kb.select_cell(cell)
        self.kb.refresh()
        if res == QtWidgets.QDialog.Accepted and getattr(dlg, "modified", False):
            self.pm.mark_dirty()
        self._update_status()

    def _clear_key_settings(self, cell: KeyCell) -> None:
        """右键「清空按键设置」：移除该键的 layer0 / fn_hotkey 自定义。"""
        if self.pm.profile is None:
            return
        ref = key_ref(cell)
        self.pm.profile.remap.layer0.pop(ref, None)
        self.pm.profile.remap.fn_hotkey.pop(ref, None)
        self.pm.mark_dirty()
        self.kb.refresh()
        self._update_status()

    def _on_quick_set(self, cell: KeyCell, layer: str, code: str) -> None:
        """右键 16×16 矩阵：把点选的可写入键码写入该键的指定层。

        与设置对话框共用同一份 Profile 数据；第二层保留已有修饰键，
        仅替换目标键码。菜单已按固件 1 字节槽过滤，这里再做一次防御。
        4 位码只允许是原厂 F1–F12 媒体槽码（`0x00F0–0x00FB`）；
        第一层与第二层都支持。第二层不再有「类型」选项：媒体槽码自动按
        媒体处理并忽略修饰键，普通键码按热键处理。
        """
        if self.pm.profile is None or self._names is None:
            return
        from core.key_names import is_supported_code

        from core import fn_media
        from core.layout import _fn_layer_forbidden

        body = str(code)
        # 2026-12-01 21:xx：媒体槽改单字节 0xF0–0xFB（2 位）。一律用
        # parse_media_target 判定，2 位里只有 0xF0–0xFB 命中媒体。
        slot = fn_media.parse_media_target(code)
        is_media = slot is not None
        ref = key_ref(cell)
        rm = self.pm.profile.remap

        if cell.is_gpio:
            return  # GPIO 键固定为 Fn，暂不允许改键（含快速设定）

        if layer == "layer0":
            if not is_media:
                try:
                    kid = int(body, 16)
                except ValueError:
                    return
                if not is_supported_code(kid, self._names, allow_fn=True):
                    return
            # 点选原定义码 = 恢复不变，不留下「设定 == 原定义」的伪改键条目
            if same_as_default(cell, code):
                rm.layer0.pop(ref, None)
            else:
                rm.layer0[ref] = code
        elif layer == "fn_layer":
            if _fn_layer_forbidden(cell, self.pm.profile):
                return                  # 此类键不支持自定义第二层
            existing = rm.fn_hotkey.get(ref)
            mods = list(existing.mods) if existing is not None else []
            if is_media:
                mods = []               # 媒体目标忽略修饰键
            rm.fn_hotkey[ref] = FnHotkey(mods=mods, target=code)
        else:
            return
        self.pm.mark_dirty()
        self.kb.select_cell(cell)
        self.kb.refresh()
        self._update_status()

    def _on_mods_toggle(self, cell: KeyCell, name: str) -> None:
        """第四行修饰块单击：切换该键第二层目标的修饰键开关。

        - 仅对已定义第二层的键有效（未定义时无条目，直接忽略）；
        - 媒体目标按规则忽略修饰键，点击无效（保持与设置对话框一致）；
        - 顺序固定为 Win/Ctrl/Alt/Shift，便于与固件位图一致。
        """
        if self.pm.profile is None:
            return
        from core import fn_media

        ref = key_ref(cell)
        rm = self.pm.profile.remap
        entry = rm.fn_hotkey.get(ref)
        if entry is None:
            return
        if fn_media.parse_media_target(entry.target) is not None:
            return
        order = ("Win", "Ctrl", "Alt", "Shift")
        mods = [m for m in order if m in entry.mods]
        if name in mods:
            mods.remove(name)
        else:
            mods = [m for m in order if m in (mods + [name])]
        rm.fn_hotkey[ref] = FnHotkey(mods=mods, target=entry.target)
        self.pm.mark_dirty()
        self.kb.select_cell(cell)
        self.kb.refresh()
        self._update_status()

    def _reset_profile(self) -> None:
        """顶部「重置」：清空全部改键并把蓝牙名称恢复为原厂值。"""
        if self.pm.profile is None:
            return
        ans = QtWidgets.QMessageBox.question(
            self, "重置",
            "将清空当前方案的全部改键，并把蓝牙名称恢复为原厂默认值。继续？",
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
        )
        if ans != QtWidgets.QMessageBox.Yes:
            return
        self.pm.profile.remap.layer0.clear()
        self.pm.profile.remap.fn_hotkey.clear()
        self.pm.profile.ble_name = fwmap.DEFAULT_BLE_NAME
        self._sync_ble_name()
        self.pm.mark_dirty()
        self.kb.refresh()
        self._update_status()

    def _on_error(self, msg: str) -> None:
        QtWidgets.QMessageBox.warning(self, "方案错误", msg)

    # -- 状态栏 -------------------------------------------------------------
    def _update_status(self) -> None:
        if self._board is not None:
            lay = (self.layout_combo.currentText()
                   if getattr(self, "layout_combo", None) is not None
                   else self._board.default_logical_layout)
            self._st_board.setText(f"盘体：{self._board.board_name}"
                                   f"　布局：{lay}"
                                   f"　{self._board_constraint_summary()}")
        dirty = "*" if self.pm.dirty else ""
        self._st_profile.setText(f"方案：{self.pm.name}{dirty}")
