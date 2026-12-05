"""M3：J-Link SWD 备份 / 刷写 / 读回校验（零外部依赖）。

设备：KC-1957（nRF52832_xxAA），主 Flash 512 KiB（0x00000..0x7FFFF）。

后端抽象（两者接口一致，便于替换与单测）：

* :class:`JLinkBackend`
    调用 SEGGER ``JLink.exe`` + 生成的 ``.jlink`` 命令脚本；
    用 ``savebin`` 备份/读回、``loadbin`` + ``verifybin`` 刷写、``r``/``g`` 复位运行。
    不依赖 pylink-square（本机未安装），也不需要 pip 装任何东西。
* :class:`SimulatedBackend`
    用一个本地文件模拟设备 Flash；仅供演示与单元测试，无需硬件。

安全闸门（全部在**写入任何字节之前**完成）：

1. 刷写前必须存在一份 **512 KiB 备份**；缺备份一律拒绝。
2. 待刷镜像必须 **512 KiB**，且向量表合理（初始 SP 落在 SRAM、Reset 向量为奇数且在 Flash 内）。
3. **设备独有区 ``0x78000..0x7AFFF``（12 KiB）默认从备份拼接**——目标机的校准/硬件
   独有数据永不被他机镜像覆盖；``0x7B000..EOF`` 属于镜像本体，随待刷固件写入。
4. 刷写后**读回逐字节比对**，不一致即报错（读回比对始终保留）。

回滚能力已整体删除：备份只用于混合设备独有区，不作为「一键回滚」入口。

本模块只做「文件 ↔ 设备 Flash」的搬运与校验，**不生成/分析补丁内容**；
镜像由 :mod:`core.fwmod` 生成。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# --------------------------------------------------------------------------- #
# 常量
# --------------------------------------------------------------------------- #

FLASH_BASE = 0x00000000
"""主 Flash 起始地址。"""

FLASH_SIZE = 0x80000
"""主 Flash 大小（512 KiB），KC-1957 全片覆盖。"""

PROTECTED_ADDR = 0x78000
"""设备独有区起点（含）。从此处开始到 :data:`DEVICE_DATA_END` 为校准/硬件独有数据。"""

DEVICE_DATA_END = 0x7B000
"""设备独有区终点（不含）。设备独有区为 ``0x78000..0x7AFFF``（12 KiB）；
``0x7B000..EOF`` 属于镜像本体，随待刷固件写入，不做本机拼接。"""

DEFAULT_DEVICE = "nRF52832_xxAA"
"""J-Link 设备名（nRF52832 / 64 KiB RAM / 512 KiB Flash 的那档）。"""

DEFAULT_SPEED_KHZ = 1000
"""SWD 时钟（kHz）。默认 1000：本机实测 4000 kHz 会 ``Failed to power up DAP``
（SWD 握手失败、连不上内核），1000 kHz 一次通过。需要更快可在界面上选，
连接失败会自动降速重试（见 :mod:`app.flash_ops`）。"""


class FlashError(RuntimeError):
    """备份 / 刷写 / 校验过程中的可读错误。"""


# --------------------------------------------------------------------------- #
# 工具函数
# --------------------------------------------------------------------------- #


def find_jlink() -> Path | None:
    """定位 ``JLink.exe``。

    优先级：环境变量 ``JLINK_EXE`` → ``C:\\Program Files\\SEGGER\\JLink*`` →
    ``C:\\Program Files (x86)\\SEGGER\\JLink*``（多版本取最新）。
    """
    env = os.environ.get("JLINK_EXE")
    if env and Path(env).is_file():
        return Path(env)
    candidates: list[Path] = []
    for root in (r"C:\Program Files\SEGGER", r"C:\Program Files (x86)\SEGGER"):
        base = Path(root)
        if not base.is_dir():
            continue
        for sub in base.glob("JLink*"):
            exe = sub / "JLink.exe"
            if exe.is_file():
                candidates.append(exe)
    if not candidates:
        return None
    # JLink_V796f 这类目录名按版本序排列，取最后一个即最新
    candidates.sort(key=lambda p: p.parent.name)
    return candidates[-1]


def validate_image(data: bytes, *, what: str = "镜像") -> None:
    """校验一份 512 KiB 固件镜像的大小与向量表。

    只做**结构性**检查（不比对哈希——主 Flash 含设备独有数据，跨设备哈希必然不同）：

    * 长度 = 512 KiB；
    * 初始 SP（``0x00``）落在 SRAM ``0x20000000..0x20040000`` 且 4 字节对齐；
    * Reset 向量（``0x04``）为奇数（Thumb 位）且 < 512 KiB。
    """
    if len(data) != FLASH_SIZE:
        raise FlashError(
            f"{what}大小不合法：{len(data)} 字节，应为 {FLASH_SIZE}（512 KiB）"
        )
    sp = int.from_bytes(data[0:4], "little")
    reset = int.from_bytes(data[4:8], "little")
    if not (0x20000000 <= sp <= 0x20040000) or (sp & 3) != 0:
        raise FlashError(f"{what}初始 SP 非法：0x{sp:08X}（应落在 SRAM 0x20000000..）")
    if reset & 1 == 0 or reset >= FLASH_SIZE:
        raise FlashError(
            f"{what}Reset 向量非法：0x{reset:08X}（应为奇数且 < 0x{FLASH_SIZE:X}）"
        )


# --------------------------------------------------------------------------- #
# 后端
# --------------------------------------------------------------------------- #


class SimulatedBackend:
    """以本地文件模拟设备 Flash（演示 / 单测用，无需硬件）。"""

    def __init__(self, device_file: str | Path):
        self.device_file = Path(device_file)
        if not self.device_file.is_file():
            raise FlashError(f"模拟设备文件不存在：{self.device_file}")
        size = self.device_file.stat().st_size
        if size != FLASH_SIZE:
            raise FlashError(
                f"模拟设备文件大小不合法：{size} 字节，应为 {FLASH_SIZE}（512 KiB）"
            )

    def describe(self) -> str:
        return f"Simulated({self.device_file})"

    # -- 接口 ---------------------------------------------------------------
    def read_flash(self, addr: int, size: int) -> bytes:
        data = self.device_file.read_bytes()
        return data[addr : addr + size]

    def read_ram(self, addr: int, size: int) -> bytes:
        """模拟后端没有真实 RAM；返回全 0（仅供接口一致 / 单测）。"""
        return bytes(size)

    def write_flash(self, addr: int, payload: bytes, *, erase: bool = False) -> None:
        """模拟设备不需要擦除（直接覆写）。"""
        data = bytearray(self.device_file.read_bytes())
        end = addr + len(payload)
        if end > FLASH_SIZE:
            raise FlashError(f"写入越界：0x{addr:X}+0x{len(payload):X} > 0x{FLASH_SIZE:X}")
        data[addr:end] = payload
        self.device_file.write_bytes(bytes(data))

    def reset(self) -> None:  # 模拟设备无需复位
        return None


class JLinkBackend:
    """通过 SEGGER ``JLink.exe`` + ``.jlink`` 命令脚本访问真实设备 Flash。"""

    def __init__(
        self,
        exe: str | Path | None = None,
        *,
        device: str = DEFAULT_DEVICE,
        interface: str = "SWD",
        speed_khz: int = DEFAULT_SPEED_KHZ,
        timeout: int = 180,
    ):
        resolved = Path(exe) if exe else find_jlink()
        if resolved is None or not resolved.is_file():
            raise FlashError(
                "未找到 JLink.exe：请安装 SEGGER J-Link 软件，或用 --jlink 指定路径，"
                "或设置环境变量 JLINK_EXE。"
            )
        self.exe = resolved
        self.device = device
        self.interface = interface
        self.speed_khz = speed_khz
        self.timeout = timeout

    def describe(self) -> str:
        return f"JLink({self.exe} / {self.device} / {self.interface} @ {self.speed_khz}kHz)"

    # -- 内部 ---------------------------------------------------------------
    def _preamble(self) -> list[str]:
        return [
            f"device {self.device}",
            f"si {self.interface}",
            f"speed {self.speed_khz}",
            "connect",
            "halt",
        ]

    def _run(self, body: list[str]) -> str:
        """写临时 .jlink 脚本并执行；返回日志文本，出错抛 FlashError。"""
        with tempfile.TemporaryDirectory(prefix="fwm3_") as td:
            script = Path(td) / "op.jlink"
            script.write_text("\n".join(self._preamble() + body + ["qc"]) + "\n", encoding="ascii")
            try:
                proc = subprocess.run(
                    [str(self.exe), "-CommanderScript", str(script), "-ExitOnError", "1"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout,
                )
            except subprocess.TimeoutExpired as exc:  # pragma: no cover - 硬件相关
                raise FlashError(f"J-Link 执行超时（{self.timeout}s）") from exc
            except OSError as exc:  # pragma: no cover - 硬件相关
                raise FlashError(f"无法启动 JLink.exe：{exc}") from exc
            log = (proc.stdout or "") + (proc.stderr or "")
            upper = log.upper()
            # exit 码是权威判据：J-Link 在「Failed to power up DAP」后自动 fallback
            # 重连成功时仍返回 0，日志里会残留失败字样，不能用字样一刀切判失败。
            # 只在退出码非 0，或出现真正的致命行时才报错。
            fatal_marks = ("ERROR OCCURRED", "COULD NOT CONNECT",
                           "CANNOT CONNECT", "ERROR: ")
            if proc.returncode != 0 or any(m in upper for m in fatal_marks):
                tail = "\n".join(log.strip().splitlines()[-12:])
                raise FlashError(
                    f"J-Link 操作失败（exit={proc.returncode}）：\n{tail}"
                )
            return log

    # -- 接口 ---------------------------------------------------------------
    def read_flash(self, addr: int, size: int) -> bytes:
        with tempfile.TemporaryDirectory(prefix="fwm3_rd_") as td:
            out = Path(td) / "dump.bin"
            self._run(
                [f'savebin "{out}", 0x{addr:X}, 0x{size:X}']
            )
            if not out.is_file():
                raise FlashError("J-Link 未产出读回文件（savebin 失败）")
            data = out.read_bytes()
            if len(data) != size:
                raise FlashError(f"读回长度不符：{len(data)} != {size}")
            return data

    def read_ram(self, addr: int, size: int) -> bytes:
        """从目标 RAM 读 ``size`` 字节（J-Link ``savebin`` 支持 RAM 地址）。

        用于门 E 诊断洞的环形缓冲读回。不 halt 之外的额外副作用，沿用 ``_run`` 的
        preamble（connect + halt）。若读回长度不符抛 :class:`FlashError`。
        """
        with tempfile.TemporaryDirectory(prefix="fwm3_ram_") as td:
            out = Path(td) / "ram.bin"
            self._run([f'savebin "{out}", 0x{addr:X}, 0x{size:X}'])
            if not out.is_file():
                raise FlashError("J-Link 未产出 RAM 读回文件（savebin 失败）")
            data = out.read_bytes()
            if len(data) != size:
                raise FlashError(f"RAM 读回长度不符：{len(data)} != {size}")
            return data

    def write_flash(self, addr: int, payload: bytes, *, erase: bool = False) -> None:
        """写 ``payload`` 到 ``addr``，随后 J-Link 自校验（``verifybin``）。

        ``loadbin`` 会按需**逐扇区擦除**目标范围，因此整片写入等价于「先擦后写」。
        默认**不做整片 ``erase``**：nRF52 的 ``erase`` 可能连带清掉 UICR
        （0x10001000，含本机 BLE 地址等设备身份），而我们没有 UICR 备份。
        """
        with tempfile.TemporaryDirectory(prefix="fwm3_wr_") as td:
            img = Path(td) / "image.bin"
            img.write_bytes(payload)
            body = ([f'loadbin "{img}", 0x{addr:X}',
                     f'verifybin "{img}", 0x{addr:X}'])
            if erase:
                body.insert(0, "erase")
            self._run(body)

    def reset(self) -> None:
        # 由 write_flash 内部脚本的 r/g 完成；单独调用也给一个不带 r/g 的复位
        self._run(["r", "g"])


# --------------------------------------------------------------------------- #
# 会话编排
# --------------------------------------------------------------------------- #


class M3Session:
    """把「备份 / 刷写 / 校验」编排成一串带安全闸门的操作。"""

    def __init__(self, backend, *, protected_addr: int = PROTECTED_ADDR,
                 device_data_end: int = DEVICE_DATA_END):
        self.backend = backend
        self.protected_addr = protected_addr
        self.device_data_end = device_data_end

    # -- 备份 ---------------------------------------------------------------
    def backup(self, dest: str | Path) -> bytes:
        """读全片 512 KiB 到 ``dest``，返回数据。"""
        data = self.backend.read_flash(FLASH_BASE, FLASH_SIZE)
        validate_image(data, what="设备备份")
        Path(dest).write_bytes(data)
        return data

    # -- 镜像准备（不写设备） -----------------------------------------------
    def prepare_payload(
        self, image_path: str | Path, backup_path: str | Path, *, preserve: bool = True
    ) -> tuple[bytes, bool]:
        """校验镜像并（可选）把设备独有区替换为备份中的目标机数据。

        返回 ``(payload, spliced)``：``spliced`` 表示是否真的拼接了保护区。
        **不写设备**，供 ``--dry-run`` 与单测复用。
        """
        img = Path(image_path).read_bytes()
        validate_image(img, what="待刷镜像")

        bak_path = Path(backup_path)
        if not bak_path.is_file():
            raise FlashError(f"刷写前必须备份：找不到备份文件 {bak_path}")
        bak = bak_path.read_bytes()
        if len(bak) != FLASH_SIZE:
            raise FlashError(f"备份大小不合法：{len(bak)} 字节，应为 {FLASH_SIZE}")
        validate_image(bak, what="备份")

        payload = bytearray(img)
        spliced = False
        lo, hi = self.protected_addr, self.device_data_end
        if preserve and lo < hi <= FLASH_SIZE:
            if bytes(img[lo:hi]) != bytes(bak[lo:hi]):
                payload[lo:hi] = bak[lo:hi]
                spliced = True
        return bytes(payload), spliced

    # -- 补丁 × 本机现场 → 可写入镜像 ---------------------------------------
    def merge_with_device(self, patch: bytes, device: bytes) -> bytes:
        """把补丁镜像与本机现场合并：``0x78000..0x7AFFF`` 用**本机**数据。

        主程序区（``0..0x78000``）取补丁；设备独有区（校准 / BLE 地址 / 对码 ID，
        12 KiB）取刚读回来的本机镜像，避免把别机的身份写进这台机器。
        ``0x7B000..EOF`` 属镜像本体，取补丁，不做本机拼接。
        """
        if len(patch) != FLASH_SIZE:
            raise FlashError(f"补丁大小不合法：{len(patch)} 字节，应为 {FLASH_SIZE}")
        if len(device) != FLASH_SIZE:
            raise FlashError(f"设备镜像大小不合法：{len(device)} 字节，应为 {FLASH_SIZE}")
        merged = bytearray(patch)
        lo, hi = self.protected_addr, self.device_data_end
        merged[lo:hi] = device[lo:hi]
        return bytes(merged)

    # -- 擦除 + 写入 + 校验（不复位） ---------------------------------------
    def program(self, image: bytes, *, erase: bool = False) -> dict:
        """整片写入 + J-Link verifybin + 读回逐字节比对；**不自动复位**。

        ``erase=True`` 时先整片擦除（慎用，见 :meth:`JLinkBackend.write_flash`）。
        """
        validate_image(image, what="待写镜像")
        self.backend.write_flash(FLASH_BASE, image, erase=erase)
        readback = self.backend.read_flash(FLASH_BASE, FLASH_SIZE)
        if readback != image:
            bad = _first_diff(readback, image)
            raise FlashError(
                f"读回校验失败，首个不一致地址 0x{bad:X}；请检查接线后重试。")
        return {"written_bytes": len(image), "readback_ok": True}

    # -- 复位 ---------------------------------------------------------------
    def reset(self) -> None:
        """复位目标板，让新固件开始运行。"""
        self.backend.reset()

    # -- 刷写 + 读回校验 -----------------------------------------------------
    def flash(
        self,
        image_path: str | Path,
        backup_path: str | Path,
        *,
        preserve: bool = True,
    ) -> dict:
        payload, spliced = self.prepare_payload(image_path, backup_path, preserve=preserve)
        self.backend.write_flash(FLASH_BASE, payload)

        readback = self.backend.read_flash(FLASH_BASE, FLASH_SIZE)
        if readback != payload:
            bad = _first_diff(readback, payload)
            raise FlashError(
                f"读回校验失败，首个不一致地址 0x{bad:X}；请用备份回滚。"
            )
        self.backend.reset()
        return {
            "flashed_bytes": len(payload),
            "spliced_protected": spliced,
            "protected_addr": self.protected_addr,
            "device_data_end": self.device_data_end,
            "readback_ok": True,
        }

    # -- 校验（只读） --------------------------------------------------------
    def verify(self, image_path: str | Path, *, ignore_protected: bool = True) -> dict:
        """读回设备并与镜像比对；默认忽略设备独有区 ``0x78000..0x7AFFF``。

        忽略的是中间 12 KiB 段，``0x7B000..EOF`` 属镜像本体，仍参与比对。
        """
        img = Path(image_path).read_bytes()
        validate_image(img, what="待校验镜像")
        readback = self.backend.read_flash(FLASH_BASE, FLASH_SIZE)
        if ignore_protected:
            spans = ((0, self.protected_addr), (self.device_data_end, FLASH_SIZE))
        else:
            spans = ((0, FLASH_SIZE),)
        checked = 0
        for lo, hi in spans:
            if readback[lo:hi] != img[lo:hi]:
                bad = _first_diff(readback[lo:hi], img[lo:hi])
                return {"ok": False, "mismatch_addr": lo + bad,
                        "checked_bytes": checked + bad}
            checked += hi - lo
        return {"ok": True, "mismatch_addr": None, "checked_bytes": checked}

def _first_diff(a: bytes, b: bytes) -> int:
    n = min(len(a), len(b))
    for i in range(n):
        if a[i] != b[i]:
            return i
    return n


# --------------------------------------------------------------------------- #
# 便捷入口
# --------------------------------------------------------------------------- #


def open_backend(*, simulate: bool, device_file: str | Path | None, jlink_exe=None,
                 device: str = DEFAULT_DEVICE,
                 speed_khz: int = DEFAULT_SPEED_KHZ):
    """按 CLI 参数选择后端。"""
    if simulate:
        if not device_file:
            raise FlashError("--simulate 需要 --device-file 指定模拟设备文件")
        return SimulatedBackend(device_file)
    return JLinkBackend(jlink_exe, device=device, speed_khz=speed_khz)


__all__ = [
    "FLASH_BASE",
    "FLASH_SIZE",
    "PROTECTED_ADDR",
    "DEVICE_DATA_END",
    "DEFAULT_DEVICE",
    "FlashError",
    "find_jlink",
    "validate_image",
    "SimulatedBackend",
    "JLinkBackend",
    "M3Session",
    "open_backend",
]
