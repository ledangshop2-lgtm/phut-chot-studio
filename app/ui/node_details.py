"""Live, per-node execution details for the graph editor.

The executor already writes durable manifests for GPT/Gemini/Claude and Flow.
This dialog combines those files with live engine events, so it is useful both
while a node is running and after the application has been restarted.

Bảng chỉ để XEM: không có nút mở/xem/đổi tên nào, giống cách ``locprompt.py``
trình bày một danh sách phẳng "mục — nội dung — tên video — trạng thái".
"""
from __future__ import annotations

import json
import pathlib
import time

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHeaderView, QHBoxLayout, QLabel,
    QProgressBar, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from app import nodes
from app.engine.item_completion import INTERNAL_FILES
from app.blocks.base import item_output_dir
from .block_params import BLOCK_LABELS


# Một bộ duy nhất cho cả bảng chi tiết lẫn phần dò "mục đã xong chưa".
IGNORED_FILES = INTERNAL_FILES

STATUS_TEXT = {
    "pending": "Chờ chạy",
    "queued": "Đang chờ",
    "running": "Đang chạy",
    "retry": "Thử lại",
    "success": "Hoàn tất",
    "done": "Hoàn tất",
    "completed": "Hoàn tất",
    "failed": "Thất bại",
    "cancelled": "Đã hủy",
    "reused": "Dùng lại",
    # Chưa chạy vì trần số node cùng loại đã đầy — không phải treo.
    "waiting": "Chờ suất",
}

STATUS_COLORS = {
    "pending": "#94a3b8", "queued": "#94a3b8", "running": "#f59e0b",
    "retry": "#f59e0b", "success": "#22c55e", "done": "#22c55e",
    "completed": "#22c55e", "failed": "#ef4444", "cancelled": "#94a3b8",
    "reused": "#38bdf8", "waiting": "#38bdf8",
}


def _read_rows(path: pathlib.Path) -> list[dict]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    return [dict(row) for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _profile_name(db, profile_id: str) -> str:
    if not profile_id:
        return ""
    try:
        profile = db.get_profile(profile_id)
    except Exception:  # noqa: BLE001 - detail display must never break execution
        profile = None
    return str(getattr(profile, "name", "") or profile_id)


def node_result_dirs(item, block, cfg) -> list[pathlib.Path]:
    """Thư mục chứa kết quả bền của node — công thức nằm trong file node.

    Node chưa khai ``result_dirs`` thì dò theo cách đặt tên chung
    ``<loại>_<đuôi id>`` trong thư mục của mục.
    """
    found = nodes.result_dirs(item, block, cfg)
    if found:
        return found
    graph_root = item_output_dir(item, cfg, platform="graph")
    if not graph_root.is_dir():
        return []
    try:
        return [path for path in graph_root.rglob(f"*_{block.id[-6:]}")
                if path.is_dir()]
    except OSError:
        return []


def _branch_manifest_rows(rows: list[dict], db) -> list[dict]:
    grouped: dict[int, dict] = {}
    for source in rows:
        try:
            index = int(source.get("task") or source.get("index") or 0)
        except (TypeError, ValueError):
            continue
        if index <= 0:
            continue
        row = grouped.setdefault(index, {
            "index": index, "status": "success", "prompt": "", "profile": "",
            "result": "", "paths": [], "preview": "", "error": "",
        })
        row["prompt"] = str(source.get("prompt") or row["prompt"])
        profile_id = str(source.get("profile_id") or "")
        row["profile"] = str(source.get("profile_name") or row["profile"]
                             or _profile_name(db, profile_id))
        path = str(source.get("path") or source.get("output_file") or "")
        if path and pathlib.Path(path).is_file() and path not in row["paths"]:
            row["paths"].append(path)
        purpose = str(source.get("purpose") or "").strip()
        if purpose:
            parts = [part for part in row["result"].split(" · ") if part]
            if purpose not in parts:
                parts.append(purpose)
            row["result"] = " · ".join(parts)
    for row in grouped.values():
        if not row["paths"]:
            row["status"] = "pending"
        if not row["result"]:
            count = len(row["paths"])
            row["result"] = f"{count} kết quả" if count != 1 else (
                pathlib.Path(row["paths"][0]).name if row["paths"] else "Hoàn tất")
    return [grouped[index] for index in sorted(grouped)]


def _flow_manifest_rows(rows: list[dict], db) -> list[dict]:
    result = []
    for source in rows:
        try:
            index = int(source.get("index") or 0)
        except (TypeError, ValueError):
            continue
        path = str(source.get("output_file") or source.get("path") or "")
        profile_id = str(source.get("profile_id") or "")
        exists = bool(path and pathlib.Path(path).is_file())
        result.append({
            "index": index,
            "status": str(source.get("status") or "success") if exists else "pending",
            "prompt": str(source.get("prompt") or ""),
            "profile": str(source.get("profile_name") or _profile_name(db, profile_id)),
            "result": pathlib.Path(path).name if exists else str(source.get("model") or ""),
            "paths": [path] if exists else [],
            "preview": "",
            "error": str(source.get("error") or ""),
        })
    return sorted(result, key=lambda row: row["index"])


def load_persisted_node_rows(item, block, db, cfg, result_dirs=None) -> list[dict]:
    """Load the best durable detail rows available for one node.

    ``result_dirs`` cho phép người gọi truyền lại thư mục đã dò trước đó — dò
    lại mỗi lần là một lần ``rglob`` cả cây output, quá đắt để làm liên tục.
    """
    if result_dirs is None:
        result_dirs = node_result_dirs(item, block, cfg)
    parsers = {"flow": _flow_manifest_rows, "branch": _branch_manifest_rows}
    parse = parsers.get(nodes.attr(block.type, "manifest_format", "branch"),
                        _branch_manifest_rows)
    for folder in result_dirs:
        rows = _read_rows(folder / "manifest.json")
        if rows:
            return parse(rows, db)

    # Node nào cất kết quả ở nơi khác (vd Đăng YouTube giữ trong SQLite) thì tự
    # khai ``detail_rows`` trong file node của nó.
    hook = nodes.attr(block.type, "detail_rows")
    if hook is not None:
        rows = hook(item, block, db, cfg)
        if rows is not None:
            return rows

    # Voice/Edit and future nodes do not all have manifests yet. Show their
    # user-facing output files, while omitting internal specs/checkpoints.
    files: list[pathlib.Path] = []
    for folder in result_dirs:
        try:
            files.extend(path for path in folder.rglob("*")
                         if path.is_file() and path.name not in IGNORED_FILES
                         and not path.name.startswith("."))
        except OSError:
            pass
    if files:
        return [{
            "index": index, "status": "success", "prompt": "", "profile": "",
            "result": path.name, "paths": [str(path)], "preview": "", "error": "",
        } for index, path in enumerate(sorted(set(files)), 1)]

    # Legacy linear runs and graph sink nodes are represented in tasks.
    try:
        tasks = [task for task in db.list_tasks(item.id)
                 if str(task.platform or "") == block.type.value]
    except Exception:  # noqa: BLE001
        tasks = []
    result = []
    for task in tasks:
        path = str(task.output_file or "")
        result.append({
            "index": task.index, "status": task.status.value, "prompt": task.prompt,
            "profile": _profile_name(db, str(task.profile_id or "")),
            "result": pathlib.Path(path).name if path else "", "paths": [path] if path else [],
            "preview": "", "error": str(task.error or ""),
        })
    return result


def configured_input_rows(block) -> list[dict]:
    """Chi tiết của node nguồn khi chưa chạy lần nào.

    Node nào có thứ đáng hiện sẵn thì tự khai ``configured_rows`` trong file
    node của nó.
    """
    hook = nodes.attr(block.type, "configured_rows")
    return list(hook(block)) if hook is not None else []


class _LoaderSignals(QObject):
    """Kênh trả kết quả của luồng nền.

    Đối tượng này thuộc về dialog chứ không thuộc về ``QRunnable``: runnable bị
    xoá ngay khi ``run()`` xong, nếu signal nằm trong nó thì kết quả có thể mất
    trước khi tới được luồng giao diện.
    """

    done = Signal(list, list)


class _RowLoader(QRunnable):
    """Đọc manifest/thư mục kết quả ở luồng nền.

    Quét đĩa (``rglob`` trên thư mục output) có thể mất hàng trăm mili-giây khi
    mục đã sinh nhiều media. Chạy nó ngay trong luồng giao diện là lý do cửa sổ
    sơ đồ bị "Not Responding" mỗi lần mở Chi tiết lúc đang chạy.
    """

    def __init__(self, signals, item, block, db, cfg, result_dirs) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.signals = signals
        self._item = item
        self._block = block
        self._db = db
        self._cfg = cfg
        self._result_dirs = result_dirs

    def run(self) -> None:  # pragma: no cover - luồng nền
        dirs = self._result_dirs
        rows: list[dict] = []
        try:
            if dirs is None:
                dirs = node_result_dirs(self._item, self._block, self._cfg)
            rows = load_persisted_node_rows(self._item, self._block, self._db,
                                            self._cfg, result_dirs=dirs)
        except Exception:  # noqa: BLE001 - bảng chi tiết không được làm hỏng lần chạy
            dirs, rows = list(dirs or []), []
        try:
            self.signals.done.emit([str(path) for path in (dirs or [])], rows)
        except RuntimeError:
            pass  # dialog đã đóng


class NodeDetailsDialog(QDialog):
    """Bảng chi tiết một node — chỉ hiển thị, không có thao tác nào khác.

    Sự kiện từ engine chỉ đổi dữ liệu trong bộ nhớ rồi bật cờ ``_paint``; một
    QTimer duy nhất vẽ lại bảng, còn phần đọc đĩa chạy ở luồng nền. Nhờ vậy mở
    Chi tiết giữa lúc đang chạy không còn khóa giao diện.
    """

    COLUMNS = ["Mục (STT)", "Nội dung", "Tên video", "Trạng thái"]
    PAINT_MS = 400
    DISK_SECONDS = 3.0

    def __init__(self, item, block, db, cfg, parent=None) -> None:
        super().__init__(parent)
        self.item = item
        self.block = block
        self.db = db
        self.cfg = cfg
        self._live_rows: dict[int, dict] = {}
        self._persisted: list[dict] = []
        self._result_dirs: list[pathlib.Path] | None = None
        self._loading = False
        self._last_disk = 0.0
        self._paint = True
        self._node_status = "pending"
        self._total = 0

        title = BLOCK_LABELS.get(block.type, block.type.value)
        self.setWindowTitle(f"Chi tiết node {title} — {item.name}")
        self.resize(1000, 640)
        self.setMinimumSize(760, 420)

        root = QVBoxLayout(self)
        top = QHBoxLayout()
        heading = QLabel(f"{title} · {item.name}")
        heading.setObjectName("SectionTitle")
        self.status_label = QLabel("Chưa chạy")
        self.status_label.setObjectName("CountBadge")
        top.addWidget(heading)
        top.addWidget(self.status_label)
        top.addStretch(1)
        root.addLayout(top)

        self.summary_label = QLabel("Chưa có dữ liệu")
        self.summary_label.setObjectName("Muted")
        root.addWidget(self.summary_label)

        self.progress = QProgressBar()
        self.progress.setObjectName("SlimProgress")
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)

        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setObjectName("NodeTable")
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        root.addWidget(self.table, 1)

        self._loader_signals = _LoaderSignals(self)
        self._loader_signals.done.connect(self._disk_loaded, Qt.QueuedConnection)

        self._timer = QTimer(self)
        self._timer.setInterval(self.PAINT_MS)
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._start_disk_load()
        self._repaint()

    # -- vòng đời ----------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._timer.stop()
        super().closeEvent(event)

    def reset_run(self) -> None:
        self._live_rows.clear()
        self._node_status = "pending"
        self._total = 0
        self._last_disk = 0.0
        self._paint = True

    def refresh(self) -> None:
        """Nạp lại từ đĩa (ở luồng nền) rồi vẽ lại bảng."""
        self._last_disk = 0.0
        self._start_disk_load()
        self._repaint()

    # -- đọc đĩa ở luồng nền ----------------------------------------------
    def _start_disk_load(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._last_disk = time.monotonic()
        loader = _RowLoader(self._loader_signals, self.item, self.block,
                            self.db, self.cfg, self._result_dirs)
        QThreadPool.globalInstance().start(loader)

    def _disk_loaded(self, dirs: list, rows: list) -> None:
        self._loading = False
        # Thư mục kết quả không đổi sau khi đã tìm thấy: nhớ lại để khỏi quét cả
        # cây output ở mỗi vòng.
        if dirs:
            self._result_dirs = [pathlib.Path(path) for path in dirs]
        self._persisted = list(rows)
        self._paint = True

    def _tick(self) -> None:
        if time.monotonic() - self._last_disk >= self.DISK_SECONDS:
            self._start_disk_load()
        if self._paint:
            self._repaint()

    # -- sự kiện engine ----------------------------------------------------
    def apply_event(self, event: dict) -> None:
        """Ghi nhận một sự kiện executor. Chỉ đổi dữ liệu, không vẽ lại ngay."""
        kind = str(event.get("type") or "")
        if kind == "graph_node_waiting":
            # Chưa chạy: đang xếp hàng vì trần số node cùng loại đã đầy.
            self._node_status = "waiting"
        elif kind == "graph_node_start":
            self._node_status = "running"
        elif kind == "node_resume":
            self._total = max(self._total, int(event.get("total") or 0))
        elif kind == "stage_start":
            self._node_status = "running"
            self._total = max(self._total, int(event.get("total") or 0))
        elif kind == "stage_task_start":
            index = int(event.get("index") or 0)
            if index:
                row = self._row(index)
                row.update(status="running", prompt=str(event.get("prompt") or row["prompt"]),
                           profile=str(event.get("profile") or row["profile"]),
                           result=f"Đang chạy · lần {event.get('attempt') or 1}")
        elif kind == "stage_task_done":
            index = int(event.get("index") or 0)
            if index:
                row = self._row(index)
                paths = [str(path) for path in (event.get("output_files") or []) if path]
                row.update(status="success", result=f"{len(paths) or event.get('files') or 1} kết quả")
                if paths:
                    row["paths"] = paths
        elif kind == "stage_task_error":
            index = int(event.get("index") or 0)
            if index:
                row = self._row(index)
                final = bool(event.get("final"))
                row.update(status="failed" if final else "retry",
                           error=str(event.get("error") or ""),
                           result="Thất bại" if final else "Đang thử lại")
        elif kind == "flow_task_assigned":
            index = int(event.get("index") or 0)
            if index:
                row = self._row(index)
                row.update(status="running", prompt=str(event.get("prompt") or row["prompt"]),
                           profile=str(event.get("profile") or ""),
                           result="Đã giao profile · đang chạy")
        elif kind == "flow_task_queued":
            for raw_index in event.get("numbers") or []:
                index = int(raw_index)
                row = self._row(index)
                row.update(status="queued", profile="", result="Đang chờ profile rảnh")
        elif kind == "flow_task_done":
            index = int(event.get("index") or 0)
            if index:
                row = self._row(index)
                path = str(event.get("output_file") or "")
                row.update(status="success", profile=str(event.get("profile") or row["profile"]),
                           result=pathlib.Path(path).name if path else "Hoàn tất")
                row["paths"] = [path] if path else row["paths"]
        elif kind == "flow_bad_media":
            for raw_index in event.get("numbers") or []:
                row = self._row(int(raw_index))
                row.update(status="retry", result="Media hỏng đã xóa · đang chạy lại",
                           paths=[])
        elif kind == "flow_recovery_round":
            # Những số này chưa hỏng hẳn: node sắp đóng hết profile và chạy lại.
            for raw_index in event.get("numbers") or []:
                row = self._row(int(raw_index))
                row.update(
                    status="retry",
                    result=f"Vòng chạy lại #{event.get('round') or 1} · "
                           "đóng/mở lại profile",
                    paths=[])
        elif kind == "flow_blocked":
            for raw_index in event.get("numbers") or []:
                row = self._row(int(raw_index))
                row.update(status="failed", result="Không tạo được media",
                           error=str(event.get("reason") or ""))
        elif kind == "flow_progress":
            profile = str(event.get("profile") or "")
            detail = (f"Profile: {event.get('saved', 0)}/{event.get('profile_total', event.get('total', '?'))} file"
                      if profile else f"{event.get('completed', 0)}/{event.get('total', '?')}")
            for row in self._live_rows.values():
                if row["status"] == "running" and (not profile or row["profile"] == profile):
                    row["result"] = detail
        elif kind in {"edit_progress", "voice_progress"}:
            self._node_status = "running"
            completed = event.get("completed", event.get("done"))
            total = event.get("total")
            if total:
                self._total = max(self._total, int(total))
            percent = event.get("percent", event.get("pct"))
            detail = str(event.get("stage") or event.get("message") or kind.replace("_", " "))
            if completed is not None and total:
                detail += f" · {completed}/{total}"
            elif percent is not None:
                detail += f" · {percent}%"
            row = self._row(1)
            row.update(status="running", result=detail)
        elif kind == "graph_input_retry":
            self._node_status = "retry"
            row = self._row(int(event.get("index") or 1))
            row.update(status="retry", result="Đầu ra sai định dạng · đang chạy lại",
                       error=str(event.get("error") or ""))
        elif kind == "graph_node_done":
            self._node_status = "success"
            for result in event.get("results") or []:
                index = int(result.get("index") or 0)
                if not index:
                    continue
                row = self._row(index)
                path = str(result.get("file") or "")
                value = str(result.get("value") or "")
                if path and path not in row["paths"]:
                    row["paths"].append(path)
                if value and not path:
                    row["preview"] = value
                row["status"] = "success"
                row["result"] = (f"{len(row['paths'])} kết quả" if row["paths"]
                                 else value[:160] or "Hoàn tất")
        elif kind == "graph_node_skipped":
            self._node_status = "reused"
            row = self._row(1)
            row.update(
                status="reused",
                result=str(event.get("message") or
                           "Node phía sau đã hoàn tất · không cần chạy lại"),
            )
        elif kind == "item_done" and str(event.get("node") or "") == self.block.id:
            status = str(event.get("status") or "")
            self._node_status = "failed" if status in {"failed", "partial", "cancelled"} else status
            error = str(event.get("error") or "")
            terminal = "cancelled" if status == "cancelled" else "failed"
            affected = [row for row in self._live_rows.values()
                        if row.get("status") in {"pending", "queued", "running", "retry"}]
            if not affected and error and not self._live_rows:
                affected = [self._row(1)]
            for row in affected:
                row.update(status=terminal, error=error or str(row.get("error") or ""),
                           result="Đã hủy" if terminal == "cancelled" else "Thất bại")
        self._paint = True

    def _row(self, index: int) -> dict:
        return self._live_rows.setdefault(index, {
            "index": index, "status": "pending", "prompt": "", "profile": "",
            "result": "", "paths": [], "preview": "", "error": "",
        })

    def _combined_rows(self) -> list[dict]:
        persisted = self._persisted
        if not persisted and not self._live_rows:
            persisted = configured_input_rows(self.block)
        merged = {int(row.get("index") or pos): dict(row)
                  for pos, row in enumerate(persisted, 1)}
        for index, live in self._live_rows.items():
            base = merged.setdefault(index, self._row(index).copy())
            for key, value in live.items():
                if value not in (None, "", []):
                    if key == "paths":
                        base[key] = list(dict.fromkeys(
                            [*(base.get(key) or []), *value]))
                    else:
                        base[key] = value
        return [merged[index] for index in sorted(merged)]

    # -- hiển thị ----------------------------------------------------------
    @staticmethod
    def _content_text(row: dict) -> str:
        text = str(row.get("prompt") or "").strip() or str(row.get("preview") or "").strip()
        return " ".join(text.split())

    @staticmethod
    def _output_text(row: dict) -> str:
        paths = [str(path) for path in (row.get("paths") or []) if path]
        if paths:
            return " · ".join(pathlib.Path(path).name for path in paths)
        result = str(row.get("result") or "").strip()
        return result if result and pathlib.Path(result).suffix else "—"

    @staticmethod
    def _status_text(row: dict) -> str:
        key = str(row.get("status") or "")
        label = STATUS_TEXT.get(key, key or "—")
        detail = " ".join(str(row.get("error") or "").split())
        if not detail and not (row.get("paths") or []):
            candidate = str(row.get("result") or "").strip()
            if candidate and not pathlib.Path(candidate).suffix:
                detail = candidate
        if not detail:
            return label
        return detail if detail.startswith(label) else f"{label} · {detail}"

    def _cell(self, table_row: int, column: int) -> QTableWidgetItem:
        cell = self.table.item(table_row, column)
        if cell is None:
            cell = QTableWidgetItem()
            self.table.setItem(table_row, column, cell)
        return cell

    def _repaint(self) -> None:
        self._paint = False
        rows = self._combined_rows()
        scroll = self.table.verticalScrollBar().value()
        self.table.setUpdatesEnabled(False)
        try:
            if self.table.rowCount() != len(rows):
                self.table.setRowCount(len(rows))
            for table_row, row in enumerate(rows):
                values = (
                    str(row.get("index") or table_row + 1),
                    self._content_text(row),
                    self._output_text(row),
                    self._status_text(row),
                )
                for column, value in enumerate(values):
                    cell = self._cell(table_row, column)
                    if cell.text() != value:
                        cell.setText(value)
                        cell.setToolTip(value)
                    if column == 3:
                        cell.setForeground(QColor(STATUS_COLORS.get(
                            str(row.get("status") or ""), "#94a3b8")))
        finally:
            self.table.setUpdatesEnabled(True)
        self.table.verticalScrollBar().setValue(scroll)
        self._repaint_summary(rows)

    def _repaint_summary(self, rows: list[dict]) -> None:
        total = max(self._total, len(rows))
        done = sum(str(row.get("status") or "") in {"success", "done", "completed", "reused"}
                   for row in rows)
        failed = sum(str(row.get("status") or "") == "failed" for row in rows)
        running = sum(str(row.get("status") or "") == "running" for row in rows)
        if self._node_status == "running" and total == 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, max(1, total))
            self.progress.setValue(done + failed)
        self.status_label.setText(
            STATUS_TEXT.get(self._node_status, self._node_status or "Chưa chạy"))
        self.status_label.setStyleSheet(
            f"color: {STATUS_COLORS.get(self._node_status, '#94a3b8')}; font-weight: 700;")
        if total:
            extra = f" · {running} đang chạy" if running else ""
            errors = f" · {failed} lỗi" if failed else ""
            self.summary_label.setText(f"{done}/{total} hoàn tất{extra}{errors}")
        else:
            self.summary_label.setText("Chưa có dữ liệu. Bảng sẽ tự cập nhật khi node chạy.")
