"""KC-1957 键盘改造桌面工具 —— 入口（M1：渲染 / 检视 / 方案存取）。

运行（本机已装 PySide6 时）：
    python main.py

无显示环境（CI/沙箱）下可用 offscreen 后端做冒烟测试：
    QT_QPA_PLATFORM=offscreen python main.py --smoke
"""

from __future__ import annotations

import sys


def main() -> int:
    from PySide6 import QtWidgets

    from app.main_window import MainWindow

    from PySide6 import QtGui

    from pathlib import Path

    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("KC-1957 Keyboard Mod Tool")
    app.setStyle("Fusion")

    icon_path = Path(__file__).resolve().parent / "main.ico"
    if icon_path.exists():
        app.setWindowIcon(QtGui.QIcon(str(icon_path)))

    win = MainWindow()
    win.show()
    # 主界面初始位于屏幕中央
    screen = app.primaryScreen().availableGeometry()
    win.move(screen.center() - win.rect().center())

    if "--smoke" in sys.argv:
        # 无显示环境：构造即验证，不进入事件循环
        print("[smoke] MainWindow constructed OK")
        return 0

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
