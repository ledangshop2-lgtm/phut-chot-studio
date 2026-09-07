"""Hợp đồng vào/ra giữa các node (§11) và chỗ tính thư mục lưu của một mục.

Hợp đồng của TỪNG loại node giờ nằm trong chính file node ở ``app/nodes/``;
file này chỉ còn phần dùng chung cho cả sơ đồ (kiểm tra nối sai, quyết định
chạy bằng engine sơ đồ hay đường tuyến tính cũ, thư mục lưu) cộng với mấy tên
cũ được export lại để phần còn lại của app khỏi phải đổi import.
"""
from __future__ import annotations

import pathlib
import re

from app import nodes
from app.core.models import Block, Item
from app.nodes.spec import DataKind
from app.nodes.filter import filter_list
from app.nodes.split import split_text

# (bộ kiểu nhận vào, kiểu xuất ra) của từng loại node — dựng từ registry.
BLOCK_IO: dict = nodes.io_map()

# Node xuất ẢNH THẬT trên mỗi cổng ra thay vì file văn bản.
produces_images = nodes.produces_images

_PLATFORM_BLOCKS = nodes.types_where(lambda spec: spec.is_platform)
# Node mà chỉ cần có mặt là phải chạy bằng engine sơ đồ.
_GRAPH_ONLY_BLOCKS = nodes.types_where(lambda spec: spec.graph_only)
_BRANCHABLE_BLOCKS = nodes.types_where(lambda spec: spec.branchable)


def _compatible(prev: DataKind, accepts: set[DataKind]) -> bool:
    if DataKind.ANY in accepts or prev in accepts or prev == DataKind.NONE:
        return True
    # a list flows into a per-item block (fan-out); a single value into a list block
    if prev == DataKind.TEXT_LIST and DataKind.TEXT in accepts:
        return True
    if prev == DataKind.TEXT and DataKind.TEXT_LIST in accepts:
        return True
    return False


def validate_pipeline(item: Item) -> list[str]:
    """Return human-readable incompatibility warnings (§11), empty if OK."""
    warnings: list[str] = []
    prev = DataKind.NONE
    for b in [x for x in item.blocks if x.enabled]:
        accepts, out = BLOCK_IO.get(b.type, ({DataKind.ANY}, DataKind.ANY))
        if not _compatible(prev, accepts):
            warnings.append(
                f"Khối '{b.type.value}' nhận {sorted(k.value for k in accepts)} "
                f"nhưng bước trước tạo ra '{prev.value}'.")
        prev = out
    return warnings


def uses_branched_graph(item: Item) -> bool:
    """Return True when canvas edges describe a real fan-out/fan-in graph.

    The graph editor also seeds a simple one-to-one chain for old workflows;
    that chain is intentionally not considered a branched graph.
    """
    enabled = {block.id: block for block in item.blocks if block.enabled}
    edges = [edge for edge in item.edges
             if edge.source in enabled and edge.target in enabled]
    if not edges:
        return False
    if any(edge.source_port > 0 or edge.target_port > 0 for edge in edges):
        return True
    # Node khai ``graph_only`` chỉ chạy được bằng engine sơ đồ. Có mặt một cái
    # là bắt buộc dùng engine đó, kể cả khi sơ đồ là chuỗi một-một.
    if any(block.type in _GRAPH_ONLY_BLOCKS for block in enabled.values()):
        return True
    for block in enabled.values():
        if block.type not in _BRANCHABLE_BLOCKS:
            continue
        outputs = block.params.get("outputs") or []
        if len(outputs) > 1:
            return True
        # Image outputs are real files, not prompt text, so they must never run
        # through the legacy linear pipeline (which passes values on as prompts).
        if produces_images(block):
            return True
    out_degree: dict[str, int] = {}
    in_degree: dict[str, int] = {}
    for edge in edges:
        out_degree[edge.source] = out_degree.get(edge.source, 0) + 1
        in_degree[edge.target] = in_degree.get(edge.target, 0) + 1
    if (any(value > 1 for value in out_degree.values())
            or any(value > 1 for value in in_degree.values())):
        return True
    # Several disconnected one-to-one chains are parallel graph branches, not
    # the legacy single linear pipeline. This is the common 2 prompts -> 2 GPTs
    # case where every individual degree is still only one.
    participating = {edge.source for edge in edges} | {edge.target for edge in edges}
    roots = [node for node in participating if in_degree.get(node, 0) == 0]
    sinks = [node for node in participating if out_degree.get(node, 0) == 0]
    return len(roots) != 1 or len(sinks) != 1 or len(edges) != len(participating) - 1


def runner_platform(item: Item) -> str | None:
    """The last platform block (GPT/Gemini/Flow) in the workflow."""
    runner = None
    for b in item.blocks:
        if b.enabled and b.type in _PLATFORM_BLOCKS:
            runner = b.type.value
    return runner


def _folder_name(name: str) -> str:
    """A Windows-safe folder name that preserves the item's display name."""
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip()).rstrip(" .")
    return cleaned[:60] or "workflow"


def _slug(name: str) -> str:
    """Compact slug for the per-platform default layout (legacy naming)."""
    return re.sub(r"[^\w\-]+", "_", name or "")[:40] or "workflow"


def item_output_dir(item: Item, cfg, *, platform: str | None = None) -> pathlib.Path:
    """Resolve the folder an item writes its outputs + manifest to.

    Precedence (§4):
      1. Global save root (Folders.output_root, chosen in the main window):
         ``<root>/<item name>`` — one folder per item, named by the item.
      2. Per-item ``output_dir`` override: ``<output_dir>/<slug>_<id>``.
      3. Per-platform default base: ``<base>/<slug>_<id>``.
    """
    root = (getattr(cfg.folders, "output_root", "") or "").strip()
    if root:
        return pathlib.Path(root) / _folder_name(item.name)
    platform = platform or runner_platform(item) or "temp"
    spec = nodes.spec_for(platform)
    if item.output_dir:
        base = pathlib.Path(item.output_dir)
    elif spec is not None and spec.is_platform:
        # Cả họ dùng chung một thư mục: Flow Fast lưu vào đúng thư mục Flow,
        # nếu không thì một mục chỉ có Flow Fast sẽ rơi nhầm vào thư mục tạm.
        base = cfg.folders.path(spec.family)
    elif platform == "graph":
        base = cfg.folders.path("workflows")
    else:
        base = cfg.folders.path("temp")
    return base / f"{_slug(item.name)}_{item.id[-6:]}"


# --- source transforms ----------------------------------------------------

def load_source(block: Block) -> str | list[str]:
    """Đọc nội dung của một node nguồn (đường tuyến tính cũ).

    Node nào đọc được thì tự khai ``source_values`` trong file node của nó.
    """
    spec = nodes.spec_of(block)
    if spec is not None and spec.source_values is not None:
        return spec.source_values(block)
    raise ValueError(f"{block.type} is not a source block")


__all__ = [
    "BLOCK_IO", "DataKind", "filter_list", "item_output_dir", "load_source",
    "produces_images", "runner_platform", "split_text", "uses_branched_graph",
    "validate_pipeline",
]
