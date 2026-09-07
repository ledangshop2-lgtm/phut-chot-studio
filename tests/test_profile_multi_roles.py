from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import (
    PLATFORM_PROFILE_ROLES, ProfileRecord, ProfileRole,
)
from app.engine.executor import WorkflowExecutor
from app.ui.profile_panel import ProfilePanel, _RoleChecks


def test_legacy_mixed_role_expands_to_all_platform_checkboxes():
    profile = ProfileRecord(id="p1", role=ProfileRole.MIXED)

    assert profile.roles == set(PLATFORM_PROFILE_ROLES)
    assert profile.supports(ProfileRole.GPT)
    assert profile.supports(ProfileRole.CLAUDE)
    assert profile.supports(ProfileRole.FLOW)


def test_custom_role_combination_round_trips_through_database(tmp_path):
    db = Database(tmp_path / "profiles.db")
    db.upsert_profiles([ProfileRecord(
        id="p1", name="GPT va Claude",
        roles={ProfileRole.GPT, ProfileRole.CLAUDE})])

    loaded = db.get_profile("p1")

    assert loaded.roles == {ProfileRole.GPT, ProfileRole.CLAUDE}
    assert [p.id for p in db.list_profiles(role=ProfileRole.GPT)] == ["p1"]
    assert [p.id for p in db.list_profiles(role=ProfileRole.CLAUDE)] == ["p1"]
    assert db.list_profiles(role=ProfileRole.FLOW) == []


def test_old_database_single_role_column_is_migrated_without_data_loss(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE profiles (id TEXT PRIMARY KEY, name TEXT, group_id TEXT, "
        "group_name TEXT, role TEXT, state TEXT, tasks_done INTEGER, updated_at REAL)")
    conn.execute(
        "INSERT INTO profiles VALUES (?,?,?,?,?,?,?,?)",
        ("old", "Old all", None, None, "mixed", "free", 0, 1.0))
    conn.commit()
    conn.close()

    profile = Database(path).get_profile("old")

    assert profile.roles == set(PLATFORM_PROFILE_ROLES)


class _AlwaysFreeProfiles:
    def acquire(self, _profile_id):
        return True

    def release(self, _profile_id, **_kwargs):
        pass


def test_scheduler_uses_every_individually_checked_role(tmp_path):
    cfg = AppConfig()
    db = Database(tmp_path / "roles.db")
    db.upsert_profiles([
        ProfileRecord(id="p-gc", name="GPT Claude",
                      roles={ProfileRole.GPT, ProfileRole.CLAUDE}),
        ProfileRecord(id="p-gf", name="GPT Flow",
                      roles={ProfileRole.GPT, ProfileRole.FLOW}),
    ])
    executor = WorkflowExecutor(
        db, None, _AlwaysFreeProfiles(), cfg, store=None)
    # Graph mode shares/locks each physical profile once, while platform pools
    # may ask for the same profile through several checked roles.
    executor._begin_graph_profiles()

    assert {p.id for p in executor._resolve_pool("gpt")} == {"p-gc", "p-gf"}
    assert {p.id for p in executor._resolve_pool("claude")} == {"p-gc"}
    assert executor._resolve_pool("gemini") == []
    assert {p.id for p in executor._resolve_flow_pool()} == {"p-gf"}


def test_checkbox_widget_allows_arbitrary_role_combinations():
    app = QApplication.instance() or QApplication([])
    changed = []
    widget = _RoleChecks(
        {ProfileRole.GPT, ProfileRole.FLOW},
        on_change=lambda roles: changed.append(roles))

    assert widget.checkbox(ProfileRole.GPT).isChecked()
    assert widget.checkbox(ProfileRole.FLOW).isChecked()
    assert not widget.checkbox(ProfileRole.CLAUDE).isChecked()

    widget.checkbox(ProfileRole.CLAUDE).setChecked(True)
    app.processEvents()

    assert changed[-1] == {
        ProfileRole.GPT, ProfileRole.CLAUDE, ProfileRole.FLOW}
    widget.close()


class _PanelProfileManager:
    def __init__(self, db):
        self.db = db
        self.saved = []

    def set_roles(self, profile_id, roles):
        self.saved.append((profile_id, set(roles)))
        self.db.set_profile_roles(profile_id, roles)


def test_profile_panel_persists_multiple_checked_roles(tmp_path, monkeypatch):
    monkeypatch.setattr("app.ui.profile_panel.save_config", lambda _cfg: None)
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig()
    db = Database(tmp_path / "panel.db")
    db.upsert_profiles([ProfileRecord(
        id="p1", name="Profile 1", roles={ProfileRole.GPT})])
    pm = _PanelProfileManager(db)
    panel = ProfilePanel(pm, db, cfg)
    checks = panel.table.cellWidget(0, 4)

    checks.checkbox(ProfileRole.CLAUDE).setChecked(True)
    checks.checkbox(ProfileRole.FLOW).setChecked(True)
    app.processEvents()

    assert db.get_profile("p1").roles == {
        ProfileRole.GPT, ProfileRole.CLAUDE, ProfileRole.FLOW}
    # Ánh xạ ghi theo ID, không theo tên: tên profile đổi được, id thì
    # không. Xem tests/test_profile_roles_stay_off.py.
    assert cfg.roles.by_profile == {"p1": "gpt, claude, flow"}
    panel.close()
