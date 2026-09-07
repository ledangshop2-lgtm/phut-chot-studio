"""SQLite persistence (spec §18) — items, tasks (manifest §2), profiles.

Thread-safe via per-thread connections (UI thread + engine thread). Complex
fields (blocks, profile selectors) are stored as JSON; tasks use real columns
so the scheduler can query/aggregate by status cheaply.
"""
from __future__ import annotations

import csv
import json
import pathlib
import sqlite3
import threading
from typing import Any

from .models import (
    Block, Edge, Item, ItemStatus, ProfileRecord, ProfileRole, ProfileState,
    RetryPolicy, Task, TaskStatus, WorkflowTemplate, legacy_profile_role,
    normalize_profile_roles, new_id, now,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY, name TEXT, status TEXT,
  blocks_json TEXT, edges_json TEXT, retry_policy_json TEXT,
  output_dir TEXT,
  created_at REAL, updated_at REAL, started_at REAL, ended_at REAL,
  last_error TEXT, last_step TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, item_id TEXT, idx INTEGER, prompt TEXT,
  profile_id TEXT, platform TEXT, output_file TEXT, status TEXT,
  attempts INTEGER DEFAULT 0, cost REAL,
  started_at REAL, completed_at REAL, error TEXT,
  FOREIGN KEY(item_id) REFERENCES items(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_tasks_item ON tasks(item_id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(item_id, status);
CREATE TABLE IF NOT EXISTS profiles (
  id TEXT PRIMARY KEY, name TEXT, group_id TEXT, group_name TEXT,
  role TEXT, roles_json TEXT, state TEXT, tasks_done INTEGER DEFAULT 0, updated_at REAL
);
CREATE TABLE IF NOT EXISTS workflow_templates (
  id TEXT PRIMARY KEY, name TEXT NOT NULL,
  blocks_json TEXT, edges_json TEXT, retry_policy_json TEXT,
  created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_workflow_templates_name
  ON workflow_templates(name COLLATE NOCASE);
-- Hàng đợi đăng YouTube: node Đăng YouTube ghi việc vào đây rồi KẾT THÚC ngay,
-- nên mục workflow hoàn tất mà không phải chờ tới giờ đăng (§ node tách bạch).
CREATE TABLE IF NOT EXISTS youtube_jobs (
  id TEXT PRIMARY KEY, item_id TEXT, item_name TEXT, node_id TEXT,
  video_path TEXT, thumb_path TEXT, description TEXT, tags TEXT,
  params_json TEXT, run_at REAL, status TEXT,
  video_url TEXT, error TEXT, attempts INTEGER DEFAULT 0,
  created_at REAL, started_at REAL, ended_at REAL
);
CREATE INDEX IF NOT EXISTS idx_youtube_jobs_due ON youtube_jobs(status, run_at);
-- Nuôi kênh: mỗi dòng là MỘT KÊNH (một profile GPM) kèm nước + chủ đề được gán.
-- Bảng này không liên quan gì tới items/tasks — phần nuôi chạy song song, tách
-- hẳn khỏi sơ đồ node.
CREATE TABLE IF NOT EXISTS nurture_channels (
  id TEXT PRIMARY KEY, profile_id TEXT, profile_name TEXT,
  country TEXT, language TEXT, topic TEXT, enabled INTEGER DEFAULT 1,
  keywords_json TEXT, params_json TEXT,
  sessions_done INTEGER DEFAULT 0, videos_watched INTEGER DEFAULT 0,
  comments_posted INTEGER DEFAULT 0,
  next_run_at REAL, last_run_at REAL, last_error TEXT,
  created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_nurture_due ON nurture_channels(enabled, next_run_at);
CREATE TABLE IF NOT EXISTS nurture_log (
  id TEXT PRIMARY KEY, channel_id TEXT, at REAL, kind TEXT,
  video_id TEXT, title TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_nurture_log_at ON nurture_log(channel_id, at);
"""


class Database:
    def __init__(self, path: str | pathlib.Path) -> None:
        self.path = str(path)
        pathlib.Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.conn().executescript(SCHEMA)
        self._migrate()
        self.conn().commit()

    def _migrate(self) -> None:
        """Additive, idempotent column adds for DBs created before a field existed."""
        for table, col, decl in [
                ("items", "edges_json", "TEXT"),
                ("items", "last_error", "TEXT"),
                ("items", "last_step", "TEXT"),
                ("profiles", "roles_json", "TEXT"),
                # 1 = người dùng đã tự tay đặt vai trò cho profile này, kể cả
                # khi đặt thành RỖNG. Không có cột này thì "bỏ hết vai trò"
                # không phân biệt được với "chưa từng phân loại", và lượt đồng
                # bộ lúc khởi động gán lại vai trò theo bảng ánh xạ.
                ("profiles", "roles_pinned", "INTEGER DEFAULT 0"),
                # Vị trí thẻ trên lưới, do người dùng kéo thả mà thành. Để
                # trống nghĩa là "chưa từng sắp tay" -> xếp theo lúc tạo.
                ("items", "sort_index", "REAL")]:
            try:
                self.conn().execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise

    # -- connection --------------------------------------------------------
    def conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            # WAL + NORMAL là cặp tiêu chuẩn: mỗi commit không còn phải đợi đĩa
            # fsync xong. App ghi trạng thái tác vụ liên tục trong lúc chạy, nên
            # đây là khác biệt thấy được. Đánh đổi duy nhất là mất vài giao dịch
            # cuối nếu MÁY mất điện — app tự chết thì WAL vẫn nguyên vẹn.
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            self._local.conn = c
        return c

    def close(self) -> None:
        c = getattr(self._local, "conn", None)
        if c is not None:
            c.close()
            self._local.conn = None

    # -- items -------------------------------------------------------------
    def upsert_item(self, item: Item) -> None:
        item.updated_at = now()
        self.conn().execute(
            """INSERT INTO items (id,name,status,blocks_json,edges_json,
                 retry_policy_json,output_dir,created_at,updated_at,
                 started_at,ended_at,last_error,last_step)
               VALUES (:id,:name,:status,:blocks,:edges,:retry,
                 :output_dir,:created_at,:updated_at,:started_at,:ended_at,
                 :last_error,:last_step)
               ON CONFLICT(id) DO UPDATE SET
                 name=:name,status=:status,blocks_json=:blocks,edges_json=:edges,
                 retry_policy_json=:retry,output_dir=:output_dir,
                 updated_at=:updated_at,started_at=:started_at,ended_at=:ended_at,
                 last_error=:last_error,last_step=:last_step""",
            {
                "id": item.id, "name": item.name, "status": item.status.value,
                "blocks": json.dumps([b.model_dump(mode="json") for b in item.blocks]),
                "edges": json.dumps([e.model_dump(mode="json") for e in item.edges]),
                "retry": item.retry_policy.model_dump_json(),
                "output_dir": item.output_dir,
                "created_at": item.created_at, "updated_at": item.updated_at,
                "started_at": item.started_at, "ended_at": item.ended_at,
                "last_error": item.last_error, "last_step": item.last_step,
            },
        )
        self.conn().commit()

    def get_item(self, item_id: str) -> Item | None:
        row = self.conn().execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
        return _row_to_item(row) if row is not None else None

    def list_items(self) -> list[Item]:
        """Mục theo đúng thứ tự đang hiện trên lưới.

        ``sort_index`` là số nhỏ (0, 1, 2...) do lần kéo thả gần nhất ghi ra,
        còn ``created_at`` là mốc epoch — luôn lớn hơn nhiều. Nhờ chênh lệch đó,
        mục vừa tạo (chưa có sort_index) tự rơi xuống cuối lưới mà không cần
        đánh số lại cả danh sách.
        """
        rows = self.conn().execute(
            "SELECT * FROM items ORDER BY COALESCE(sort_index, created_at), created_at"
        ).fetchall()
        return [_row_to_item(r) for r in rows]

    def set_item_order(self, item_ids: list[str]) -> None:
        """Ghi lại thứ tự thẻ sau khi người dùng kéo thả.

        Không đụng tới ``updated_at``: đổi chỗ thẻ không phải là sửa nội dung
        mục, và chỗ khác đang dùng mốc đó để biết mục có gì thay đổi thật.
        """
        conn = self.conn()
        conn.executemany(
            "UPDATE items SET sort_index=? WHERE id=?",
            [(float(position), str(item_id))
             for position, item_id in enumerate(item_ids)])
        conn.commit()

    def set_item_status(self, item_id: str, status: ItemStatus,
                        started_at: float | None = None,
                        ended_at: float | None = None, *,
                        failure_reason: str | None = None,
                        failure_step: str | None = None,
                        clear_failure: bool = False) -> None:
        sets = ["status=?", "updated_at=?"]
        vals: list[Any] = [status.value, now()]
        if started_at is not None:
            sets.append("started_at=?"); vals.append(started_at)
        if ended_at is not None:
            sets.append("ended_at=?"); vals.append(ended_at)
        if clear_failure:
            sets.extend(["last_error=NULL", "last_step=NULL"])
        elif failure_reason is not None or failure_step is not None:
            sets.extend(["last_error=?", "last_step=?"])
            vals.extend([failure_reason or "", failure_step or ""])
        vals.append(item_id)
        self.conn().execute(f"UPDATE items SET {','.join(sets)} WHERE id=?", vals)
        self.conn().commit()

    def delete_item(self, item_id: str) -> None:
        """Xóa mục KÈM mọi thứ treo vào nó.

        Hàng đợi YouTube nằm ở bảng riêng và sống lâu hơn mục (node ghi việc rồi
        kết thúc ngay). Chỉ xóa hàng `items` thì các lượt đăng vẫn 'pending' và
        vòng quét nền vẫn mở profile đăng tiếp — xóa mục xong video vẫn lên kênh.
        """
        conn = self.conn()
        with conn:
            conn.execute("DELETE FROM youtube_jobs WHERE item_id=?", (item_id,))
            conn.execute("DELETE FROM tasks WHERE item_id=?", (item_id,))
            conn.execute("DELETE FROM items WHERE id=?", (item_id,))

    # -- reusable workflow templates --------------------------------------
    def upsert_template(self, template: WorkflowTemplate) -> None:
        template.updated_at = now()
        self.conn().execute(
            """INSERT INTO workflow_templates
                 (id,name,blocks_json,edges_json,retry_policy_json,created_at,updated_at)
               VALUES (:id,:name,:blocks,:edges,:retry,:created_at,:updated_at)
               ON CONFLICT(id) DO UPDATE SET
                 name=:name,blocks_json=:blocks,edges_json=:edges,
                 retry_policy_json=:retry,updated_at=:updated_at""",
            {
                "id": template.id, "name": template.name,
                "blocks": json.dumps([b.model_dump(mode="json") for b in template.blocks]),
                "edges": json.dumps([e.model_dump(mode="json") for e in template.edges]),
                "retry": template.retry_policy.model_dump_json(),
                "created_at": template.created_at, "updated_at": template.updated_at,
            },
        )
        self.conn().commit()

    def list_templates(self) -> list[WorkflowTemplate]:
        rows = self.conn().execute(
            "SELECT * FROM workflow_templates ORDER BY updated_at DESC, name COLLATE NOCASE"
        ).fetchall()
        return [_row_to_template(r) for r in rows]

    # -- youtube upload queue ---------------------------------------------
    def add_youtube_job(self, job: dict) -> str:
        """Ghi một lượt đăng vào hàng đợi, trả về id."""
        payload = dict(job)
        # id phải là uuid: nhiều video của cùng một node được xếp lịch trong
        # cùng một mili-giây nên mốc thời gian không đủ để phân biệt.
        payload.setdefault("id", new_id("ytj"))
        payload.setdefault("status", "pending")
        payload.setdefault("created_at", now())
        for key in ("item_id", "item_name", "node_id", "video_path", "thumb_path",
                    "description", "tags", "params_json", "video_url", "error"):
            payload.setdefault(key, "")
        for key in ("started_at", "ended_at"):
            payload.setdefault(key, None)
        payload.setdefault("run_at", now())
        payload.setdefault("attempts", 0)
        self.conn().execute(
            """INSERT INTO youtube_jobs (id,item_id,item_name,node_id,video_path,
                 thumb_path,description,tags,params_json,run_at,status,video_url,
                 error,attempts,created_at,started_at,ended_at)
               VALUES (:id,:item_id,:item_name,:node_id,:video_path,:thumb_path,
                 :description,:tags,:params_json,:run_at,:status,:video_url,
                 :error,:attempts,:created_at,:started_at,:ended_at)""",
            payload,
        )
        self.conn().commit()
        return payload["id"]

    def due_youtube_jobs(self, at: float | None = None) -> list[dict]:
        """Việc đã tới giờ đăng và chưa chạy, cũ trước."""
        rows = self.conn().execute(
            "SELECT * FROM youtube_jobs WHERE status='pending' AND run_at<=? "
            "ORDER BY run_at",
            (now() if at is None else at,),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_youtube_jobs(self, status: str | None = None) -> list[dict]:
        query = "SELECT * FROM youtube_jobs"
        args: tuple = ()
        if status:
            query += " WHERE status=?"
            args = (status,)
        query += " ORDER BY run_at DESC"
        return [dict(r) for r in self.conn().execute(query, args).fetchall()]

    def get_youtube_job(self, job_id: str) -> dict | None:
        """Bản ghi MỚI NHẤT của một việc; None nếu đã bị xoá khỏi hàng đợi."""
        row = self.conn().execute(
            "SELECT * FROM youtube_jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row is not None else None

    def youtube_job_exists(self, job_id: str) -> bool:
        """Việc còn trong hàng đợi không — dùng để phát hiện người dùng đã xóa."""
        row = self.conn().execute(
            "SELECT 1 FROM youtube_jobs WHERE id=?", (job_id,)).fetchone()
        return row is not None

    def delete_youtube_jobs(self, *, item_id: str | None = None,
                            job_id: str | None = None, node_id: str | None = None,
                            statuses: tuple[str, ...] | None = None) -> int:
        """Bỏ việc khỏi hàng đợi, trả về số dòng đã xóa.

        `statuses` để lọc: xóa cả mục thì quét sạch, còn xóa một node trong sơ đồ
        thì chỉ hủy việc CHƯA ĐĂNG — mục vẫn còn nên lịch sử video đã lên kênh
        (kèm link) phải giữ lại.
        """
        where, args = [], []
        if job_id:
            where.append("id=?"); args.append(job_id)
        if item_id:
            where.append("item_id=?"); args.append(item_id)
        if node_id:
            where.append("node_id=?"); args.append(node_id)
        if not where:
            return 0
        if statuses:
            where.append(f"status IN ({','.join('?' * len(statuses))})")
            args.extend(statuses)
        cur = self.conn().execute(
            f"DELETE FROM youtube_jobs WHERE {' AND '.join(where)}", args)
        self.conn().commit()
        return int(cur.rowcount or 0)

    def update_youtube_job_if_status(self, job_id: str, statuses, **fields) -> bool:
        """Sửa một việc CHỈ KHI nó còn ở một trong *statuses*; True nếu đã sửa.

        Vòng đăng nền đổi ``status`` sau lưng cửa sổ hàng đợi. Đọc một nhịp rồi
        ghi ở nhịp sau là có khe: việc vừa chuyển sang "đang đăng" thì bản ghi
        mới đã nằm trong tay trình duyệt, sửa lúc đó là đổi kênh của một lượt
        đăng đang chạy. Đặt điều kiện ngay trong câu UPDATE thì không còn khe nào.
        """
        if not fields:
            return False
        wanted = [str(value) for value in statuses]
        if not wanted:
            return False
        sets = ", ".join(f"{key}=:{key}" for key in fields)
        marks = ",".join(f":status_{index}" for index in range(len(wanted)))
        args = {**fields, "id": job_id}
        args.update({f"status_{index}": value
                     for index, value in enumerate(wanted)})
        cursor = self.conn().execute(
            f"UPDATE youtube_jobs SET {sets} "
            f"WHERE id=:id AND status IN ({marks})", args)
        self.conn().commit()
        return cursor.rowcount > 0

    def update_youtube_job(self, job_id: str, **fields) -> None:
        if not fields:
            return
        sets = ", ".join(f"{key}=:{key}" for key in fields)
        self.conn().execute(
            f"UPDATE youtube_jobs SET {sets} WHERE id=:id", {**fields, "id": job_id})
        self.conn().commit()

    # -- nuôi kênh ---------------------------------------------------------
    def upsert_nurture_channel(self, channel: dict) -> str:
        payload = dict(channel)
        payload.setdefault("id", new_id("nch"))
        payload.setdefault("created_at", now())
        payload["updated_at"] = now()
        for key in ("profile_id", "profile_name", "country", "language", "topic",
                    "keywords_json", "params_json", "last_error"):
            payload.setdefault(key, "")
        payload.setdefault("enabled", 1)
        for key in ("sessions_done", "videos_watched", "comments_posted"):
            payload.setdefault(key, 0)
        for key in ("next_run_at", "last_run_at"):
            payload.setdefault(key, None)
        self.conn().execute(
            """INSERT INTO nurture_channels (id,profile_id,profile_name,country,
                 language,topic,enabled,keywords_json,params_json,sessions_done,
                 videos_watched,comments_posted,next_run_at,last_run_at,last_error,
                 created_at,updated_at)
               VALUES (:id,:profile_id,:profile_name,:country,:language,:topic,
                 :enabled,:keywords_json,:params_json,:sessions_done,:videos_watched,
                 :comments_posted,:next_run_at,:last_run_at,:last_error,
                 :created_at,:updated_at)
               ON CONFLICT(id) DO UPDATE SET
                 profile_id=:profile_id, profile_name=:profile_name,
                 country=:country, language=:language, topic=:topic,
                 enabled=:enabled, keywords_json=:keywords_json,
                 params_json=:params_json, updated_at=:updated_at""",
            payload,
        )
        self.conn().commit()
        return payload["id"]

    def list_nurture_channels(self, *, enabled_only: bool = False) -> list[dict]:
        query = "SELECT * FROM nurture_channels"
        if enabled_only:
            query += " WHERE enabled=1"
        query += " ORDER BY profile_name COLLATE NOCASE"
        return [dict(r) for r in self.conn().execute(query).fetchall()]

    def update_nurture_channel(self, channel_id: str, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = now()
        sets = ", ".join(f"{key}=:{key}" for key in fields)
        self.conn().execute(
            f"UPDATE nurture_channels SET {sets} WHERE id=:id",
            {**fields, "id": channel_id})
        self.conn().commit()

    def bump_nurture_counters(self, channel_id: str, *, videos: int = 0,
                              comments: int = 0, sessions: int = 0) -> None:
        """Cộng dồn bằng SQL chứ không đọc-sửa-ghi: vòng nuôi chạy nhiều kênh
        song song trên cùng một DB, đọc rồi ghi đè sẽ nuốt mất số của kênh kia."""
        self.conn().execute(
            "UPDATE nurture_channels SET videos_watched=videos_watched+?,"
            " comments_posted=comments_posted+?, sessions_done=sessions_done+?,"
            " updated_at=? WHERE id=?",
            (int(videos), int(comments), int(sessions), now(), channel_id))
        self.conn().commit()

    def delete_nurture_channel(self, channel_id: str) -> None:
        self.conn().execute("DELETE FROM nurture_channels WHERE id=?", (channel_id,))
        self.conn().execute("DELETE FROM nurture_log WHERE channel_id=?", (channel_id,))
        self.conn().commit()

    def add_nurture_log(self, channel_id: str, kind: str, *, video_id: str = "",
                        title: str = "", detail: str = "") -> str:
        row_id = new_id("nlg")
        self.conn().execute(
            "INSERT INTO nurture_log (id,channel_id,at,kind,video_id,title,detail)"
            " VALUES (?,?,?,?,?,?,?)",
            (row_id, channel_id, now(), kind, video_id, title[:200], detail[:500]))
        self.conn().commit()
        return row_id

    def list_nurture_log(self, channel_id: str | None = None,
                         limit: int = 200) -> list[dict]:
        query = "SELECT * FROM nurture_log"
        args: tuple = ()
        if channel_id:
            query += " WHERE channel_id=?"
            args = (channel_id,)
        query += " ORDER BY at DESC LIMIT ?"
        return [dict(r) for r in self.conn().execute(query, (*args, int(limit))).fetchall()]

    def get_template_by_name(self, name: str) -> WorkflowTemplate | None:
        row = self.conn().execute(
            "SELECT * FROM workflow_templates WHERE name=? COLLATE NOCASE LIMIT 1",
            (name.strip(),),
        ).fetchone()
        return _row_to_template(row) if row else None

    def delete_template(self, template_id: str) -> None:
        self.conn().execute("DELETE FROM workflow_templates WHERE id=?", (template_id,))
        self.conn().commit()

    # -- tasks -------------------------------------------------------------
    def add_tasks(self, tasks: list[Task]) -> None:
        conn = self.conn()
        with conn:
            conn.executemany(
                """INSERT OR REPLACE INTO tasks
                   (id,item_id,idx,prompt,profile_id,platform,output_file,status,
                    attempts,cost,started_at,completed_at,error)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                [(t.id, t.item_id, t.index, t.prompt, t.profile_id, t.platform,
                  t.output_file, t.status.value, t.attempts, t.cost,
                  t.started_at, t.completed_at, t.error) for t in tasks],
            )

    def update_task(self, task: Task) -> None:
        self.conn().execute(
            """UPDATE tasks SET prompt=?,profile_id=?,platform=?,output_file=?,
                 status=?,attempts=?,cost=?,started_at=?,completed_at=?,error=?
               WHERE id=?""",
            (task.prompt, task.profile_id, task.platform, task.output_file,
             task.status.value, task.attempts, task.cost, task.started_at,
             task.completed_at, task.error, task.id),
        )
        self.conn().commit()

    def list_tasks(self, item_id: str,
                   statuses: list[TaskStatus] | None = None) -> list[Task]:
        if statuses:
            ph = ",".join("?" * len(statuses))
            rows = self.conn().execute(
                f"SELECT * FROM tasks WHERE item_id=? AND status IN ({ph}) ORDER BY idx",
                (item_id, *[s.value for s in statuses])).fetchall()
        else:
            rows = self.conn().execute(
                "SELECT * FROM tasks WHERE item_id=? ORDER BY idx", (item_id,)).fetchall()
        return [_row_to_task(r) for r in rows]

    def delete_tasks(self, item_id: str) -> None:
        """Remove persisted tasks when a workflow now produces different inputs."""
        self.conn().execute("DELETE FROM tasks WHERE item_id=?", (item_id,))
        self.conn().commit()

    def count_by_status(self, item_id: str) -> dict[str, int]:
        rows = self.conn().execute(
            "SELECT status, COUNT(*) c FROM tasks WHERE item_id=? GROUP BY status",
            (item_id,)).fetchall()
        return {r["status"]: r["c"] for r in rows}

    # -- profiles ----------------------------------------------------------
    def upsert_profiles(self, profiles: list[ProfileRecord]) -> None:
        self.conn().executemany(
            """INSERT INTO profiles (id,name,group_id,group_name,role,roles_json,
                 roles_pinned,state,tasks_done,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, group_id=excluded.group_id,
                 group_name=excluded.group_name, updated_at=excluded.updated_at""",
            [(p.id, p.name, p.group_id, p.group_name, p.role.value,
              json.dumps(sorted(role.value for role in p.roles)),
              1 if p.roles_pinned else 0,
              p.state.value, p.tasks_done, now()) for p in profiles],
        )
        self.conn().commit()

    def list_profiles(self, role: ProfileRole | None = None,
                      state: ProfileState | None = None) -> list[ProfileRecord]:
        q, vals = "SELECT * FROM profiles", []
        conds = []
        if state:
            conds.append("state=?"); vals.append(state.value)
        if conds:
            q += " WHERE " + " AND ".join(conds)
        rows = self.conn().execute(q + " ORDER BY name", vals).fetchall()
        profiles = [_row_to_profile(r) for r in rows]
        if role:
            if role == ProfileRole.MIXED:
                profiles = [profile for profile in profiles
                            if profile.role == ProfileRole.MIXED]
            elif role == ProfileRole.UNCLASSIFIED:
                profiles = [profile for profile in profiles if not profile.roles]
            else:
                profiles = [profile for profile in profiles if profile.supports(role)]
        return profiles

    def set_profile_state(self, profile_id: str, state: ProfileState) -> None:
        self.conn().execute("UPDATE profiles SET state=?, updated_at=? WHERE id=?",
                            (state.value, now(), profile_id))
        self.conn().commit()

    def set_profile_role(self, profile_id: str, role: ProfileRole,
                         *, pinned: bool = True) -> None:
        self.set_profile_roles(profile_id, normalize_profile_roles(role),
                               pinned=pinned)

    def set_profile_roles(self, profile_id: str, roles, *,
                          pinned: bool = True) -> None:
        """Đặt vai trò cho profile.

        ``pinned=True`` (mặc định) nghĩa là NGƯỜI DÙNG tự tay đặt — kể cả khi
        đặt thành rỗng, và chính chỗ rỗng đó mới cần đánh dấu: ``sync`` phải
        giữ nguyên thay vì gán lại theo bảng ánh xạ. Chỉ hai chỗ tự động phân
        loại (``ProfileManager.sync`` và ``reclassify_all``) mới truyền
        ``pinned=False``.
        """
        selected = normalize_profile_roles(roles)
        legacy = legacy_profile_role(selected)
        self.conn().execute(
            "UPDATE profiles SET role=?, roles_json=?, roles_pinned=?, "
            "updated_at=? WHERE id=?",
            (legacy.value, json.dumps(sorted(role.value for role in selected)),
             1 if pinned else 0, now(), profile_id))
        self.conn().commit()

    def get_profile(self, profile_id: str) -> ProfileRecord | None:
        row = self.conn().execute("SELECT * FROM profiles WHERE id=?",
                                  (profile_id,)).fetchone()
        return _row_to_profile(row) if row else None

    def delete_profile(self, profile_id: str) -> None:
        self.conn().execute("DELETE FROM profiles WHERE id=?", (profile_id,))
        self.conn().commit()

    def bump_tasks_done(self, profile_id: str) -> None:
        self.conn().execute(
            "UPDATE profiles SET tasks_done=tasks_done+1, updated_at=? WHERE id=?",
            (now(), profile_id))
        self.conn().commit()

    # -- manifest export (§2) ---------------------------------------------
    def export_manifest(self, item_id: str, path: str | pathlib.Path,
                        fmt: str = "csv") -> pathlib.Path:
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tasks = self.list_tasks(item_id)
        cols = ["index", "prompt", "profile_id", "platform", "output_file",
                "status", "attempts", "completed_at", "error"]
        if fmt == "json":
            path.write_text(json.dumps(
                [{c: getattr(t, c) if c != "status" else t.status.value for c in cols}
                 for t in tasks], indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            with path.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["STT", "Prompt", "Profile", "Platform", "Output",
                            "Status", "Attempts", "Completed", "Error"])
                for t in tasks:
                    w.writerow([t.index, t.prompt, t.profile_id, t.platform,
                                t.output_file, t.status.value, t.attempts,
                                t.completed_at, t.error])
        return path


# --- row -> model ---------------------------------------------------------

def _row_to_item(row) -> Item:
    raw_edges = row["edges_json"] if "edges_json" in row.keys() else None
    return Item(
        id=row["id"], name=row["name"], status=ItemStatus(row["status"]),
        blocks=[Block.model_validate(b) for b in json.loads(row["blocks_json"] or "[]")],
        edges=[Edge.model_validate(e) for e in json.loads(raw_edges or "[]")],
        retry_policy=RetryPolicy.model_validate_json(row["retry_policy_json"] or "{}"),
        output_dir=row["output_dir"],
        created_at=row["created_at"], updated_at=row["updated_at"],
        started_at=row["started_at"], ended_at=row["ended_at"],
        last_error=row["last_error"], last_step=row["last_step"],
    )


def _row_to_template(row) -> WorkflowTemplate:
    return WorkflowTemplate(
        id=row["id"], name=row["name"],
        blocks=[Block.model_validate(b) for b in json.loads(row["blocks_json"] or "[]")],
        edges=[Edge.model_validate(e) for e in json.loads(row["edges_json"] or "[]")],
        retry_policy=RetryPolicy.model_validate_json(row["retry_policy_json"] or "{}"),
        created_at=row["created_at"], updated_at=row["updated_at"],
    )


def _row_to_task(row) -> Task:
    return Task(
        id=row["id"], item_id=row["item_id"], index=row["idx"], prompt=row["prompt"],
        profile_id=row["profile_id"], platform=row["platform"],
        output_file=row["output_file"], status=TaskStatus(row["status"]),
        attempts=row["attempts"], cost=row["cost"], started_at=row["started_at"],
        completed_at=row["completed_at"], error=row["error"],
    )


def _row_to_profile(row) -> ProfileRecord:
    try:
        raw_roles = json.loads(row["roles_json"] or "[]")
    except (ValueError, TypeError):
        raw_roles = []
    # Hàng có từ trước lần thêm cột thì không có khoá này.
    pinned = row["roles_pinned"] if "roles_pinned" in row.keys() else 0
    return ProfileRecord(
        id=row["id"], name=row["name"], group_id=row["group_id"],
        group_name=row["group_name"], role=ProfileRole(row["role"]), roles=raw_roles,
        roles_pinned=bool(pinned),
        state=ProfileState(row["state"]), tasks_done=row["tasks_done"],
    )
