"""Quét thư mục ``app/nodes/`` và dựng lại mọi bảng tra cứu từ các file node.

Đây là chỗ DUY NHẤT biết "app có những loại node nào". Thêm node = thả một file
mới vào thư mục này; registry tự import, tự thêm thành viên ``BlockType`` nếu
loại đó chưa có, rồi dựng lại schema pydantic để file lưu cũ/mới đều đọc được.

Không có danh sách node nào viết tay ở đây — cố ý thế.
"""
from __future__ import annotations

import importlib
import pkgutil
from typing import Any, Callable

from app.core import models
from app.core.models import BlockType

from .spec import Category, DataKind, NodeSpec, ParamRow, register, registered

# Module trong ``app/nodes/`` KHÔNG phải là một node.
_NOT_A_NODE = {"spec", "registry"}

# Các cách viết được chấp nhận cho ô "đầu ra là ảnh".
_IMAGE_OUTPUT_VALUES = {"image", "img", "ảnh", "anh"}

_loaded = False
_BY_TYPE: dict[BlockType, NodeSpec] = {}
_ORDERED: list[NodeSpec] = []


# --------------------------------------------------------------------------- #
# Nạp
def _import_node_modules() -> None:
    package = importlib.import_module(__package__)
    for info in sorted(pkgutil.iter_modules(package.__path__),
                       key=lambda entry: entry.name):
        if info.name.startswith("_") or info.name in _NOT_A_NODE:
            continue
        module = importlib.import_module(f"{__package__}.{info.name}")
        spec = getattr(module, "SPEC", None)
        if isinstance(spec, NodeSpec):
            register(spec)
        for extra in getattr(module, "SPECS", ()) or ():
            if isinstance(extra, NodeSpec):
                register(extra)


def _ensure_block_type(spec: NodeSpec) -> bool:
    """Bảo đảm ``BlockType`` có thành viên cho *spec*. True nếu vừa thêm mới.

    ``BlockType`` trong ``core/models`` liệt kê sẵn các loại node có từ đầu, để
    file lưu cũ đọc được kể cả khi registry chưa nạp. Node mới thì chèn thành
    viên vào thẳng enum lúc chạy — nhờ vậy tạo file node mới KHÔNG phải sửa
    ``core/models``.
    """
    try:
        BlockType(spec.type)
        return False
    except ValueError:
        pass
    member = str.__new__(BlockType, spec.type)
    member._name_ = spec.const_name
    member._value_ = spec.type
    member._sort_order_ = len(BlockType._member_names_)
    BlockType._member_map_[spec.const_name] = member
    BlockType._value2member_map_[spec.type] = member
    BlockType._member_names_.append(spec.const_name)
    return True


def load() -> None:
    """Nạp mọi file node (chỉ chạy một lần)."""
    global _loaded
    if _loaded:
        return
    _loaded = True
    _import_node_modules()

    added = False
    for spec in registered().values():
        added |= _ensure_block_type(spec)
    if added:
        # Schema pydantic chốt danh sách thành viên enum lúc dựng lớp, nên phải
        # dựng lại thì Block/Item mới nhận loại node vừa thêm.
        models.rebuild_models()

    _rebuild_index()


def _rebuild_index() -> None:
    _BY_TYPE.clear()
    for spec in registered().values():
        _BY_TYPE[BlockType(spec.type)] = spec
    _ORDERED[:] = sorted(_BY_TYPE.values(), key=lambda s: (s.order, s.label))


# --------------------------------------------------------------------------- #
# Tra cứu
def all_specs() -> list[NodeSpec]:
    """Mọi node, theo thứ tự hiện trong bảng chọn."""
    load()
    return list(_ORDERED)


def spec_for(block_type: Any) -> NodeSpec | None:
    """Spec của một ``BlockType``/chuỗi loại; None nếu không có file node nào."""
    load()
    if isinstance(block_type, NodeSpec):
        return block_type
    if block_type is None:
        return None
    try:
        key = (block_type if isinstance(block_type, BlockType)
               else BlockType(str(getattr(block_type, "value", block_type))))
    except ValueError:
        return None
    return _BY_TYPE.get(key)


def spec_of(block: Any) -> NodeSpec | None:
    """Spec của một ``Block`` cụ thể."""
    return spec_for(getattr(block, "type", None))


def types() -> list[BlockType]:
    return [BlockType(spec.type) for spec in all_specs()]


def types_where(predicate: Callable[[NodeSpec], Any]) -> set[BlockType]:
    """Tập loại node thoả điều kiện, vd ``types_where(lambda s: s.branchable)``."""
    return {BlockType(spec.type) for spec in all_specs() if predicate(spec)}


def family_types(family: str) -> set[BlockType]:
    """Mọi loại node cùng một họ (vd "flow" gom Flow công cụ + Flow Fast)."""
    return types_where(lambda spec: spec.family == family)


def attr(block_type: Any, name: str, default: Any = None) -> Any:
    """Đọc một trường của spec, an toàn với loại node không có file khai báo."""
    spec = spec_for(block_type)
    return getattr(spec, name, default) if spec is not None else default


# --- bảng dựng sẵn (giữ nguyên tên cũ để phần còn lại của app khỏi đổi) ----
def labels() -> dict[BlockType, str]:
    return {BlockType(spec.type): spec.label for spec in all_specs()}


def label_of(block_type: Any) -> str:
    spec = spec_for(block_type)
    if spec is not None:
        return spec.label
    return str(getattr(block_type, "value", block_type))


def schemas() -> dict[BlockType, list[ParamRow]]:
    return {BlockType(spec.type): list(spec.params) for spec in all_specs()}


def hints() -> dict[BlockType, str]:
    return {BlockType(spec.type): spec.hint for spec in all_specs() if spec.hint}


def io_map() -> dict[BlockType, tuple[set[DataKind], DataKind]]:
    return {BlockType(spec.type): (set(spec.accepts), spec.produces)
            for spec in all_specs()}


def template_blanks() -> dict[BlockType, dict[str, Any]]:
    return {BlockType(spec.type): dict(spec.template_blank)
            for spec in all_specs() if spec.template_blank}


def swap_choices() -> dict[BlockType, list[BlockType]]:
    """Loại node -> các loại đổi qua lại được ngay trên sơ đồ."""
    groups: dict[str, list[BlockType]] = {}
    for spec in all_specs():
        if spec.swap_group:
            groups.setdefault(spec.swap_group, []).append(BlockType(spec.type))
    return {bt: list(group) for group in groups.values() for bt in group
            if len(group) > 1}


def input_labels(block: Any) -> list[str]:
    """Nhãn các cổng VÀO của một node ([] = node nguồn, không có cổng vào)."""
    spec = spec_of(block)
    return list(spec.inputs) if spec is not None else [""]


def output_labels(block: Any) -> list[str]:
    """Nhãn các cổng RA. Node phân nhánh lấy theo ``params["outputs"]``."""
    spec = spec_of(block)
    if spec is None:
        return [""]
    if spec.branchable:
        custom = [str(value).strip()
                  for value in (getattr(block, "params", {}).get("outputs") or [])
                  if str(value).strip()]
        if custom:
            return custom
    return list(spec.outputs)


def output_port_ids(block: Any) -> list[str]:
    """Tên nội bộ của từng cổng ra (đặt tên file/manifest, không hiện ra UI)."""
    spec = spec_of(block)
    if spec is None:
        return [""]
    if spec.branchable:
        raw = getattr(block, "params", {}).get("outputs") or []
        return [str(value).strip() for value in raw] or [""]
    return list(spec.port_ids)


def produces_images(block: Any) -> bool:
    """Node này xuất ẢNH THẬT trên mỗi cổng ra thay vì file văn bản."""
    spec = spec_of(block)
    if spec is None or not spec.image_capable:
        return False
    value = str(getattr(block, "params", {}).get("output_kind") or "txt")
    return value.strip().lower() in _IMAGE_OUTPUT_VALUES


def checkpoint_type(block: Any) -> str:
    """Tên loại ghi trong checkpoint — cả họ dùng chung một tên."""
    spec = spec_of(block)
    if spec is not None:
        return spec.family
    return str(getattr(getattr(block, "type", ""), "value", "") or "")


def result_dirs(item: Any, block: Any, cfg: Any) -> list[Any]:
    """Thư mục chứa kết quả bền của node — do chính file node quyết định."""
    spec = spec_of(block)
    if spec is None or spec.result_dirs is None:
        return []
    return [path for path in spec.result_dirs(item, block, cfg) if path.is_dir()]


__all__ = [
    "Category", "DataKind", "NodeSpec", "all_specs", "attr", "checkpoint_type",
    "family_types", "hints", "input_labels", "io_map", "label_of", "labels",
    "load", "output_labels", "output_port_ids", "produces_images",
    "result_dirs", "schemas", "spec_for", "spec_of", "swap_choices",
    "template_blanks", "types", "types_where",
]
