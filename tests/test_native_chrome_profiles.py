from __future__ import annotations

import json
import socket

import pytest

from app.core.config import AppConfig, NativeChromeConfig
from app.core.db import Database
from app.core.models import ProfileRecord
from app.gpm.models import Group
from app.gpm.profiles import ProfileManager
from app.native_chrome import (
    NATIVE_GROUP_ID, NativeChromeClient, NativeChromeNotReady, forget_profile_marker,
    native_profile_id,
)


def _user_data(tmp_path, *, current="Profile 3", name="e", others=None):
    root = tmp_path / "User Data"
    root.mkdir()
    info_cache = {current: {"name": name}, **(others or {})}
    for directory in info_cache:
        (root / directory).mkdir()
    (root / "Local State").write_text(json.dumps({
        "profile": {
            "last_used": current,
            "info_cache": info_cache,
        }
    }), encoding="utf-8")
    return root


def test_discovers_all_real_chrome_profiles_with_current_first(tmp_path):
    root = _user_data(
        tmp_path, others={"Profile 48": {"name": "đăng"}})
    client = NativeChromeClient(NativeChromeConfig(user_data_dir=str(root)))

    profiles = client.list_profiles()

    assert [profile.id for profile in profiles] == [
        native_profile_id("Profile 3"), native_profile_id("Profile 48")]
    assert profiles[0].name == "Chrome máy — e (Profile 3) — đang dùng"
    assert profiles[1].name == "Chrome máy — đăng (Profile 48)"
    assert profiles[0].group_id == NATIVE_GROUP_ID


def test_start_uses_the_permission_bridge_websocket_and_never_owns_chrome(
        tmp_path, monkeypatch):
    forget_profile_marker(native_profile_id("Profile 3"))
    root = _user_data(tmp_path)
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"fake")
    launched = []
    monkeypatch.setattr(
        "app.native_chrome.subprocess.Popen",
        lambda args, **kwargs: launched.append((args, kwargs)))
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]
    try:
        (root / "DevToolsActivePort").write_text(
            f"{port}\n/devtools/browser/permission-token\n", encoding="utf-8")
        client = NativeChromeClient(NativeChromeConfig(
            user_data_dir=str(root), executable=str(chrome)))

        payload = client.start(native_profile_id("Profile 3"))
        again = client.start(native_profile_id("Profile 3"))

        assert payload["websocket_debugging_url"] == (
            f"ws://127.0.0.1:{port}/devtools/browser/permission-token")
        assert payload["native_profile"] == "Profile 3"
        assert payload["native_marker_url"].startswith("file:///")
        assert ("native_profile_marker.html#phut-chot-profile=Profile%203&token="
                in payload["native_marker_url"])
        assert launched[0][0][1] == "--profile-directory=Profile 3"
        assert launched[0][0][2] == payload["native_marker_url"]
        assert again["native_marker_url"] == payload["native_marker_url"]
        assert len(launched) == 1
        assert client.close_profile(native_profile_id("Profile 3")) == {
            "native_profile_kept_open": True,
        }
    finally:
        listener.close()


def test_start_rejects_a_profile_directory_that_no_longer_exists(tmp_path):
    root = _user_data(tmp_path, current="Profile 48", name="đăng")
    client = NativeChromeClient(NativeChromeConfig(user_data_dir=str(root)))

    with pytest.raises(NativeChromeNotReady, match="Không còn thư mục"):
        client.start(native_profile_id("Profile 3"))


class _OnlyCurrentNativeBackend:
    def __init__(self, profile):
        self.profile = profile

    def list_groups(self):
        return [Group(id=NATIVE_GROUP_ID, name="Chrome máy")]

    def list_all_profiles(self):
        return [self.profile]


def test_sync_prunes_an_old_native_profile_after_chrome_switches(tmp_path):
    root = _user_data(tmp_path, current="Profile 48", name="đăng")
    native = NativeChromeClient(NativeChromeConfig(user_data_dir=str(root)))
    current = native.current_profile()
    db = Database(tmp_path / "app.db")
    db.upsert_profiles([ProfileRecord(
        id=native_profile_id("Profile 3"), name="old", group_id=NATIVE_GROUP_ID)])
    pm = ProfileManager(db, _OnlyCurrentNativeBackend(current), AppConfig())

    synced = pm.sync()

    ids = {profile.id for profile in synced}
    assert native_profile_id("Profile 48") in ids
    assert native_profile_id("Profile 3") not in ids
