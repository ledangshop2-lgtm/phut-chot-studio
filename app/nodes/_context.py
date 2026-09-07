"""Gói đầu vào mà executor trao cho hàm ``run`` của một node.

Hàm ``run`` trong file node KHÔNG được import executor (vòng import), nên mọi
thứ nó cần — dữ liệu vào đã gom sẵn, danh sách cạnh nối, và chính đối tượng
executor để gọi lại các bước nặng — đi qua đây.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

from app.engine.stage import StageOutput


@dataclass
class NodeRunContext:
    """Một lần chạy của một node trên sơ đồ."""

    executor: Any                       # WorkflowExecutor
    item: Any                           # Item đang chạy
    block: Any                          # Block của chính node này
    inputs: list[StageOutput]           # gói dữ liệu vào, đã gộp mọi cổng
    incoming_edges: list[Any] = field(default_factory=list)
    edge_packets: Callable[[Any], list[StageOutput]] = lambda edge: []
    repair_instruction: str = ""        # câu hướng dẫn sửa, nếu đang chạy lại
    resume_flow: Any = None             # FlowResumeBarrier, nếu chạy tiếp

    # -- tiện ích ---------------------------------------------------------
    @property
    def params(self) -> dict:
        return self.block.params

    def by_port(self) -> dict[int, list[StageOutput]]:
        """Dữ liệu vào tách theo SỐ CỔNG, giữ nguyên thứ tự cạnh trong mỗi cổng."""
        grouped: dict[int, list[StageOutput]] = defaultdict(list)
        for edge in self.incoming_edges:
            grouped[edge.target_port].extend(self.edge_packets(edge))
        return grouped

    def port(self, index: int) -> list[StageOutput]:
        """Dữ liệu vào của riêng cổng *index*."""
        return self.by_port().get(index, [])

    def ports(self, *indexes: int) -> list[list[StageOutput]]:
        grouped = self.by_port()
        return [grouped.get(index, []) for index in indexes]

    def values(self) -> list[str]:
        """Giá trị văn bản (bỏ gói rỗng) của toàn bộ dữ liệu vào."""
        return [packet.value for packet in self.inputs
                if packet.value and str(packet.value).strip()]

    def is_file_packet(self, packet: StageOutput) -> bool:
        """Gói này đại diện cho một FILE THẬT (giá trị chính là đường dẫn)."""
        return bool(packet.file) and str(packet.value) == str(packet.file)

    def emit(self, **event: Any) -> None:
        self.executor._emit(**event)
