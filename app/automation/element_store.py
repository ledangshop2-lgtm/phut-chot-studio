"""Verified-element store (spec §15) + a safe resolver (spec §15/§16).

The store keeps, per platform, the selectors we have *actually verified* on
the live UI, each with fallbacks and the metadata the spec requires (role,
label, UI version and test date). The resolver tries the
selectors in priority order and, if none match under the required
conditions, raises ElementNotVerified — it never clicks blindly.

The data models are framework-agnostic (plain pydantic). Only `build_locator`
and `resolve_async` touch Playwright, using the async API the runtime engine
runs on.
"""
from __future__ import annotations

import pathlib
from typing import Any, Literal

from pydantic import BaseModel, Field

Strategy = Literal["css", "testid", "id", "xpath", "text", "role", "placeholder"]


class Selector(BaseModel):
    strategy: Strategy = "css"
    value: str
    name: str | None = None   # for role: accessible name
    exact: bool = False       # for text/role name matching


class ElementSpec(BaseModel):
    name: str
    description: str = ""
    selectors: list[Selector] = Field(default_factory=list)
    role: str | None = None
    label: str | None = None
    require_visible: bool = True
    require_enabled: bool = False
    # True when the element only exists in a particular runtime state
    # (e.g. send-button after typing, stop-button while generating).
    state_dependent: bool = False
    ui_version: str | None = None
    tested_at: str | None = None
    verified: bool = False
    notes: str = ""


class PlatformElements(BaseModel):
    platform: str
    entry_url: str | None = None
    ui_version: str | None = None
    tested_at: str | None = None
    elements: dict[str, ElementSpec] = Field(default_factory=dict)


class ElementNotVerified(RuntimeError):
    """Raised when no verified selector resolves — automation must STOP."""

    def __init__(self, platform: str, name: str, tried: list[str]) -> None:
        super().__init__(
            f"[{platform}] element {name!r} did not match any verified selector. "
            f"Tried: {tried}. Refusing to act to avoid a wrong click (spec §15)."
        )
        self.platform = platform
        self.name = name
        self.tried = tried


class ElementStore:
    def __init__(self, base_dir: str | pathlib.Path | None = None) -> None:
        if base_dir is None:
            base_dir = pathlib.Path(__file__).resolve().parents[2] / "data" / "elements"
        self.base_dir = pathlib.Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def path(self, platform: str) -> pathlib.Path:
        return self.base_dir / f"{platform}.json"

    def load(self, platform: str) -> PlatformElements:
        p = self.path(platform)
        if not p.exists():
            return PlatformElements(platform=platform)
        return PlatformElements.model_validate_json(p.read_text(encoding="utf-8"))


# --- Playwright resolution -----------------------------------------------

def build_locator(page: Any, sel: Selector) -> Any:
    s = sel.strategy
    if s == "testid":
        return page.locator(f'[data-testid="{sel.value}"]')
    if s == "id":
        return page.locator(f"#{sel.value}")
    if s == "xpath":
        return page.locator(f"xpath={sel.value}")
    if s == "placeholder":
        return page.get_by_placeholder(sel.value, exact=sel.exact)
    if s == "text":
        return page.get_by_text(sel.value, exact=sel.exact)
    if s == "role":
        if sel.name:
            return page.get_by_role(sel.value, name=sel.name, exact=sel.exact)
        return page.get_by_role(sel.value)
    return page.locator(sel.value)  # css


async def resolve_async(page: Any, spec: ElementSpec, *, platform: str = "?",
                        index: int = 0) -> Any:
    """Return the first Playwright Locator that matches under the spec's
    conditions, or raise ElementNotVerified. Never guesses."""
    tried: list[str] = []
    for sel in spec.selectors:
        label = f"{sel.strategy}:{sel.value}"
        try:
            loc = build_locator(page, sel).nth(index)
            if await loc.count() < 1:
                tried.append(f"{label} (0 matches)")
                continue
            if spec.require_visible:
                if not await loc.is_visible():
                    tried.append(f"{label} (hidden)")
                    continue
                try:
                    box = await loc.bounding_box()
                    if box is not None and (box.get("width", 0) <= 1 or box.get("height", 0) <= 1):
                        tried.append(f"{label} (0-size)")
                        continue
                except Exception:  # noqa: BLE001
                    pass
            if spec.require_enabled and not await loc.is_enabled():
                tried.append(f"{label} (disabled)")
                continue
            return loc
        except Exception as exc:  # noqa: BLE001
            tried.append(f"{label} (error: {type(exc).__name__})")
    raise ElementNotVerified(platform, spec.name, tried)


async def try_resolve_async(page: Any, spec: ElementSpec, *, platform: str = "?",
                            index: int = 0) -> Any | None:
    """Like resolve_async() but returns None instead of raising (state probes)."""
    try:
        return await resolve_async(page, spec, platform=platform, index=index)
    except ElementNotVerified:
        return None
