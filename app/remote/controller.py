"""Thread-safe facade used by the phone web UI.

The desktop UI talks directly to :class:`Runtime`.  The remote UI cannot do
that from HTTP handler threads without a little coordination, so this module
keeps the run queue, a bounded event journal and the small CRUD operations in
one place.  SQLite already uses one connection per thread.
"""
from __future__ import annotations

import copy
import json
import pathlib
import threading
import time
from collections import deque
from concurrent.futures import Future, wait, FIRST_COMPLETED
from enum import Enum
from typing import Any

# Load the dynamic node registry before the first DB row is deserialised.
import app.nodes as nodes
from app.blocks.base import item_output_dir
from app.core.config import save_config
from app.core.models import (
    Block, BlockType, Edge, Item, ItemStatus, ProfileRole, RetryPolicy,
    new_id, now, normalize_profile_roles, profile_roles_text,
)
from app.engine.item_completion import item_has_completed_local_output
from app.engine.runtime import Runtime
from app.ui.node_details import configured_input_rows, load_persisted_node_rows


def jsonable(value: Any) -> Any:
    """Convert runtime event/model values into JSON-compatible values."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, pathlib.Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


class RemoteError(RuntimeError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


from .management import RemoteManagement


class RemoteController(RemoteManagement):
    """Own the real PHUT CHOT runtime and expose phone-sized operations."""

    def __init__(self, runtime: Runtime | None = None) -> None:
        self.rt = runtime or Runtime()
        self.db = self.rt.db
        self.cfg = self.rt.cfg
        self._lock = threading.RLock()
        self._events: deque[dict[str, Any]] = deque(maxlen=4000)
        self._event_seq = 0
        self._futures: dict[str, Future] = {}
        # The executor receives this exact object. Keeping it lets the phone
        # edit parameters of a node that has not started yet, matching the
        # desktop graph editor's live-edit behaviour.
        self._active_items: dict[str, Item] = {}
        self._stage_cache = {}
        self._disk_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._batch_thread: threading.Thread | None = None
        self._batch_cancel = threading.Event()
        self._batch_queue: list[str] = []
        self._batch_total = 0
        self._batch_done = 0
        self._started_at = time.time()

    # -- lifecycle -----------------------------------------------------
    def start(self) -> None:
        self.rt.start()
        self.record({"type": "server_start", "message": "Điều khiển từ xa đã sẵn sàng"})

    def shutdown(self) -> None:
        self._batch_cancel.set()
        self.rt.shutdown()

    # -- events --------------------------------------------------------
    def record(self, event: dict[str, Any], item_id: str | None = None) -> None:
        payload = jsonable(dict(event))
        if item_id:
            payload["item"] = item_id
        with self._lock:
            self._event_seq += 1
            payload.setdefault("at", time.time())
            payload["seq"] = self._event_seq
            self._events.append(payload)
            if payload.get("item"):
                self._stage_cache.pop(payload["item"], None)

    def events(self, after: int = 0, limit: int = 300) -> list[dict[str, Any]]:
        with self._lock:
            rows = [ev for ev in self._events if int(ev.get("seq", 0)) > after]
        return rows[-max(1, min(int(limit), 1000)):]

    # -- serialization -------------------------------------------------
    def _item_summary(self, item: Item) -> dict[str, Any]:
        counts = self.db.count_by_status(item.id)
        total = sum(counts.values())
        done = counts.get("success", 0)
        active = item.id in self.rt.running_items()
        output_metrics = self._output_metrics(item)
        current = self._current_work(item)
        stages = self._stages(item)
        return {
            "id": item.id,
            "name": item.name,
            "status": "running" if active else item.status.value,
            "blocks": [nodes.label_of(b.type) for b in item.blocks if b.enabled],
            "block_count": len(item.blocks),
            "counts": counts,
            "total": total,
            "done": done,
            "progress": round(done * 100 / total) if total else round(sum(s["progress"] for s in stages) / len(stages)) if stages else 0,
            "stages": stages,
            "stage_done": sum(s["status"] in {"success", "reused"} for s in stages),
            "stage_total": len(stages),
            "output_dir": str(item_output_dir(item, self.cfg, platform="graph")),
            "last_error": item.last_error,
            "last_step": item.last_step,
            "updated_at": item.updated_at,
            "running": active,
            "output": output_metrics,
            "current": current,
        }

    def _output_metrics(self, item: Item) -> dict[str, Any]:
        """Count durable outputs with a short cache for the 3-second poll."""
        stamp, cached = self._disk_cache.get(item.id, (0.0, {}))
        if time.time() - stamp < 8.0:
            return cached
        root = item_output_dir(item, self.cfg, platform="graph")
        groups = {
            "videos": {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"},
            "images": {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"},
            "audio": {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"},
            "texts": {".txt", ".srt", ".vtt", ".json", ".csv"},
        }
        result: dict[str, Any] = {
            "videos": 0, "images": 0, "audio": 0, "texts": 0,
            "files": 0, "bytes": 0, "path": str(root),
        }
        if root.is_dir():
            try:
                for path in root.rglob("*"):
                    if not path.is_file() or path.name.startswith("."):
                        continue
                    result["files"] += 1
                    try:
                        result["bytes"] += path.stat().st_size
                    except OSError:
                        pass
                    suffix = path.suffix.lower()
                    for name, suffixes in groups.items():
                        if suffix in suffixes:
                            result[name] += 1
                            break
            except OSError:
                pass
        self._disk_cache[item.id] = (time.time(), result)
        return result

    @staticmethod
    def _progress_detail(event: dict[str, Any]) -> str:
        completed, total = event.get("completed"), event.get("total")
        if completed is not None and total:
            return f"{completed}/{total}" + (f" · {event['detail_percent']}%" if event.get("detail_percent") is not None else "")
        percent = event.get("percent", event.get("pct"))
        if percent is not None:
            try:
                return f"{int(float(percent))}%"
            except (TypeError, ValueError):
                pass
        stage = str(event.get("stage") or event.get("platform") or "").strip()
        return stage or "Đang xử lý"

    def _current_work(self, item: Item) -> dict[str, Any] | None:
        block_by_id = {block.id: block for block in item.blocks}
        active: set[str] = set()
        latest: dict[str, Any] | None = None
        relevant = {
            "graph_node_waiting", "graph_node_start", "graph_node_done",
            "graph_node_skipped", "stage_start", "stage_task_start",
            "flow_task_assigned", "flow_progress", "voice_progress",
            "edit_progress", "graph_input_retry", "item_done",
        }
        for event in self.events(0, 1000):
            if event.get("item") != item.id:
                continue
            kind = str(event.get("type") or "")
            node_id = str(event.get("node") or "")
            if kind == "item_start":
                active.clear()
            elif kind in {"graph_node_start", "stage_start"} and node_id:
                active.add(node_id)
            elif kind in {"graph_node_done", "graph_node_skipped"} and node_id:
                active.discard(node_id)
            elif kind == "item_done":
                active.clear()
            if kind in relevant:
                latest = event
        if latest is None and not active:
            return None
        node_id = str((latest or {}).get("node") or (next(iter(active)) if active else ""))
        block = block_by_id.get(node_id)
        return {
            "node": node_id,
            "label": nodes.label_of(block.type) if block else str((latest or {}).get("platform") or "Đang xử lý"),
            "event": str((latest or {}).get("type") or "running"),
            "detail": self._progress_detail(latest or {}),
            "at": (latest or {}).get("at"),
            "active_nodes": list(active),
        }

    @staticmethod
    def _queue_job(job: dict[str, Any]) -> dict[str, Any]:
        row = dict(job)
        raw = row.get("params_json")
        if isinstance(raw, str):
            try:
                row["params"] = json.loads(raw or "{}")
            except json.JSONDecodeError:
                row["params"] = {}
        row.pop("params_json", None)
        return jsonable(row)

    def state(self) -> dict[str, Any]:
        items = self.db.list_items()
        profiles = self.db.list_profiles()
        jobs = self.db.list_youtube_jobs()[:200]
        channels = self.db.list_nurture_channels()
        with self._lock:
            batch = {
                "active": bool(self._batch_thread and self._batch_thread.is_alive()),
                "queued": len(self._batch_queue),
                "total": self._batch_total,
                "done": self._batch_done,
            }
        status_counts: dict[str, int] = {}
        for item in items:
            key = "running" if item.id in self.rt.running_items() else item.status.value
            status_counts[key] = status_counts.get(key, 0) + 1
        return {
            "ok": True,
            "server_time": time.time(),
            "uptime": int(time.time() - self._started_at),
            "host": __import__("socket").gethostname(),
            "gpm_online": self.rt.gpm_online(),
            "profile_backend_ready": self.rt.profile_backend_ready(),
            "running": self.rt.running_items(),
            "batch": batch,
            "status_counts": status_counts,
            "items": [self._item_summary(item) for item in items],
            "profiles": [jsonable(p) for p in profiles],
            "queue": [self._queue_job(job) for job in jobs],
            "nurture": {
                "enabled": bool(self.cfg.nurture.enabled),
                "channels": jsonable(channels),
            },
            "node_types": self.node_types(),
            "overview": {"items": len(items), "failed": sum(bool(i.last_error) for i in items),
                         "errors": [{"id": i.id, "name": i.name, "error": i.last_error} for i in items if i.last_error]},
            "event_seq": self._event_seq,
        }

    def item_detail(self, item_id: str) -> dict[str, Any]:
        item = self._find_item(item_id)
        tasks = self.db.list_tasks(item_id)
        item_events = [ev for ev in self.events(0, 1000) if ev.get("item") == item_id]
        return {
            **self._item_summary(item),
            "item": jsonable(item),
            "done_on_disk": item_has_completed_local_output(item, self.cfg),
            "tasks": [jsonable(task) for task in tasks[-500:]],
            "events": item_events[-500:],
            "nodes": [self._node_summary(item, block, item_events, include_rows=False)
                      for block in item.blocks],
        }

    def node_detail(self, item_id: str, node_id: str) -> dict[str, Any]:
        item = self._find_item(item_id)
        block = next((value for value in item.blocks if value.id == node_id), None)
        if block is None:
            raise RemoteError("Không tìm thấy node.", 404)
        item_events = [ev for ev in self.events(0, 1500) if ev.get("item") == item_id]
        return self._node_summary(item, block, item_events, include_rows=True)

    def _node_summary(self, item: Item, block: Block, item_events: list[dict[str, Any]],
                      *, include_rows: bool) -> dict[str, Any]:
        try:
            rows = load_persisted_node_rows(item, block, self.db, self.cfg)
        except Exception:  # noqa: BLE001 - monitoring must never stop the engine
            rows = []
        if not rows:
            try:
                rows = configured_input_rows(block)
            except Exception:  # noqa: BLE001
                rows = []
        events = [event for event in item_events
                  if str(event.get("node") or "") == block.id]
        status = "pending"
        detail = "Chưa chạy"
        total = len(rows)
        completed = sum(str(row.get("status") or "") in {
            "success", "done", "completed", "reused"} for row in rows)
        failed = sum(str(row.get("status") or "") == "failed" for row in rows)
        latest: dict[str, Any] | None = None
        for event in events:
            latest = event
            kind = str(event.get("type") or "")
            if kind == "graph_node_waiting":
                status, detail = "waiting", f"Chờ suất ({event.get('limit') or '?'})"
            elif kind in {"graph_node_start", "stage_start", "stage_task_start",
                          "flow_task_assigned", "flow_progress", "edit_progress",
                          "voice_progress"}:
                status, detail = "running", self._progress_detail(event)
            elif kind == "graph_input_retry":
                status, detail = "retry", "Đầu ra sai · đang thử lại"
            elif kind == "graph_node_done":
                status, detail = "success", "Hoàn tất"
            elif kind == "graph_node_skipped":
                status, detail = "reused", "Dùng kết quả có sẵn"
            elif kind in {"stage_task_error", "flow_blocked"} and event.get("final", True):
                status, detail = "failed", str(event.get("error") or event.get("reason") or "Thất bại")
            event_total = event.get("total")
            if event_total:
                try:
                    total = max(total, int(event_total))
                except (TypeError, ValueError):
                    pass
            event_completed = event.get("completed", event.get("done"))
            if event_completed is not None:
                try:
                    completed = max(completed, int(event_completed))
                except (TypeError, ValueError):
                    pass
        if not events and completed:
            status = "success" if not failed else "failed"
            detail = "Đã có kết quả trên đĩa"
        progress = 100 if status in {"success", "reused"} else round(completed * 100 / total) if total else 0
        payload = {
            "id": block.id, "type": block.type.value,
            "label": nodes.label_of(block.type),
            "category": getattr(nodes.attr(block.type, "category"), "value", "other"),
            "enabled": block.enabled, "x": block.x, "y": block.y,
            "params": jsonable(block.params),
            "inputs": nodes.input_labels(block), "outputs": nodes.output_labels(block),
            "status": status, "detail": detail, "completed": completed,
            "failed": failed, "total": total, "progress": min(100, progress),
            "last_event": latest,
        }
        if include_rows:
            payload["rows"] = jsonable(rows[-500:])
            payload["events"] = events[-300:]
        return payload

    def _find_item(self, item_id: str) -> Item:
        item = self.db.get_item(item_id)
        if item is None:
            raise RemoteError("Không tìm thấy mục.", 404)
        return item

    # -- running -------------------------------------------------------
    def run_item(self, item_id: str, *, fresh: bool = False) -> dict[str, Any]:
        self._submit_item(item_id, fresh=fresh)
        return {"ok": True, "item": item_id, "fresh": fresh}

    def _submit_item(self, item_id: str, *, fresh: bool = False) -> Future:
        item = self._find_item(item_id)
        with self._lock:
            if item_id in self.rt.running_items():
                raise RemoteError("Mục này đang chạy.", 409)
            if not self.rt.profile_backend_ready():
                raise RemoteError(
                    "Không có nguồn profile sẵn sàng. Hãy mở GPM Login hoặc bật Chrome Remote Debugging.",
                    409,
                )
            self.record({"type": "remote_run", "fresh": fresh, "name": item.name}, item_id)
            future = self.rt.submit_item(
                item,
                progress=lambda ev, iid=item_id: self.record(ev, iid),
                fresh=fresh,
            )
            self._futures[item_id] = future
            self._active_items[item_id] = item
            future.add_done_callback(lambda fut, iid=item_id: self._future_done(iid, fut))
        return future

    def _future_done(self, item_id: str, future: Future) -> None:
        with self._lock:
            self._futures.pop(item_id, None)
            self._active_items.pop(item_id, None)
        try:
            result = future.result()
            self.record({"type": "remote_future_done", "status": jsonable(result)}, item_id)
        except Exception as exc:  # noqa: BLE001
            self.record({"type": "remote_future_error", "error": str(exc)}, item_id)

    def cancel_item(self, item_id: str) -> dict[str, Any]:
        self._find_item(item_id)
        self.rt.cancel_item(item_id)
        self.record({"type": "remote_cancel"}, item_id)
        return {"ok": True}

    def run_all(self, item_ids: list[str] | None = None, *, fresh: bool = False,
                skip_completed: bool = True) -> dict[str, Any]:
        with self._lock:
            if self._batch_thread and self._batch_thread.is_alive():
                raise RemoteError("Một lượt chạy hàng loạt đang hoạt động.", 409)
            wanted = set(item_ids or [])
            candidates = [item for item in self.db.list_items()
                          if (not wanted or item.id in wanted)
                          and item.id not in self.rt.running_items()]
            if skip_completed:
                candidates = [item for item in candidates
                              if not item_has_completed_local_output(item, self.cfg)]
            if not candidates:
                raise RemoteError("Không có mục nào cần chạy.", 409)
            self._batch_cancel.clear()
            self._batch_queue = [item.id for item in candidates]
            self._batch_total = len(candidates)
            self._batch_done = 0
            self._batch_thread = threading.Thread(
                target=self._batch_worker,
                args=(fresh,), daemon=True, name="phutchot-remote-batch")
            self._batch_thread.start()
        self.record({"type": "batch_start", "total": len(candidates), "fresh": fresh})
        return {"ok": True, "queued": len(candidates)}

    def _batch_worker(self, fresh: bool) -> None:
        active: dict[str, Future] = {}
        try:
            self.rt.begin_run_all_vpn_session()
            limit = self.rt.max_parallel_items()
            if limit <= 0:
                limit = max(1, self._batch_total)
            while not self._batch_cancel.is_set():
                with self._lock:
                    queue = list(self._batch_queue)
                made_progress = False
                while queue and len(active) < limit and not self._batch_cancel.is_set():
                    item_id = queue.pop(0)
                    try:
                        # A completed Future can already have removed itself
                        # from _futures before submission returns.
                        active[item_id] = self._submit_item(item_id, fresh=fresh)
                        made_progress = True
                    except RemoteError as exc:
                        self.record({"type": "batch_skip", "error": str(exc)}, item_id)
                        with self._lock:
                            self._batch_done += 1
                    with self._lock:
                        if item_id in self._batch_queue:
                            self._batch_queue.remove(item_id)
                if not active and not queue:
                    break
                if active:
                    completed, _ = wait(list(active.values()), timeout=1, return_when=FIRST_COMPLETED)
                    for item_id, future in list(active.items()):
                        if future in completed or future.done():
                            active.pop(item_id, None)
                            with self._lock:
                                self._batch_done += 1
                            made_progress = True
                elif not made_progress:
                    time.sleep(1)
            if self._batch_cancel.is_set():
                for item_id in list(active):
                    self.rt.cancel_item(item_id)
                self.record({"type": "batch_cancelled"})
            else:
                self.record({"type": "batch_done", "total": self._batch_total})
        finally:
            self.rt.end_run_all_vpn_session()
            with self._lock:
                self._batch_queue.clear()

    def stop_all(self) -> dict[str, Any]:
        self._batch_cancel.set()
        running = self.rt.running_items()
        for item_id in running:
            self.rt.cancel_item(item_id)
        self.record({"type": "remote_stop_all", "count": len(running)})
        return {"ok": True, "cancelled": len(running)}

    # -- item CRUD -----------------------------------------------------
    def create_item(self, payload: dict[str, Any]) -> dict[str, Any]:
        template_id = str(payload.get("template_id") or "")
        if template_id:
            template = next((t for t in self.db.list_templates() if t.id == template_id), None)
            if template is None:
                raise RemoteError("Không tìm thấy mẫu.", 404)
            item = Item(
                name=str(payload.get("name") or template.name),
                blocks=copy.deepcopy(template.blocks), edges=copy.deepcopy(template.edges),
                retry_policy=copy.deepcopy(template.retry_policy),
            )
        else:
            item = Item(
                name=str(payload.get("name") or "Mục mới"),
                blocks=[Block(type=BlockType.PROMPT), Block(type=BlockType.GPT)],
            )
        self.db.upsert_item(item)
        self.record({"type": "item_created", "name": item.name}, item.id)
        return {"ok": True, "item": jsonable(item)}

    def update_item(self, item_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        current = self._find_item(item_id)
        raw = current.model_dump(mode="json")
        for key in ("name", "output_dir", "blocks", "edges", "retry_policy"):
            if key in payload:
                raw[key] = payload[key]
        raw["id"] = current.id
        try:
            item = Item.model_validate(raw)
        except Exception as exc:  # noqa: BLE001
            raise RemoteError(f"Dữ liệu sơ đồ không hợp lệ: {exc}") from exc
        if item_id in self.rt.running_items():
            active_item = self._active_items.get(item_id)
            if active_item is None:
                raise RemoteError("Mục đang chạy từ phiên cũ; đợi xong rồi hãy sửa.", 409)
            before = [(block.id, block.type.value, block.enabled) for block in current.blocks]
            after = [(block.id, block.type.value, block.enabled) for block in item.blocks]
            if (before != after or current.edges != item.edges or current.name != item.name
                    or current.output_dir != item.output_dir):
                raise RemoteError(
                    "Khi mục đang chạy chỉ sửa được tham số node; thêm/xóa/đổi loại/dây nối phải đợi xong.",
                    409,
                )
            active_by_id = {block.id: block for block in active_item.blocks}
            for block in item.blocks:
                if block.id in active_by_id:
                    active_by_id[block.id].params.clear()
                    active_by_id[block.id].params.update(copy.deepcopy(block.params))
        from app.ui.graph_editor import seed_library_default
        for block in item.blocks:
            seed_library_default(block, self.cfg)
        self.db.upsert_item(item)
        self._disk_cache.pop(item_id, None)
        self.record({"type": "item_updated", "name": item.name}, item.id)
        return {"ok": True, "item": jsonable(item)}

    def duplicate_item(self, item_id: str) -> dict[str, Any]:
        source = self._find_item(item_id)
        item = source.model_copy(deep=True)
        item.id = new_id("item")
        item.name = f"{source.name} — bản sao"
        item.status = ItemStatus.DRAFT
        item.created_at = item.updated_at = now()
        item.started_at = item.ended_at = None
        item.last_error = item.last_step = None
        block_ids: dict[str, str] = {}
        for block in item.blocks:
            old = block.id
            block.id = new_id("blk")
            block_ids[old] = block.id
        for edge in item.edges:
            edge.id = new_id("edge")
            edge.source = block_ids.get(edge.source, edge.source)
            edge.target = block_ids.get(edge.target, edge.target)
        self.db.upsert_item(item)
        self.record({"type": "item_duplicated", "source": item_id}, item.id)
        return {"ok": True, "item": jsonable(item)}

    def delete_item(self, item_id: str) -> dict[str, Any]:
        item = self._find_item(item_id)
        if item_id in self.rt.running_items():
            raise RemoteError("Không xóa mục đang chạy.", 409)
        self.db.delete_item(item_id)
        self.record({"type": "item_deleted", "name": item.name}, item_id)
        return {"ok": True}

    def reorder_items(self, item_ids: list[str]) -> dict[str, Any]:
        existing = {item.id for item in self.db.list_items()}
        ordered = [str(i) for i in item_ids if str(i) in existing]
        ordered += [item.id for item in self.db.list_items() if item.id not in ordered]
        self.db.set_item_order(ordered)
        return {"ok": True}

    def templates(self) -> list[dict[str, Any]]:
        return [jsonable(t) for t in self.db.list_templates()]

    # -- profiles / queue / nurture -----------------------------------
    def sync_profiles(self) -> dict[str, Any]:
        try:
            count = self.rt.pm.sync()
        except Exception as exc:  # noqa: BLE001
            raise RemoteError(f"Đồng bộ profile thất bại: {exc}", 502) from exc
        self.record({"type": "profiles_synced", "result": jsonable(count)})
        return {"ok": True, "result": jsonable(count)}

    def set_profile_roles(self, profile_id: str, roles: list[str]) -> dict[str, Any]:
        profile = self.db.get_profile(profile_id)
        if profile is None:
            raise RemoteError("Không tìm thấy profile.", 404)
        selected = normalize_profile_roles(roles)
        self.rt.pm.set_roles(profile_id, selected)
        self.cfg.roles.assign(profile.id, profile_roles_text(selected), profile.name)
        save_config(self.cfg)
        return {"ok": True, "roles": [role.value for role in selected]}

    def queue_action(self, job_id: str, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        job = self.db.get_youtube_job(job_id)
        if job is None:
            raise RemoteError("Không tìm thấy việc đăng.", 404)
        status = str(job.get("status") or "")
        if action in {"post-now", "defer", "retry"}:
            allowed = ("failed",) if action == "retry" else ("pending", "failed")
            if status not in allowed:
                raise RemoteError("Chỉ sửa lịch của việc đang chờ hoặc thất bại; không đăng lại việc đã xong.", 409)
            if action == "defer":
                try:
                    minutes = max(1, min(int(payload.get("minutes") or 30), 10080))
                except (ValueError, TypeError) as exc:
                    raise RemoteError("Số phút không hợp lệ.") from exc
                fields = dict(status="pending", run_at=max(float(job.get("run_at") or 0), now()) + minutes * 60)
            else:
                fields = dict(status="pending", run_at=now(), attempts=0, error="", started_at=None, ended_at=None)
            if not self.db.update_youtube_job_if_status(job_id, (status,), **fields):
                raise RemoteError("Việc vừa đổi trạng thái. Hãy tải lại hàng đợi.", 409)
        elif action == "delete":
            if status == "running":
                raise RemoteError("Không xóa việc đang đăng.", 409)
            if not self.db.delete_youtube_jobs(job_id=job_id, statuses=(status,)):
                raise RemoteError("Việc vừa đổi trạng thái. Hãy tải lại hàng đợi.", 409)
        else:
            raise RemoteError("Hành động hàng đợi không hợp lệ.", 404)
        self.record({"type": "queue_action", "action": action, "job": job_id})
        return {"ok": True}

    def set_nurture(self, enabled: bool) -> dict[str, Any]:
        self.cfg.nurture.enabled = bool(enabled)
        save_config(self.cfg)
        if enabled:
            self.rt.start_nurture(progress=lambda ev: self.record(ev, "__nurture__"))
        else:
            self.rt.stop_nurture()
        self.record({"type": "nurture_toggle", "enabled": enabled})
        return {"ok": True, "enabled": enabled}

    def log_tail(self, lines: int = 250) -> str:
        path = pathlib.Path(self.cfg.folders.ensure("logs")) / "app.log"
        if not path.exists():
            return ""
        # The log can be large; a bounded byte tail avoids loading all of it.
        with path.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 200_000))
            text = handle.read().decode("utf-8", errors="replace")
        return "\n".join(text.splitlines()[-max(1, min(lines, 1000)):])
