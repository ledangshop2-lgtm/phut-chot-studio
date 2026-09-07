"""Typed models for GPM Login API responses.

Field sets are taken from the live v1 API (GPMLoginGlobal v5.0.5). Unknown
fields are ignored so a GPM update that adds fields will not break parsing.
"""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class Browser(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    version: str | None = None


class Profile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    group_id: str | None = None
    storage_path: str | None = None
    raw_proxy: str = ""
    browser: Browser | None = None
    os: str | None = None
    note: str = ""
    created_at: str | None = None
    updated_at: str | None = None
    tags: list = []


class Group(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    sort_order: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
