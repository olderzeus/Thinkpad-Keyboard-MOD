"""主界面内联刷写（J-Link SWD）—— 没有独立的刷写窗口。

职责划分：

* **备份管理**：统一落在 ``logs/flash_backup_<时间戳>.bin``；刷写前若没有可用备份，
  自动先备份一份（安全闸门要求「先备份后刷写」，不能靠用户记得点按钮）。
* **后台线程**：备份 / 刷写 / 校验都在 :class:`FlashWorker` 里跑，界面不冻结。
* **连接失败自动降速**：部分线材/板子在 4000 kHz 会 ``Failed to power up DAP``
  （实测 1000 kHz 稳定）。这里按 4000 → 1000 → 500 逐级重试，且**只对连接类
  错误重试**——已经写过字节的失败不重试，避免半写状态被反复覆盖。
* **操作日志**：追加到 ``logs/flash_ops.log``（界面只显示最后一条状态）。

本模块只负责「编排 + 记录」，字节搬运仍由 :mod:`core.fwm3` 完成。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence, Tuple

from PySide6 import QtCore

from core import fwm3
from core.output_log import default_log_dir

BACKUP_PREFIX = "flash_backup_"
OPS_LOG_NAME = "flash_ops.log"

# 界面可选速度（kHz）。默认 1000：4000 在部分线材上握手失败。
SPEED_CHOICES: Tuple[int, ...] = (1000, 2000, 4000)
DEFAULT_SPEED_KHZ = 1000

# 每个首选速度对应的降速尝试序列（含首选自身，从快到慢）。
SPEED_FALLBACK: dict = {
    4000: (4000, 1000, 500),
    2000: (2000, 1000, 500),
    1000: (1000, 500),
    500: (500,),
}

# J-Link 连接类失败的特征串（大小写不敏感）。只有这类错误才值得降速重试。
_CONNECT_MARKS = (
    "COULD NOT CONNECT",
    "CANNOT CONNECT",
    "FAILED TO POWER UP DAP",
    "NO DEBUGGER",
    "NO CORTEX-M",
    "COULD NOT FIND",
)


def speed_plan(speed_khz: int) -> Tuple[int, ...]:
    """给定首选速度，返回降速尝试序列。"""
    return SPEED_FALLBACK.get(int(speed_khz), (int(speed_khz), 1000, 500))


def is_connect_error(message: str) -> bool:
    """判断异常文本是否属于「连不上目标」——只有这类才降速重试。"""
    up = (message or "").upper()
    return any(m in up for m in _CONNECT_MARKS)


def with_speed_fallback(
    speeds: Sequence[int],
    make_session: Callable[[int], "fwm3.M3Session"],
    action: Callable[["fwm3.M3Session"], dict],
    *,
    note: Optional[Callable[[str], None]] = None,
) -> Tuple[dict, int]:
    """按 ``speeds`` 依次建会话并执行 ``action``，连接失败则换下一个速度。

    返回 ``(action 结果, 实际生效的速度)``。非连接类错误立即抛出——
    已经写过字节的失败不能重试，否则会反复覆盖半写状态。
    """
    if not speeds:
        raise fwm3.FlashError("没有可用的 SWD 速度")
    last_exc: Optional[Exception] = None
    for i, khz in enumerate(speeds):
        try:
            return action(make_session(khz)), khz
        except fwm3.FlashError as exc:
            if not is_connect_error(str(exc)) or i == len(speeds) - 1:
                raise
            last_exc = exc
            if note is not None:
                note(f"{khz} kHz 连接失败，降速重试 {speeds[i + 1]} kHz")
    raise last_exc if last_exc else fwm3.FlashError("连接失败")


# -- 备份文件管理 -----------------------------------------------------------

def log_dir() -> Path:
    """刷写备份与操作日志所在目录（与输出日志同目录）。"""
    return default_log_dir()


def backup_path(when: Optional[datetime] = None) -> Path:
    """生成一个新的备份文件路径（带时间戳，不覆盖旧备份）。"""
    stamp = (when or datetime.now()).strftime("%Y%m%d_%H%M%S")
    d = log_dir()
    path = d / f"{BACKUP_PREFIX}{stamp}.bin"
    n = 1
    while path.exists():                     # 同秒内多次备份不覆盖
        path = d / f"{BACKUP_PREFIX}{stamp}_{n}.bin"
        n += 1
    return path


MERGED_PREFIX = "flash_merged_"


def merged_path(when: Optional[datetime] = None) -> Path:
    """「补丁 × 本机现场」混合后的可写入镜像路径（留档排查用）。"""
    stamp = (when or datetime.now()).strftime("%Y%m%d_%H%M%S")
    d = log_dir()
    path = d / f"{MERGED_PREFIX}{stamp}.bin"
    n = 1
    while path.exists():
        path = d / f"{MERGED_PREFIX}{stamp}_{n}.bin"
        n += 1
    return path


def list_backups() -> list:
    """按修改时间倒序列出已有备份。"""
    d = log_dir()
    files = sorted(d.glob(f"{BACKUP_PREFIX}*.bin"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    return [p for p in files if p.is_file()]


def latest_backup() -> Optional[Path]:
    """最近一份备份（无则 None）。"""
    found = list_backups()
    return found[0] if found else None


def append_ops_log(lines: Iterable[str]) -> Optional[Path]:
    """把若干行追加到 ``logs/flash_ops.log``；失败不抛（日志不该阻断操作）。"""
    try:
        path = log_dir() / OPS_LOG_NAME
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(path, "a", encoding="utf-8") as fh:
            for line in lines:
                fh.write(f"[{stamp}] {line}\n")
        return path
    except OSError:
        return None


# -- 后台工作线程 -----------------------------------------------------------

class FlashWorker(QtCore.QThread):
    """在后台线程跑一次刷写相关操作。

    ``fn(worker)`` 在工作线程内执行，可调用 ``worker.note(msg)`` 往界面推日志，
    返回 dict 作为结果。
    """

    log = QtCore.Signal(str)          # 过程日志
    done = QtCore.Signal(str, object)  # (op, 结果 dict)
    failed = QtCore.Signal(str, str)  # (op, 错误文本)

    def __init__(self, op: str, fn: Callable[["FlashWorker"], dict],
                 parent: Optional[QtCore.QObject] = None):
        super().__init__(parent)
        self.op = op
        self._fn = fn

    def note(self, msg: str) -> None:
        self.log.emit(msg)

    def run(self) -> None:  # noqa: D401 - QThread 入口
        try:
            res = self._fn(self)
        except Exception as exc:  # noqa: BLE001 - 任何异常都要回报界面
            self.failed.emit(self.op, str(exc))
            return
        self.done.emit(self.op, res if isinstance(res, dict) else {})


def make_session(speed_khz: int, *, device: str = fwm3.DEFAULT_DEVICE,
                 jlink_exe: Optional[str] = None) -> "fwm3.M3Session":
    """建立一个 J-Link 会话（找不到 JLink.exe 时抛 FlashError）。"""
    backend = fwm3.JLinkBackend(jlink_exe, device=device, speed_khz=int(speed_khz))
    return fwm3.M3Session(backend)


# -- 一次完整操作 -----------------------------------------------------------

OPS = ("备份", "刷写", "校验")


def run_op(
    op: str,
    *,
    speeds: Sequence[int] = (DEFAULT_SPEED_KHZ,),
    image: Optional[str] = None,
    backup: Optional[str] = None,
    note: Optional[Callable[[str], None]] = None,
    session_factory: Callable[[int], "fwm3.M3Session"] = make_session,
) -> dict:
    """执行一次刷写相关操作，返回结果 dict（供界面显示）。

    * ``备份``：读全片到新的 ``logs/flash_backup_<ts>.bin``；
    * ``刷写``：没有可用备份时**先自动备份**，再刷（设备独有区从备份拼接）；
    * ``校验``：读回与镜像比对（忽略设备独有区）。

    回滚能力已整体删除。连接失败按 ``speeds`` 逐级降速重试；
    非连接类错误立即抛出。
    """
    if op not in OPS:
        raise fwm3.FlashError(f"未知操作：{op}")
    say = note or (lambda _m: None)

    def connect(khz: int) -> "fwm3.M3Session":
        say(f"连接 J-Link（{khz} kHz）…")
        return session_factory(khz)

    if op == "备份":
        target = Path(backup) if backup else backup_path()

        def act(s):
            data = s.backup(target)
            return {"path": str(target), "size": len(data)}
        res, khz = with_speed_fallback(speeds, connect, act, note=note)
        res["speed"] = khz
        return res

    if op == "刷写":
        if not image:
            raise fwm3.FlashError("缺少待刷镜像")

        def act(s):
            bak = Path(backup) if backup else None
            if bak is None or not bak.is_file():
                bak = backup_path()
                say(f"没有可用备份，先自动备份 → {bak}")
                s.backup(bak)
            r = s.flash(image, bak)
            r.update({"image": str(image), "backup": str(bak)})
            return r
        res, khz = with_speed_fallback(speeds, connect, act, note=note)
        res["speed"] = khz
        return res

    if op == "校验":
        if not image:
            raise fwm3.FlashError("缺少待校验镜像")
        res, khz = with_speed_fallback(
            speeds, connect, lambda s: s.verify(image), note=note)
        res.update({"image": str(image), "speed": khz})
        return res

    raise fwm3.FlashError(f"未知操作：{op}")


def run_flash_flow(
    *,
    speeds: Sequence[int] = (DEFAULT_SPEED_KHZ,),
    patch: bytes,
    note: Optional[Callable[[str], None]] = None,
    session_factory: Callable[[int], "fwm3.M3Session"] = make_session,
    erase: bool = False,
    save_merged: bool = True,
    mix_device: bool = True,
) -> dict:
    """主界面的「刷写」主流程（补丁已在界面线程生成好，这里只碰硬件）。

    ① 设置合规性校验 + 生成补丁 —— 由调用方在界面线程先完成（要弹确认框），
       结果作为 ``patch``（整片 512 KiB 镜像）传入；

    ``mix_device=True``（界面「用户配置」勾选，默认）：

    * ② 从键盘读出当前固件 → ``logs/flash_backup_<ts>.bin``（现场留档）；
    * ③ 补丁 × 本机现场混合 → 设备独有区 `0x78000..0x7AFFF`（12 KiB）用本机数据；
    * ④ 写入 + J-Link verifybin + 读回逐字节比对；⑤ 复位。

    ``mix_device=False``（不勾选用户配置）：

    * **不读键盘、不备份、不混合**，直接把 ``patch`` 整片写入；
    * 写入后同样做 J-Link verifybin + 读回逐字节比对，再复位。
      （读回比对是写后完整性校验，与读取用户配置无关，始终保留。）

    ``0x7B000..EOF`` 属镜像本体，随补丁写入，不做本机拼接。
    连接失败按 ``speeds`` 逐级降速重试（只重试连接类错误）。
    """
    say = note or (lambda _m: None)
    if not patch:
        raise fwm3.FlashError("没有可写入的补丁镜像")
    if len(patch) != fwm3.FLASH_SIZE:
        raise fwm3.FlashError(
            f"补丁大小不合法：{len(patch)} 字节，应为 {fwm3.FLASH_SIZE}（512 KiB）")
    extra: dict = {}

    def connect(khz: int) -> "fwm3.M3Session":
        say(f"连接 J-Link（{khz} kHz）…")
        return session_factory(khz)

    def act(s: "fwm3.M3Session") -> dict:
        payload = patch
        if mix_device:
            bak = backup_path()
            say(f"② 读出键盘当前固件 → {bak.name}")
            device = s.backup(bak)
            extra["backup"] = str(bak)
            say("③ 补丁 × 本机现场混合（设备独有区 0x78000..0x7AFFF 取本机数据）")
            payload = s.merge_with_device(patch, device)
            if save_merged:
                mp = merged_path()
                try:
                    mp.write_bytes(payload)
                    extra["merged"] = str(mp)
                except OSError as exc:      # 留档失败不影响刷写
                    say(f"（混合镜像留档失败：{exc}）")
        else:
            say("② 未勾选用户配置：跳过读键盘 / 备份 / 混合，直接写入镜像")
        say(f"{'③' if not mix_device else '④'} 擦除并写入 {len(payload)} 字节 → "
            "J-Link 校验 → 读回比对")
        res = s.program(payload, erase=erase)
        say("④ 复位键盘…" if not mix_device else "⑤ 复位键盘…")
        s.reset()
        return res

    res, khz = with_speed_fallback(speeds, connect, act, note=note)
    res.update(extra)
    res["speed"] = khz
    res["patch_bytes"] = len(patch)
    res["mix_device"] = mix_device
    return res


def run_flash_image_flow(
    *,
    image: str | Path,
    speeds: Sequence[int] = (DEFAULT_SPEED_KHZ,),
    note: Optional[Callable[[str], None]] = None,
    session_factory: Callable[[int], "fwm3.M3Session"] = make_session,
    mix_device: bool = True,
) -> dict:
    """刷入一份**指定固件**（跳过 MOD，不重生成补丁）。

    与 :func:`run_flash_flow` 的唯一区别：镜像由调用方直接给定（必须是完整
    512 KiB 镜像），不经过盘体/方案的合规校验与补丁生成。

    ``mix_device=True``（界面「用户配置」勾选，默认）：从键盘读回
    ``0x78000..0x7AFFF`` 覆盖到镜像中（``0x7B000..EOF`` 保持给定镜像原样），
    再写入 + verifybin + 读回比对 + 复位。

    ``mix_device=False``（不勾选）：**不读键盘、不备份、不混合**，直接把
    指定镜像整片写入；写后仍做 J-Link verifybin + 读回比对 + 复位。

    连接失败按 ``speeds`` 逐级降速重试（只重试连接类错误）。
    """
    say = note or (lambda _m: None)
    img_path = Path(image)
    raw = img_path.read_bytes()
    fwm3.validate_image(raw, what="待刷固件")
    extra: dict = {"image": str(img_path)}

    def connect(khz: int) -> "fwm3.M3Session":
        say(f"连接 J-Link（{khz} kHz）…")
        return session_factory(khz)

    def act(s: "fwm3.M3Session") -> dict:
        payload = raw
        if mix_device:
            bak = backup_path()
            say(f"② 读出键盘当前固件 → {bak.name}")
            device = s.backup(bak)
            extra["backup"] = str(bak)
            say("③ 混合设备独有区（0x78000..0x7AFFF 取本机数据，其余取指定固件）")
            payload = s.merge_with_device(raw, device)
            mp = merged_path()
            try:
                mp.write_bytes(payload)
                extra["merged"] = str(mp)
            except OSError as exc:      # 留档失败不影响刷写
                say(f"（混合镜像留档失败：{exc}）")
        else:
            say("② 未勾选用户配置：跳过读键盘 / 备份 / 混合，直接写入指定镜像")
        say(f"{'③' if not mix_device else '④'} 写入 {len(payload)} 字节 → "
            "J-Link 校验 → 读回比对")
        res = s.program(payload, erase=False)
        say("④ 复位键盘…" if not mix_device else "⑤ 复位键盘…")
        s.reset()
        return res

    res, khz = with_speed_fallback(speeds, connect, act, note=note)
    res.update(extra)
    res["speed"] = khz
    res["patch_bytes"] = len(raw)
    res["mix_device"] = mix_device
    return res


__all__ = [
    "BACKUP_PREFIX",
    "DEFAULT_SPEED_KHZ",
    "MERGED_PREFIX",
    "OPS",
    "SPEED_CHOICES",
    "FlashWorker",
    "append_ops_log",
    "backup_path",
    "is_connect_error",
    "latest_backup",
    "list_backups",
    "log_dir",
    "make_session",
    "merged_path",
    "run_flash_flow",
    "run_flash_image_flow",
    "run_op",
    "speed_plan",
    "with_speed_fallback",
]
