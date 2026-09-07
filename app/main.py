"""Application entry point. Run: python -m app.main  (or python app/main.py)."""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from PySide6.QtCore import qInstallMessageHandler  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.engine.runtime import Runtime  # noqa: E402
from app.core.windows_console import disable_quick_edit  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


def _install_qt_log_filter() -> None:
    """Nuốt cảnh báo vô hại "QFont::setPointSize: Point size <= 0 (-1)".

    Stylesheet đặt cỡ chữ bằng px nên font widget không có point size; khi Qt
    tự sao chép font qua nhánh point size nó kêu một lần lúc khởi động. Mọi
    thông điệp Qt khác vẫn in ra stderr như cũ.
    """

    def handler(mode, ctx, msg: str) -> None:
        if "setPointSize" in msg and "Point size <= 0" in msg:
            return
        sys.stderr.write(msg + "\n")

    qInstallMessageHandler(handler)


def main() -> None:
    # Tuyệt đối không để thao tác bôi chọn log trong CMD làm cả scheduler đứng
    # ở trạng thái RUNNING. Người dùng không phải bấm Esc để cứu workflow.
    disable_quick_edit()
    _install_qt_log_filter()
    app = QApplication(sys.argv)
    runtime = Runtime()
    runtime.start()
    window = MainWindow(runtime)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
