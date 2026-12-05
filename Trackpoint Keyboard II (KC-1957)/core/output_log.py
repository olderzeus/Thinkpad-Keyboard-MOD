"""补丁生成报告的落盘（输出日志）—— 纯 Python，不依赖 Qt，便于单测复用。

背景：`fwmod.generate()` 返回的 ``ModResult.report`` 条目很多，直接塞进
``QMessageBox`` 会超出屏幕高度、看不全。这里把**完整报告**写入输出日志，
界面只显示一行摘要 + 日志路径。

落盘位置：

* 输出日志（滚动追加）：``<log_dir>/output.log``
* 单次记录（便于单独留存/贴给他人）：``<log_dir>/patch_<YYYYmmdd-HHmmss>.log``

``log_dir`` 默认 = 项目根 ``logs/``（可用环境变量 ``KC1957_LOG_DIR`` 覆盖）；
若项目目录不可写，回退到 ``~/KC1957-logs``。
"""

from __future__ import annotations

import hashlib
import os
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from core.paths import PROJECT_ROOT


@dataclass(frozen=True)
class LogPaths:
    """一次落盘产出的两个路径。"""

    run_path: Path       # patch_<ts>.log（本次单独记录）
    output_log: Path     # output.log（滚动输出日志）


def default_log_dir() -> Path:
    """输出日志目录（可在不可写时回退到用户目录）。"""
    env = os.environ.get("KC1957_LOG_DIR")
    candidates = []
    if env:
        candidates.append(Path(env))
    candidates.append(PROJECT_ROOT / "logs")
    candidates.append(Path.home() / "KC1957-logs")

    last_err: OSError | None = None
    for d in candidates:
        try:
            d.mkdir(parents=True, exist_ok=True)
            # 试写，确认真的可写
            probe = d / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return d
        except OSError as exc:  # 无权限 / 只读盘
            last_err = exc
            continue
    raise last_err if last_err else OSError("无法确定可写的日志目录")


def summarize_report(result) -> str:
    """把 ``ModResult`` 压成一行摘要，供界面显示。"""
    levels = Counter(i.level for i in result.issues)
    parts = [f"阶段 {result.stage}", f"改动 {len(result.diffs)} 字节"]
    if levels.get("warning"):
        parts.append(f"提示 {levels['warning']} 条")
    if levels.get("confirm"):
        parts.append(f"需确认 {levels['confirm']} 条")
    if levels.get("error"):
        parts.append(f"错误 {levels['error']} 条")
    return "｜".join(parts)


def _compose(result, *, source, dst, board_label, when: datetime) -> str:
    sha = hashlib.sha256(result.data).hexdigest() if result.data else "—（未产出字节）"
    lines = [
        "=" * 68,
        "KC-1957 固件补丁报告",
        "=" * 68,
        f"时间          : {when:%Y-%m-%d %H:%M:%S}",
        f"状态          : {result.status}",
        f"阶段          : {result.stage}",
        f"盘体          : {board_label}",
        f"原厂固件      : {source}",
        f"输出文件      : {dst}",
        f"输出 SHA256   : {sha}",
        f"改动          : {len(result.diffs)} 字节",
        "",
        "—— 报告 ——",
        *result.report,
    ]
    if result.issues:
        lines += ["", "—— 提示项 ——"]
        lines += [f"[{i.level}] {i.message}" for i in result.issues]
    lines.append("")
    return "\n".join(lines)


def write_patch_report(
    result,
    *,
    source: str,
    dst: str,
    board_label: str,
    log_dir: str | Path | None = None,
    when: datetime | None = None,
) -> LogPaths:
    """把完整报告写入输出日志，返回两个日志路径。

    失败只抛 ``OSError``（调用方应容错——日志写不进去不应影响已写出的固件）。
    """
    d = Path(log_dir) if log_dir else default_log_dir()
    d.mkdir(parents=True, exist_ok=True)
    ts = when or datetime.now()

    text = _compose(result, source=source, dst=dst, board_label=board_label, when=ts)

    # 单次记录：同一秒重名时加序号
    stem = f"patch_{ts:%Y%m%d-%H%M%S}"
    run_path = d / f"{stem}.log"
    seq = 1
    while run_path.exists():
        run_path = d / f"{stem}_{seq}.log"
        seq += 1
    run_path.write_text(text, encoding="utf-8")

    # 输出日志：滚动追加
    output_log = d / "output.log"
    with output_log.open("a", encoding="utf-8") as fh:
        fh.write(text)
        fh.write("\n")

    return LogPaths(run_path=run_path, output_log=output_log)


def write_test_firmware_report(
    result,
    *,
    source: str,
    dst: str,
    board_label: str,
    log_dir: str | Path | None = None,
    when: datetime | None = None,
) -> LogPaths:
    """把 ``core.test_firmware`` 的门 D/E/F 报告写入同一套输出日志。

    落盘位置与 :func:`write_patch_report` 完全一致（``output.log`` +
    ``patch_<ts>.log``），只是报告正文来自 ``TestFirmware.report``。
    """
    d = Path(log_dir) if log_dir else default_log_dir()
    d.mkdir(parents=True, exist_ok=True)
    ts = when or datetime.now()
    lines = [
        "=" * 68,
        "KC-1957 测试固件报告（门 D/E/F · BLE + 2.4G 双侧）",
        "=" * 68,
        f"时间          : {ts:%Y-%m-%d %H:%M:%S}",
        f"静态结论      : {'通过' if result.ok else '未通过'}",
        f"方案          : {result.profile_label or result.profile_path.name}",
        f"盘体          : {board_label}",
        f"原厂固件      : {source}",
        f"输出文件      : {dst}",
        f"输出 SHA256   : {result.sha256 or '—（未产出字节）'}",
        f"改动          : {result.diff_count} 字节",
        "",
        "—— 报告 ——",
        *result.report,
        "",
    ]
    text = "\n".join(lines)

    stem = f"patch_{ts:%Y%m%d-%H%M%S}"
    run_path = d / f"{stem}.log"
    seq = 1
    while run_path.exists():
        run_path = d / f"{stem}_{seq}.log"
        seq += 1
    run_path.write_text(text, encoding="utf-8")

    output_log = d / "output.log"
    with output_log.open("a", encoding="utf-8") as fh:
        fh.write(text)
        fh.write("\n")
    return LogPaths(run_path=run_path, output_log=output_log)


def latest_output_log(log_dir: str | Path | None = None) -> Path | None:
    """返回输出日志路径（不存在则 ``None``）。"""
    d = Path(log_dir) if log_dir else default_log_dir()
    p = d / "output.log"
    return p if p.is_file() else None


__all__ = [
    "LogPaths",
    "default_log_dir",
    "summarize_report",
    "write_patch_report",
    "write_test_firmware_report",
    "latest_output_log",
]
