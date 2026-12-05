"""HID CODE 实时监控对话框 —— 实时显示键盘上报的 HID Usage ID。

用途：验证改键固件实际按键行为（layer0 / Fn 层 / mods 组合键）是否与方案一致。

实现要点：

* 用 Windows **Raw Input**（``RIDEV_INPUTSINK`` + ``QAbstractNativeEventFilter``）
  注册 Keyboard(0x01/0x06) 与 Consumer Control(0x0C/0x01) 两条 TLC：
  键盘事件由 :mod:`core.hid_codes` 把 scan code 反查成 HID CODE，
  Consumer 的原始报告解成 16 位用法（``0x00E2`` 静音等）；
  系统独占 HID 键盘，普通进程读不到 USB 原始包，这是零依赖的可靠路径；
* 对话框**非模态**，可边按键边看主窗口的键位定义；
* 底部按当前按住的键组装 8 字节 Boot 报告，可直接与固件
  ``0x2000158C`` 报告缓冲对照；
* 构造时**不注册**设备，只有点「开始监听」才注册；关闭时自动注销，
  因而无硬件 / offscreen 环境下也能构造、注入演示事件、跑单测。
"""

from __future__ import annotations

import csv
from typing import Optional

from PySide6 import QtCore, QtGui, QtWidgets

from core import hid_codes, hid_rawinput

COLUMNS = ("#", "时间", "设备", "方向", "Scan", "前缀", "HID CODE", "名称",
           "VK", "Flags", "原始报告")
MAX_ROWS = 2000


class _RawInputFilter(QtCore.QAbstractNativeEventFilter):
    """把 WM_INPUT 交给对话框；始终返回 False 让 Qt 继续正常分发消息。"""

    def __init__(self, dialog: "HidMonitorDialog"):
        super().__init__()
        self._dlg = dialog

    def nativeEventFilter(self, eventType, message) -> bool:  # noqa: N802 - Qt 命名
        # 注意：PySide6 在 Windows 上给 eventType 传的是 QByteArray
        # （b"windows_generic_MSG"），并非 bytes/str —— 早期版本按
        # isinstance(eventType, bytes) 判断会把所有 WM_INPUT 全部漏掉。
        # 因此这里不依赖 eventType 类型：Windows 下 message 一律是 MSG*，
        # 解析后再按 message id 过滤即可（native_message 内部已做平台保护）。
        try:
            if hid_rawinput.IS_WINDOWS:
                msg = hid_rawinput.native_message(message)
                if msg is not None and msg.message == hid_rawinput.WM_INPUT:
                    raw = self._dlg._reader.read(msg.lParam)
                    if raw:
                        self._dlg._on_raw(raw)
        except Exception as exc:  # noqa: BLE001 - 不能让异常打断 Qt 事件循环
            self._dlg._set_status(f"解析 Raw Input 事件出错：{exc}")
        return False


class HidMonitorDialog(QtWidgets.QDialog):
    """实时 HID CODE 监视器。"""

    def __init__(self, parent: Optional[QtWidgets.QWidget] = None, names=None):
        super().__init__(parent)
        self.setWindowTitle("HID CODE 实时监控")
        self.resize(1000, 620)
        self.setAttribute(QtCore.Qt.WA_DeleteOnClose, False)

        self._names = names                 # core.key_names.KeyNameTable | None
        self._reader = hid_rawinput.RawInputReader()
        self._filter: Optional[_RawInputFilter] = None
        self._running = False
        self._held: set[int] = set()        # 当前按住的键盘页 HID Usage
        self._held_consumer: set[int] = set()   # 当前按住的 Consumer 用法（不进 Boot 报告）
        self._consumer_layout: Optional[str] = None  # 上次有效的报告布局（松开时沿用）
        self._seq = 0                      # 累计事件序号

        self._build_ui()
        if not hid_rawinput.IS_WINDOWS:
            self._set_status("当前平台不是 Windows：无法监听真实设备，可用「注入演示」查看界面效果。")

    # -- UI -----------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)

        ctrl = QtWidgets.QGroupBox("监听控制")
        lay = QtWidgets.QVBoxLayout(ctrl)

        row1 = QtWidgets.QHBoxLayout()
        row1.addWidget(QtWidgets.QLabel("设备："))
        self.device_combo = QtWidgets.QComboBox()
        self.device_combo.addItem("全部键盘", "")
        self.device_combo.setSizeAdjustPolicy(
            QtWidgets.QComboBox.AdjustToContents)
        row1.addWidget(self.device_combo, 1)

        self.btn_start = QtWidgets.QPushButton("开始监听")
        self.btn_start.clicked.connect(self.start)
        self.btn_stop = QtWidgets.QPushButton("停止")
        self.btn_stop.clicked.connect(self.stop)
        self.btn_clear = QtWidgets.QPushButton("清空")
        self.btn_clear.clicked.connect(self.clear_all)
        self.btn_demo = QtWidgets.QPushButton("注入演示")
        self.btn_demo.clicked.connect(self.inject_demo)
        self.btn_export = QtWidgets.QPushButton("导出 CSV…")
        self.btn_export.clicked.connect(self._pick_export)
        self.btn_copy = QtWidgets.QPushButton("复制全部")
        self.btn_copy.clicked.connect(self.copy_all)
        for b in (self.btn_start, self.btn_stop, self.btn_clear,
                  self.btn_demo, self.btn_export, self.btn_copy):
            row1.addWidget(b)
        lay.addLayout(row1)

        row2 = QtWidgets.QHBoxLayout()
        self.only_down = QtWidgets.QCheckBox("仅显示按下（释放仍更新状态）")
        self.auto_scroll = QtWidgets.QCheckBox("自动滚动")
        self.auto_scroll.setChecked(True)
        row2.addWidget(self.only_down)
        row2.addWidget(self.auto_scroll)
        row2.addStretch(1)
        self.count_label = QtWidgets.QLabel("事件 0 条")
        row2.addWidget(self.count_label)
        lay.addLayout(row2)
        outer.addWidget(ctrl)

        self.table = QtWidgets.QTableWidget(0, len(COLUMNS), self)
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        hh = self.table.horizontalHeader()
        hh.setStretchLastSection(True)
        for c, w in enumerate((60, 100, 170, 70, 65, 55, 95, 150, 65, 65, 160)):
            self.table.setColumnWidth(c, w)
        outer.addWidget(self.table, 1)

        report_box = QtWidgets.QGroupBox(
            "当前按下的键 → 标准 8 字节 Boot 报告（对照固件 0x2000158C）")
        grid = QtWidgets.QGridLayout(report_box)
        grid.addWidget(QtWidgets.QLabel("当前按下："), 0, 0)
        self.held_label = QtWidgets.QLabel("（无）")
        self.held_label.setWordWrap(True)
        grid.addWidget(self.held_label, 0, 1)
        grid.addWidget(QtWidgets.QLabel("修饰位 report[0]："), 1, 0)
        self.mod_label = QtWidgets.QLabel("0x00")
        grid.addWidget(self.mod_label, 1, 1)
        grid.addWidget(QtWidgets.QLabel("Boot 报告："), 2, 0)
        self.report_label = QtWidgets.QLabel("00 00 00 00 00 00 00 00")
        mono = QtGui.QFont("Consolas", 10)
        self.report_label.setFont(mono)
        grid.addWidget(self.report_label, 2, 1)
        outer.addWidget(report_box)

        self.status_label = QtWidgets.QLabel("未监听")
        self.status_label.setWordWrap(True)
        outer.addWidget(self.status_label)
        self._sync_buttons()
        self._refresh_held()

    # -- 状态 / 按钮 ---------------------------------------------------------
    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _sync_buttons(self) -> None:
        self.btn_start.setEnabled(not self._running)
        self.btn_stop.setEnabled(self._running)

    def _name_fn(self, hid: Optional[int]) -> str:
        if hid is None:
            return "未知 HID"
        if self._names is not None and self._names.has_name(hid):
            return self._names.name(hid)
        return hid_codes.default_name(hid)

    # -- 监听生命周期 ---------------------------------------------------------
    def start(self) -> bool:
        """注册 Raw Input 并开始监听；失败时只提示、不抛异常。"""
        if self._running:
            return True
        try:
            self._reader.register(int(self.winId()))
        except hid_rawinput.RawInputError as exc:
            # 不弹模态框：无窗口 / 远程环境下会卡住整个事件循环；
            # 状态栏足够说明原因，且「注入演示」仍可验收界面。
            self.status_label.setStyleSheet("color: #b91c1c;")
            self._set_status(f"无法开始监听：{exc}")
            return False
        self.status_label.setStyleSheet("")
        self._filter = _RawInputFilter(self)
        app = QtCore.QCoreApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self._filter)
        self._running = True
        self._sync_buttons()
        if self._reader.consumer_enabled:
            self._set_status(
                "● 正在监听（Keyboard + Consumer Control 两条 HID 通道）｜"
                "标准键显示 HID CODE，多媒体键显示 0x00E2 等 16 位用法；"
                "厂商码与亮度不走 HID，仍不可见。")
        else:
            self._set_status(
                "● 正在监听（仅 Keyboard；系统未接受 Consumer TLC）｜"
                "多媒体键可能仍看不到，详见 docs/HID_SUPPORT.md §6。")
        return True

    def stop(self) -> None:
        if not self._running:
            return
        app = QtCore.QCoreApplication.instance()
        if app is not None and self._filter is not None:
            app.removeNativeEventFilter(self._filter)
        self._filter = None
        self._reader.unregister()
        self._running = False
        self._sync_buttons()
        self._set_status("已停止监听。")

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.stop()
        super().closeEvent(event)

    # -- 事件处理 -------------------------------------------------------------
    def _on_raw(self, raw: dict) -> None:
        """来自 native filter 的一条原始事件（主线程）。"""
        if raw.get("kind") == "hid":
            self._on_consumer_raw(raw)
            return
        evt = hid_codes.parse_raw_keyboard(raw, self._name_fn)
        self._remember_device(evt.device)
        selected = self.device_combo.currentData()
        if selected and evt.device != selected:
            return
        self._update_held(evt)
        if self.only_down.isChecked() and evt.direction == "UP":
            return
        self._append(evt)

    def _on_consumer_raw(self, raw: dict) -> None:
        """Consumer Control TLC 的原始报告：解 16 位 usage 并逐条显示。

        Consumer 用法**不进** ``_held``（Boot 报告的 6-key 数组），否则
        ``0x00E2`` 静音会被误当成 ``0xE2`` 左 Alt 的修饰位。
        """
        device = str(raw.get("device", "?"))
        self._remember_device(device)
        selected = self.device_combo.currentData()
        if selected and device != selected:
            return
        events, self._held_consumer = hid_codes.consumer_events_from_raw(
            raw, self._held_consumer, hint_layout=self._consumer_layout)
        if events:
            self._consumer_layout = events[-1].layout
        for evt in events:
            if self.only_down.isChecked() and evt.direction != "DOWN":
                continue
            self._append(evt)

    def _remember_device(self, device: str) -> None:
        if not device or device == "?":
            return
        for i in range(1, self.device_combo.count()):
            if self.device_combo.itemData(i) == device:
                return
        self.device_combo.addItem(device, device)

    def feed_event(self, evt) -> None:
        """外部注入一条事件（演示 / 单测用），忽略设备与显示过滤。"""
        if isinstance(evt, hid_codes.ConsumerEvent):
            self._append(evt)      # 不进 Boot 报告状态
            return
        self._update_held(evt)
        self._append(evt)

    def _update_held(self, evt: hid_codes.HidEvent) -> None:
        if evt.hid is None:
            return                      # 未知 scan 不进报告
        if evt.direction == "DOWN":
            self._held.add(evt.hid)
        else:
            self._held.discard(evt.hid)
        self._refresh_held()

    def _refresh_held(self) -> None:
        keys = sorted(self._held)
        self.held_label.setText(
            "、".join(f"{self._name_fn(k)} ({k:02X})" for k in keys) or "（无）")
        mods = 0
        for k in keys:
            mods |= hid_codes.modifier_bit(k)
        self.mod_label.setText(f"0x{mods:02X}")
        report, rollover = hid_codes.build_boot_report(self._held)
        text = " ".join(f"{b:02X}" for b in report)
        if rollover:
            text += "   ⚠ >6 键：ErrorRollOver"
        self.report_label.setText(text)

    def _append(self, evt: hid_codes.HidEvent) -> None:
        self._seq += 1
        r = self.table.rowCount()
        self.table.insertRow(r)
        values = (str(self._seq), *evt.as_row())
        for c, text in enumerate(values):
            item = QtWidgets.QTableWidgetItem(text)
            if c == 6:  # HID CODE 列强调
                item.setForeground(QtGui.QColor(
                    "#c2410c" if evt.direction == "DOWN" else "#64748b"))
                f = item.font()
                f.setBold(True)
                item.setFont(f)
            self.table.setItem(r, c, item)
        if self.table.rowCount() > MAX_ROWS:
            self.table.removeRow(0)
        self.count_label.setText(f"事件 {self._seq} 条（显示 {self.table.rowCount()} 行）")
        if self.auto_scroll.isChecked():
            self.table.scrollToBottom()

    # -- 数据操作 -------------------------------------------------------------
    def clear_all(self) -> None:
        self.table.setRowCount(0)
        self._seq = 0
        self._held.clear()
        self._held_consumer.clear()
        self._consumer_layout = None
        self._refresh_held()
        self.count_label.setText("事件 0 条")
        self._set_status("已清空。")

    def _table_text(self, sep: str = "\t") -> str:
        lines = [sep.join(COLUMNS)]
        for r in range(self.table.rowCount()):
            cells = []
            for c in range(len(COLUMNS)):
                it = self.table.item(r, c)
                cells.append(it.text() if it is not None else "")
            lines.append(sep.join(cells))
        return "\n".join(lines)

    def copy_all(self) -> None:
        text = self._table_text("\t")
        app = QtWidgets.QApplication.instance()
        if app is not None and app.clipboard() is not None:
            app.clipboard().setText(text)
            self._set_status(f"已复制 {self.table.rowCount()} 行到剪贴板。")
        else:
            self._set_status("剪贴板不可用，请改用「导出 CSV…」。")

    def export_csv(self, path: str) -> int:
        """把当前表格导出成 CSV，返回导出的行数。"""
        rows = []
        for r in range(self.table.rowCount()):
            cells = []
            for c in range(len(COLUMNS)):
                it = self.table.item(r, c)
                cells.append(it.text() if it is not None else "")
            rows.append(cells)
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(COLUMNS)
            writer.writerows(rows)
        self._set_status(f"已导出 {len(rows)} 行到 {path}")
        return len(rows)

    def _pick_export(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "导出 HID 事件", "hid_codes.csv", "CSV 文件 (*.csv)")
        if path:
            try:
                self.export_csv(path)
            except OSError as exc:
                QtWidgets.QMessageBox.critical(self, "导出失败", str(exc))

    # -- 无硬件演示 -----------------------------------------------------------
    def inject_demo(self) -> None:
        """注入一组示例事件，便于无键盘 / 无 Windows 环境验收界面。"""
        raws = [
            (0x1D, 0x00, 0x11),  # LCtrl  down -> 0xE0
            (0x1E, 0x00, 0x41),  # A      down -> 0x04
            (0x1E, 0x01, 0x41),  # A      up
            (0x1D, 0x01, 0x11),  # LCtrl  up
            (0x3B, 0x00, 0x70),  # F1     down -> 0x3A
            (0x3B, 0x01, 0x70),  # F1     up
            (0x1D, 0x02, 0x11),  # RCtrl  down (E0 前缀) -> 0xE4
            (0x1D, 0x03, 0x11),  # RCtrl  up
            (0xFF, 0x00, 0x00),  # 未知 scan
        ]
        for scan, flags, vk in raws:
            evt = hid_codes.parse_raw_keyboard(
                {"make_code": scan, "flags": flags, "vkey": vk,
                 "device": "DEMO"}, self._name_fn)
            self.feed_event(evt)
        consumer_demo = {
            "kind": "hid", "device": "DEMO", "usage_page": 0x0C,
            "reports": [b"\xE2\x00\x00\x00", b"\x00\x00\x00\x00"],
        }
        evts, self._held_consumer = hid_codes.consumer_events_from_raw(
            consumer_demo, self._held_consumer)
        for evt in evts:
            self.feed_event(evt)
        self._set_status(
            "已注入演示事件（LCtrl+A、F1、E0 右 Ctrl、未知 scan，"
            "以及 Consumer 静音 0x00E2 的按下/松开）。"
            "接上键盘后点「开始监听」即可看真实上报。")
