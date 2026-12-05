"""Windows Raw Input 键盘 / Consumer 事件捕获 —— 仅用 ctypes 调 user32，零第三方依赖。

为什么用 Raw Input：Windows 的 HID 键盘由系统驱动独占打开，普通进程无法
用 hidapi/HidD_* 直接读原始 report；Raw Input 能在消息层拿到每个输入事件
（含设备句柄），再由 :mod:`core.hid_codes` 反查成 HID CODE / Consumer 用法。

注册两条 TLC（见 ``docs/HID_SUPPORT.md`` §6）：

* ``(0x01, 0x06)`` Generic Desktop / Keyboard → ``RIM_TYPEKEYBOARD``，
  给的是 PS/2 Set 1 scan code，可还原成键盘页 0x07 的 HID Usage ID；
* ``(0x0C, 0x01)`` Consumer / Consumer Control → ``RIM_TYPEHID``，
  给的是**整份原始报告**，承载 16 位 Consumer 用法（静音 / 音量 / 播放…）。

原厂多媒体键并不走键盘页（固件 @0x44550 把 ``0xA0–0xB4`` 的 16 位用法
写进独立报告字段），只注册键盘 TLC 会完全看不到它们。厂商私有码与亮度
ACPI 通道不在 Raw Input 能力范围内，属已知边界。

非 Windows 平台可以安全 import，所有调用都会返回明确失败而不崩溃，便于
纯逻辑单测与跨平台开发。
"""

from __future__ import annotations

import ctypes
import os
import re
import struct
from typing import Dict, Optional

IS_WINDOWS = (os.name == "nt" and hasattr(ctypes, "windll"))

WM_INPUT = 0x00FF
RID_INPUT = 0x10000003
RIDI_DEVICENAME = 0x20000007
RIDI_DEVICEINFO = 0x2000000B
RIDEV_INPUTSINK = 0x00000100
RIDEV_REMOVE = 0x00000001
RIM_TYPEKEYBOARD = 1
RIM_TYPEHID = 2
HID_USAGE_PAGE_GENERIC = 0x01
HID_USAGE_KEYBOARD = 0x06
HID_USAGE_PAGE_CONSUMER = 0x0C
HID_USAGE_CONSUMER_CONTROL = 0x01

# (Usage Page, Usage, 可读名)。顺序即注册顺序；同分时 16LE 布局优先。
REGISTERED_TLCS = (
    (HID_USAGE_PAGE_GENERIC, HID_USAGE_KEYBOARD, "Keyboard"),
    (HID_USAGE_PAGE_CONSUMER, HID_USAGE_CONSUMER_CONTROL, "Consumer Control"),
)


class RawInputError(RuntimeError):
    """注册 / 读取 Raw Input 失败。"""


# -- Windows 结构与 API 绑定（仅在 Windows 上定义） ---------------------------
if IS_WINDOWS:
    from ctypes import wintypes

    class RAWINPUTHEADER(ctypes.Structure):
        _fields_ = [
            ("dwType", wintypes.DWORD),
            ("dwSize", wintypes.DWORD),
            ("hDevice", wintypes.HANDLE),
            ("wParam", wintypes.WPARAM),
        ]

    class RAWKEYBOARD(ctypes.Structure):
        _fields_ = [
            ("MakeCode", wintypes.USHORT),
            ("Flags", wintypes.USHORT),
            ("Reserved", wintypes.USHORT),
            ("VKey", wintypes.USHORT),
            ("Message", wintypes.UINT),
            ("ExtraInformation", wintypes.ULONG),
        ]

    class RAWINPUT(ctypes.Structure):
        """键盘消息下的 RAWINPUT 布局（header + union.keyboard）。"""
        _fields_ = [
            ("header", RAWINPUTHEADER),
            ("keyboard", RAWKEYBOARD),
        ]

    class RAWINPUTDEVICE(ctypes.Structure):
        _fields_ = [
            ("usUsagePage", wintypes.USHORT),
            ("usUsage", wintypes.USHORT),
            ("dwFlags", wintypes.DWORD),
            ("hwndTarget", wintypes.HWND),
        ]

    _u32 = ctypes.windll.user32
    _u32.GetRawInputData.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT), wintypes.UINT,
    ]
    _u32.GetRawInputData.restype = wintypes.UINT
    _u32.GetRawInputDeviceInfoW.argtypes = [
        wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT),
    ]
    _u32.GetRawInputDeviceInfoW.restype = wintypes.UINT
    _u32.RegisterRawInputDevices.argtypes = [
        ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT,
    ]
    _u32.RegisterRawInputDevices.restype = wintypes.BOOL

    _HEADER_SIZE = ctypes.sizeof(RAWINPUTHEADER)
    _RAW_SIZE = ctypes.sizeof(RAWINPUT)
    _KB_SIZE = ctypes.sizeof(RAWKEYBOARD)


def parse_device_label(path: str) -> str:
    """从设备接口路径里提取 ``VID_xxxx:PID_xxxx`` 作为可读标签。

    典型路径：``\\\\?\\HID#VID_17EF&PID_60A6&MI_00#...#{GUID}``。
    提取不到时返回路径末段，仍可区分设备。
    """
    vid = re.search(r"VID_([0-9A-Fa-f]{4})", path or "")
    pid = re.search(r"PID_([0-9A-Fa-f]{4})", path or "")
    if vid and pid:
        return f"VID_{vid.group(1).upper()}:PID_{pid.group(1).upper()}"
    cleaned = (path or "").rstrip("\\").split("#")[-2:] if path else []
    return "/".join(cleaned) if cleaned else "未知设备"


def native_message(message) -> Optional[object]:
    """把 Qt nativeEventFilter 的 ``message`` 指针还原成 ``wintypes.MSG``。

    PySide6 在不同版本里可能给 int、``shiboken6.VoidPtr`` 或原生指针包装，
    这里逐一尝试；任何失败都返回 ``None``（不抛异常，避免打断 Qt 事件循环）。
    """
    if not IS_WINDOWS:
        return None
    try:
        addr = int(message)
    except Exception:  # noqa: BLE001 - 指针包装类型多样
        try:
            from shiboken6 import getCppPointer
            addr = int(getCppPointer(message)[0])
        except Exception:  # noqa: BLE001
            return None
    if not addr:
        return None
    try:
        return ctypes.cast(addr, ctypes.POINTER(wintypes.MSG)).contents  # type: ignore[name-defined]
    except Exception:  # noqa: BLE001
        return None


class RawInputReader:
    """注册 Keyboard + Consumer Raw Input，并把 ``WM_INPUT`` 解成事件字典。"""

    def __init__(self) -> None:
        self._registered = False
        self._consumer_enabled = True
        self._device_cache: Dict[int, str] = {}
        self._info_cache: Dict[int, tuple] = {}

    @property
    def registered(self) -> bool:
        return self._registered

    @property
    def consumer_enabled(self) -> bool:
        """Consumer TLC 是否注册成功（整体注册失败时会退回仅键盘）。"""
        return self._consumer_enabled

    def _devices(self, flags: int, hwnd, count: Optional[int] = None):
        n = count or len(REGISTERED_TLCS)
        arr = (RAWINPUTDEVICE * n)()  # type: ignore[name-defined]
        for i, (page, usage, _label) in enumerate(REGISTERED_TLCS[:n]):
            arr[i] = RAWINPUTDEVICE(page, usage, flags, hwnd)  # type: ignore[name-defined]
        return arr

    def register(self, hwnd: int) -> None:
        """注册 ``RIDEV_INPUTSINK`` 的 Keyboard + Consumer 两条 TLC。

        若系统不接受 Consumer TLC（老系统 / 权限限制），自动退回只注册键盘，
        并把 ``consumer_enabled`` 置 False，避免整个监控功能不可用。
        """
        if not IS_WINDOWS:
            raise RawInputError("HID CODE 实时监控仅支持 Windows（需 Raw Input API）")
        if not hwnd:
            raise RawInputError("窗口句柄无效，无法注册 Raw Input（无界面环境下请用「注入演示」）")
        target = ctypes.cast(hwnd, wintypes.HWND)  # type: ignore[name-defined]
        arr = self._devices(RIDEV_INPUTSINK, target)
        if _u32.RegisterRawInputDevices(  # type: ignore[name-defined]
                arr, len(arr), ctypes.sizeof(RAWINPUTDEVICE)):  # type: ignore[name-defined]
            self._consumer_enabled = True
        else:
            one = self._devices(RIDEV_INPUTSINK, target, 1)
            if not _u32.RegisterRawInputDevices(  # type: ignore[name-defined]
                    one, 1, ctypes.sizeof(RAWINPUTDEVICE)):  # type: ignore[name-defined]
                err = ctypes.windll.kernel32.GetLastError()
                raise RawInputError(
                    f"RegisterRawInputDevices 失败（错误码 {err}）")
            self._consumer_enabled = False
        self._registered = True

    def unregister(self) -> None:
        if not IS_WINDOWS or not self._registered:
            return
        n = len(REGISTERED_TLCS) if self._consumer_enabled else 1
        arr = self._devices(RIDEV_REMOVE, None, n)
        _u32.RegisterRawInputDevices(  # type: ignore[name-defined]
            arr, n, ctypes.sizeof(RAWINPUTDEVICE))  # type: ignore[name-defined]
        self._registered = False

    def device_label(self, handle: int) -> str:
        """按设备句柄查设备名并解析成 VID/PID 标签（带缓存）。"""
        if not IS_WINDOWS or not handle:
            return "?"
        key = int(handle)
        if key in self._device_cache:
            return self._device_cache[key]
        size = wintypes.UINT(0)  # type: ignore[name-defined]
        _u32.GetRawInputDeviceInfoW(  # type: ignore[name-defined]
            ctypes.cast(key, wintypes.HANDLE), RIDI_DEVICENAME,  # type: ignore[name-defined]
            None, ctypes.byref(size))
        label = f"DEV_{key:X}"
        if size.value:
            buf = ctypes.create_unicode_buffer(size.value)
            got = _u32.GetRawInputDeviceInfoW(  # type: ignore[name-defined]
                ctypes.cast(key, wintypes.HANDLE), RIDI_DEVICENAME,  # type: ignore[name-defined]
                buf, ctypes.byref(size))
            if got:
                label = parse_device_label(buf.value)
        self._device_cache[key] = label
        return label

    def device_info(self, handle: int) -> tuple:
        """用 ``RIDI_DEVICEINFO`` 读 ``(usUsagePage, usUsage)``；失败返回 ``(0, 0)``。

        用于区分同一 ``RIM_TYPEHID`` 下 Consumer TLC 与厂商自定义 TLC。
        RID_DEVICE_INFO = cbSize/dwType(8B) + HID 结构(16B)，其中
        usUsagePage@20、usUsage@22。
        """
        if not IS_WINDOWS or not handle:
            return (0, 0)
        key = int(handle)
        if key in self._info_cache:
            return self._info_cache[key]
        buf = ctypes.create_string_buffer(64)
        size = wintypes.UINT(64)  # type: ignore[name-defined]
        got = _u32.GetRawInputDeviceInfoW(  # type: ignore[name-defined]
            ctypes.cast(key, wintypes.HANDLE), RIDI_DEVICEINFO,  # type: ignore[name-defined]
            buf, ctypes.byref(size))
        result = (0, 0)
        if got >= 24:
            try:
                dw_type = struct.unpack_from("<I", buf.raw, 4)[0]
                if dw_type == RIM_TYPEHID:
                    result = tuple(int(v) for v in struct.unpack_from("<HH", buf.raw, 20))
            except struct.error:
                result = (0, 0)
        self._info_cache[key] = result
        return result

    def read(self, lparam: int) -> Optional[dict]:
        """读取一条 WM_INPUT；未知类型 / 解析失败返回 ``None``。

        返回字典带 ``kind``：

        * ``"keyboard"``：``make_code/flags/vkey/message/device``（旧格式 + kind）
        * ``"hid"``：``reports``（每份原始报告 bytes）、``usage_page/usage``、
          ``size_hid/count``、``device``
        """
        if not IS_WINDOWS or not lparam:
            return None
        hraw = ctypes.c_void_p(int(lparam))
        size = wintypes.UINT(0)  # type: ignore[name-defined]
        ret = _u32.GetRawInputData(hraw, RID_INPUT, None,  # type: ignore[name-defined]
                                  ctypes.byref(size), _HEADER_SIZE)  # type: ignore[name-defined]
        # RIM_TYPEHID 的块可能比 RAWINPUT(header+keyboard) 短，门槛只要求
        # header + dwSizeHid/dwCount 这 8 字节存在。
        if ret == 0xFFFFFFFF or size.value < _HEADER_SIZE + 8:
            return None
        buf = ctypes.create_string_buffer(size.value)
        got = _u32.GetRawInputData(hraw, RID_INPUT, buf,  # type: ignore[name-defined]
                                   ctypes.byref(size), _HEADER_SIZE)  # type: ignore[name-defined]
        if got != size.value:
            return None
        blob = buf.raw
        try:
            hdr = RAWINPUTHEADER.from_buffer_copy(blob[:_HEADER_SIZE])  # type: ignore[name-defined]
        except (ValueError, struct.error):
            return None
        device = self.device_label(hdr.hDevice)
        info = self.device_info(hdr.hDevice) if hdr.dwType == RIM_TYPEHID else (0, 0)
        return decode_raw_input(blob, device, info)


def decode_raw_input(blob: bytes, device: str = "?",
                     page_usage: tuple = (0, 0)) -> Optional[dict]:
    """把一段完整 ``RAWINPUT`` 字节解成事件字典（纯函数，便于单测）。

    ``blob`` = RAWINPUTHEADER + (RAWKEYBOARD | RAWHID 的 dwSizeHid/dwCount
    /bRawData)。未知 ``dwType``、长度不足或字段异常时返回 ``None``。
    """
    if not IS_WINDOWS or not blob or len(blob) < _HEADER_SIZE + 8:  # type: ignore[name-defined]
        return None
    try:
        hdr = RAWINPUTHEADER.from_buffer_copy(blob[:_HEADER_SIZE])  # type: ignore[name-defined]
    except (ValueError, struct.error):
        return None

    if hdr.dwType == RIM_TYPEKEYBOARD:
        need = _HEADER_SIZE + _KB_SIZE  # type: ignore[name-defined]
        if len(blob) < need:
            return None
        kb = RAWKEYBOARD.from_buffer_copy(  # type: ignore[name-defined]
            blob[_HEADER_SIZE:need])
        return {
            "kind": "keyboard",
            "make_code": int(kb.MakeCode),
            "flags": int(kb.Flags),
            "vkey": int(kb.VKey),
            "message": int(kb.Message),
            "device": device,
        }

    if hdr.dwType == RIM_TYPEHID:
        try:
            size_hid, count = struct.unpack_from("<II", blob, _HEADER_SIZE)
        except struct.error:
            return None
        if not (0 < size_hid <= 4096) or not (0 < count <= 64):
            return None
        avail = len(blob) - _HEADER_SIZE - 8
        payload = blob[_HEADER_SIZE + 8: _HEADER_SIZE + 8 + min(size_hid * count, avail)]
        reports = [
            payload[i * size_hid:(i + 1) * size_hid]
            for i in range(count)
            if (i + 1) * size_hid <= len(payload)
        ]
        page, usage = page_usage
        return {
            "kind": "hid",
            "device": device,
            "usage_page": int(page),
            "usage": int(usage),
            "reports": reports,
            "size_hid": size_hid,
            "count": count,
        }
    return None
