"""Free-form node-graph editor for one workflow item (§4).

A QGraphicsView canvas: each block is a draggable NodeItem with input/output
ports; drag from an output port to an input port to create an Edge. GPT/Gemini
nodes can expose several output ports (one per generated .txt file) so a single
run fans out into separate downstream branches (the red ports echo the diagram).
Node positions and connections persist on the Item (blocks carry x/y; the
connections live in item.edges), so a graph survives app restarts.
"""
from __future__ import annotations

import copy
import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QGraphicsItem, QGraphicsObject,
    QGraphicsPathItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel,
    QLineEdit, QMenu, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from app import nodes
from app.blocks.base import produces_images
from app.core.models import Block, BlockType, Edge, Item
from app.core.config import save_config
from app.core.block_schema import SCHEMAS
from app.core.templates import param_labels
from . import theme
from .block_params import BLOCK_LABELS, BlockParamsDialog
from .node_details import NodeDetailsDialog


# Sự kiện chỉ mang con số tiến độ mới nhất: giữ một bản là đủ.
COLLAPSIBLE_EVENTS = {"flow_progress", "edit_progress", "voice_progress"}


def _tweak_font(font: QFont, bold: bool = False, delta_pt: float = 0.0,
                floor_pt: float = 7.0) -> QFont:
    """Copy *font*, optionally bolded and resized by *delta_pt* points.

    The stylesheet sizes everything in px (theme.build_stylesheet), so painter
    fonts carry a pixel size and ``pointSizeF()`` returns -1. Resizing through
    the px branch keeps node text scaling with ui.font_size instead of pinning
    to the floor, and never hands Qt a value <= 0.
    """
    f = QFont(font)
    f.setBold(bold)
    if not delta_pt:
        return f
    if f.pointSizeF() > 0:
        f.setPointSizeF(max(floor_pt, f.pointSizeF() + delta_pt))
    else:
        px = f.pixelSize() if f.pixelSize() > 0 else 13
        f.setPixelSize(max(round(floor_pt * 4 / 3), round(px + delta_pt * 4 / 3)))
    return f


def _progress_badge(ev: dict) -> str:
    """Short badge text for a running node: '42%' or '37/124'."""
    completed, total = ev.get("completed"), ev.get("total")
    if completed is not None and total:
        return f"{completed}/{total}"
    percent = ev.get("percent", ev.get("pct"))
    try:
        return f"{int(float(percent))}%"
    except (TypeError, ValueError):
        return "…"


# --- Bảng tra cứu, TẤT CẢ dựng từ registry node (app/nodes/) --------------
# Trước đây đây là một loạt danh sách viết tay, thêm node là phải nhớ sửa hết.
# Giờ mỗi loại node tự khai trong file của nó; ở đây chỉ đọc lại.
PLATFORM = nodes.types_where(lambda spec: spec.category is nodes.Category.PLATFORM)
SOURCE = nodes.types_where(lambda spec: spec.category is nodes.Category.SOURCE)
TRANSFORM = nodes.types_where(lambda spec: spec.category is nodes.Category.TRANSFORM)
# Node có số cổng ra do người dùng tự đặt (mỗi cổng một file sinh ra).
BRANCHABLE = nodes.types_where(lambda spec: spec.branchable)
# Node cùng một ``swap_group`` đổi qua lại được NGAY TRÊN NODE bằng mũi tên cuối
# tiêu đề: giữ nguyên id nên mọi dây nối, nhánh ra và vị trí còn nguyên.
SWAP_CHOICES = nodes.swap_choices()
# Node có bộ cổng ra cố định, đặt tên sẵn (không phải người dùng đặt).
FIXED_PORTS = {BlockType(spec.type): list(spec.outputs)
               for spec in nodes.all_specs() if spec.outputs != ("",)}

# Thứ tự trong ô chọn "thêm node" — lấy theo ``order`` khai trong từng file node.
NODE_ORDER = nodes.types()

NODE_W = 172
ROW_H = 24
HEADER_H = 30
PORT_R = 6
DETAIL_H = 24
SWAP_W = 22
SWAP_H = 17

# Node kho âm thanh -> tên thuộc tính trong ``cfg.edit`` giữ đường dẫn mặc định.
LIBRARY_DEFAULT_ATTR = {BlockType(spec.type): spec.config_default_attr
                        for spec in nodes.all_specs() if spec.config_default_attr}


def seed_library_default(block: Block, cfg) -> bool:
    """Fill a library node from the global Edit default when it is blank."""
    attr = LIBRARY_DEFAULT_ATTR.get(block.type)
    if not attr or str(block.params.get("path") or "").strip():
        return False
    default = str(getattr(cfg.edit, attr, "") or "").strip()
    if not default:
        return False
    block.params["path"] = default
    return True


def save_library_default(block: Block, cfg) -> bool:
    """Persist an accepted library-node path as the app-wide default."""
    attr = LIBRARY_DEFAULT_ATTR.get(block.type)
    if not attr:
        return False
    value = str(block.params.get("path") or "").strip()
    if str(getattr(cfg.edit, attr, "") or "").strip() == value:
        return False
    setattr(cfg.edit, attr, value)
    save_config(cfg)
    return True


def swap_block_type(block: Block, new_type: BlockType) -> bool:
    """Đổi loại của *block* tại chỗ trong cùng nhóm tương đương.

    Giữ nguyên ``block.id`` — dây nối trong ``item.edges`` trỏ theo id nên
    không đứt sợi nào. Tham số nào loại mới cũng có thì giữ (vd
    ``result_timeout``, ``attachments``), tham số RIÊNG của loại cũ thì bỏ hẳn:
    Claude không tạo ảnh, để ``output_kind`` nằm lại là ghi rác vào file lưu.
    Khoá không thuộc schema của nhóm (``outputs`` — tên các nhánh ra) luôn giữ.
    """
    if new_type not in SWAP_CHOICES.get(block.type, []) or new_type == block.type:
        return False
    keep = {key for key, *_rest in SCHEMAS.get(new_type, [])}
    group_keys: set[str] = set()
    for bt in SWAP_CHOICES[block.type]:
        group_keys |= {key for key, *_rest in SCHEMAS.get(bt, [])}
    block.params = {key: value for key, value in block.params.items()
                    if key in keep or key not in group_keys}
    block.type = new_type
    return True


def dropped_content_labels(block: Block, new_type: BlockType) -> list[str]:
    """Nhãn những ô NỘI DUNG đang có chữ mà loại mới không có chỗ chứa.

    ``template_blank`` của mỗi node chính là danh sách "ô nào là nội dung của
    lần chạy" (đó là những ô bị xoá trắng khi lưu thành mẫu), nên dùng luôn nó
    làm thước đo: mất một ô cài đặt thì thôi, mất đoạn prompt vừa gõ thì phải
    hỏi trước.
    """
    if new_type not in SWAP_CHOICES.get(block.type, []):
        return []
    blanks = dict(nodes.attr(block.type, "template_blank", {}) or {})
    keep = {key for key, *_rest in SCHEMAS.get(new_type, [])}
    labels = param_labels(block.type)
    lost: list[str] = []
    for key, blank in blanks.items():
        if key in keep:
            continue
        value = block.params.get(key)
        if value in (None, blank) or not value:
            continue
        lost.append(labels.get(key, key))
    return lost


_CATEGORY_COLOR = {
    nodes.Category.PLATFORM: "#2f6df6",   # xanh dương
    nodes.Category.SOURCE: "#0ea5a4",     # xanh ngọc
    nodes.Category.TRANSFORM: "#d97706",  # cam
    nodes.Category.OTHER: "#7c5cff",      # tím
}


def node_color(bt: BlockType) -> QColor:
    """Màu node lấy theo ``category`` khai trong file node."""
    spec = nodes.spec_for(bt)
    category = spec.category if spec is not None else nodes.Category.OTHER
    return QColor(_CATEGORY_COLOR.get(category, "#7c5cff"))


def out_labels(block: Block) -> list[str]:
    """Nhãn các cổng RA của một node.

    Node phân nhánh (GPT/Gemini/Claude) lấy theo tên nhánh người dùng đặt; còn
    lại lấy bộ cổng cố định khai trong file node.
    """
    return nodes.output_labels(block)


def in_labels(block: Block) -> list[str]:
    """Nhãn các cổng VÀO của một node ([] = node nguồn, không có cổng vào).

    Danh sách này do chính file node khai (``inputs``), và executor đọc đúng
    theo CHỈ SỐ cổng đó — vd node Ghép video: 0=Timeline, 1=Video/Ảnh,
    2=Audio thoại, 3=TXT nhạc nền, 4=TXT SFX, 5=Folder nhạc nền, 6=Folder SFX.
    """
    return nodes.input_labels(block)


# --------------------------------------------------------------------------- #
class PortItem(QGraphicsItem):
    """A connection point on a node's left (input) or right (output) edge."""

    def __init__(self, node: "NodeItem", side: str, index: int, label: str = "") -> None:
        super().__init__(node)
        self.node = node
        self.side = side          # "in" | "out"
        self.index = index
        self.label = label
        self.setZValue(2)
        self.setAcceptHoverEvents(True)
        self._hovered = False
        # Cổng RA là chỗ bắt đầu kéo dây, nên con trỏ hình chữ thập báo "nhắm
        # vào đây rồi kéo"; cổng VÀO chỉ là đích, để bàn tay mở.
        self.setCursor(Qt.CrossCursor if side == "out" else Qt.OpenHandCursor)
        self.setToolTip(self._tip())

    def _tip(self) -> str:
        name = self.label or (f"Cổng {self.index + 1}")
        if self.side == "out":
            return f"{name} — kéo từ đây sang một cổng vào để nối dây"
        return f"{name} — thả dây vào đây"

    def boundingRect(self) -> QRectF:
        # Chừa chỗ cho quầng sáng lúc trỏ vào, nếu không nó bị cắt cụt.
        pad = PORT_R * 2.4
        return QRectF(-pad, -pad, pad * 2, pad * 2)

    def hoverEnterEvent(self, e) -> None:
        self._hovered = True
        self.update()
        super().hoverEnterEvent(e)

    def hoverLeaveEvent(self, e) -> None:
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(e)

    def _color(self) -> QColor:
        if self.side == "out" and self.node.block.type in BRANCHABLE:
            if produces_images(self.node.block):
                return QColor("#22c55e")  # image branch outputs (media green)
            return QColor("#e5484d")  # the "txt file" branch outputs (diagram red)
        return QColor("#e2e8f0")

    def paint(self, p: QPainter, opt, w=None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        color = self._color()
        radius = PORT_R * (1.35 if self._hovered else 1.0)
        if self._hovered:
            # Quầng sáng cùng màu cổng: nhắm chuột vào một chấm 6px sẽ dễ hơn
            # nhiều khi nó tự nở ra lúc con trỏ tới gần.
            halo = QColor(color)
            halo.setAlpha(70)
            p.setBrush(QBrush(halo))
            p.setPen(Qt.NoPen)
            p.drawEllipse(QPointF(0, 0), PORT_R * 2.2, PORT_R * 2.2)
        p.setBrush(QBrush(color))
        p.setPen(QPen(QColor("#0b1220"), 1))
        p.drawEllipse(QPointF(0, 0), radius, radius)

    def center_scene(self) -> QPointF:
        return self.mapToScene(QPointF(0, 0))

    def mousePressEvent(self, e) -> None:
        if self.side == "out" and e.button() == Qt.LeftButton:
            self.scene().begin_connection(self)
            e.accept()
        else:
            e.ignore()

    def mouseMoveEvent(self, e) -> None:
        self.scene().update_connection(e.scenePos())
        e.accept()

    def mouseReleaseEvent(self, e) -> None:
        self.scene().finish_connection(e.scenePos())
        e.accept()


# --------------------------------------------------------------------------- #
class NodeItem(QGraphicsObject):
    """A draggable block node with input/output ports."""

    def __init__(self, editor: "GraphEditor", block: Block) -> None:
        super().__init__()
        self.editor = editor
        self.block = block
        self.setFlags(
            QGraphicsItem.ItemIsMovable | QGraphicsItem.ItemIsSelectable
            | QGraphicsItem.ItemSendsGeometryChanges)
        self.setZValue(1)
        self.setPos(block.x, block.y)
        self.in_ports: list[PortItem] = []
        self.out_ports: list[PortItem] = []
        self._details_pressed = False
        self._details_hovered = False
        self._swap_pressed = False
        self._swap_hovered = False
        self._hovered = False
        self.setAcceptHoverEvents(True)
        self._build_ports()

    # -- geometry ----------------------------------------------------------
    def _rows(self) -> int:
        return max(len(in_labels(self.block)), len(out_labels(self.block)), 1)

    def _height(self) -> float:
        return HEADER_H + max(1, self._rows()) * ROW_H + DETAIL_H + 10

    def boundingRect(self) -> QRectF:
        return QRectF(0, 0, NODE_W, self._height())

    def swap_rect(self) -> QRectF | None:
        """Mũi tên ▾ ở tiêu đề: bấm vào ra danh sách nhỏ để đổi loại node.

        Chỉ có ở những node thuộc một nhóm tương đương (GPT/Gemini/Claude);
        node khác trả về None và không vẽ gì.
        """
        if self.block.type not in SWAP_CHOICES:
            return None
        return QRectF(NODE_W - 48, 7, SWAP_W, SWAP_H)

    def details_rect(self) -> QRectF:
        """Clickable footer rendered as the node's always-visible detail button."""
        return QRectF(8, self._height() - DETAIL_H - 5, NODE_W - 16, DETAIL_H)

    def _build_ports(self) -> None:
        for p in self.in_ports + self.out_ports:
            p.setParentItem(None)
            sc = self.scene()
            if sc:
                sc.removeItem(p)
        self.in_ports = []
        self.out_ports = []
        for i, lab in enumerate(in_labels(self.block)):
            port = PortItem(self, "in", i, lab)
            port.setPos(0, HEADER_H + (i + 0.5) * ROW_H)
            self.in_ports.append(port)
        for i, lab in enumerate(out_labels(self.block)):
            port = PortItem(self, "out", i, lab)
            port.setPos(NODE_W, HEADER_H + (i + 0.5) * ROW_H)
            self.out_ports.append(port)
        self._update_tooltip()

    def _update_tooltip(self) -> None:
        base = BLOCK_LABELS.get(self.block.type, self.block.type.value)
        parts = [base]
        if len(self.in_ports) > 1:
            parts.append(
                "Vào: " + " · ".join(f"{i + 1}={port.label}"
                                     for i, port in enumerate(self.in_ports))
                + "  (kéo output tệp bất kỳ vào cổng «đính kèm»)")
        if self.block.type in SWAP_CHOICES:
            others = " / ".join(BLOCK_LABELS[bt] for bt in SWAP_CHOICES[self.block.type]
                                if bt != self.block.type)
            parts.append(f"▾ Đổi nhanh sang {others} — giữ nguyên dây nối")
        if self.block.type in BRANCHABLE and len(self.out_ports) > 1:
            lines = "; ".join(f"{i + 1}={port.label or '(chưa đặt tên)'}"
                              for i, port in enumerate(self.out_ports))
            parts.append(f"Ra (file .txt theo thứ tự): {lines}")
        self.setToolTip("\n".join(parts))

    def rebuild(self) -> None:
        self.prepareGeometryChange()
        self._build_ports()
        self.update()
        self.editor.refresh_edges_of(self)

    # -- paint -------------------------------------------------------------
    def paint(self, p: QPainter, opt, w=None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        r = self.boundingRect().adjusted(0.5, 0.5, -0.5, -0.5)
        base = node_color(self.block.type) if self.block.enabled else QColor("#6b7280")
        if self._hovered:
            # Sáng lên một bậc: biết ngay con trỏ đang ở trên node nào, kể cả
            # khi các node xếp sát nhau.
            base = QColor(theme.mix(base.name(), "#ffffff", 0.86))
        path = QPainterPath()
        path.addRoundedRect(r, 12, 12)
        if self._hovered:
            # Viền ngoài mờ giả bóng đổ — node như nhấc lên khỏi mặt lưới.
            glow = QPainterPath()
            glow.addRoundedRect(r.adjusted(-2.5, -2.5, 2.5, 2.5), 14, 14)
            halo = QColor(base)
            halo.setAlpha(60)
            p.fillPath(glow, QBrush(halo))
        colors = theme.active_palette()
        body = theme.mix(base.name(), colors["surface"], 0.14)
        p.fillPath(path, QBrush(QColor(body)))
        p.setPen(QPen(QColor(theme.mix(base.name(), colors["line"], 0.5)), 1.2))
        p.drawPath(path)
        # Vệt sáng mép trên cho node có độ dày, giống thẻ ở cửa sổ chính.
        gloss = QLinearGradient(r.topLeft(), QPointF(r.left(), r.top() + HEADER_H))
        gloss.setColorAt(0.0, QColor(theme.mix(base.name(), colors["surface"], 0.38)))
        gloss.setColorAt(1.0, QColor(body))
        p.fillPath(path, QBrush(gloss))

        p.setPen(QColor(colors["fg"]))
        base_font = p.font()
        p.setFont(_tweak_font(base_font, bold=True))
        title = BLOCK_LABELS.get(self.block.type, self.block.type.value)
        if not self.block.enabled:
            title = "◌ " + title
        swap = self.swap_rect()
        title_right = (swap.left() - 6) if swap is not None else (NODE_W - 12)
        p.drawText(QRectF(12, 6, title_right - 12, 20),
                   Qt.AlignVCenter | Qt.AlignLeft, title)

        p.setFont(_tweak_font(base_font, delta_pt=-1.5))
        p.setPen(QColor(colors["fg"]))
        multi = len(self.out_ports) > 1
        for i, port in enumerate(self.out_ports):
            if not (multi or port.label):
                continue
            shown = f"{i + 1}. {port.label}" if port.label else f"File {i + 1}"
            y = port.pos().y()
            p.drawText(QRectF(NODE_W - 118, y - 9, 110, 18),
                       Qt.AlignVCenter | Qt.AlignRight, shown)

        if len(self.in_ports) > 1:                 # label the prompt/attach inputs
            for port in self.in_ports:
                if not port.label:
                    continue
                y = port.pos().y()
                p.drawText(QRectF(10, y - 9, 108, 18),
                           Qt.AlignVCenter | Qt.AlignLeft, port.label)

        self._paint_status(p, r)
        self._paint_swap_button(p, base_font)
        self._paint_details_button(p)

        if self.isSelected():
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#e5e7eb"), 2))
            p.drawPath(path)

    def _paint_swap_button(self, p: QPainter, base_font: QFont) -> None:
        rect = self.swap_rect()
        if rect is None:
            return
        fill = QColor(255, 255, 255, 60 if self._swap_hovered else 32)
        if self._swap_pressed:
            fill = QColor(255, 255, 255, 84)
        p.setBrush(QBrush(fill))
        p.setPen(QPen(QColor(255, 255, 255, 130), 1))
        p.drawRoundedRect(rect, 5, 5)
        p.setFont(_tweak_font(base_font, bold=True, delta_pt=-2.0))
        p.setPen(QColor("white"))
        p.drawText(rect, Qt.AlignCenter, "▾")

    def _paint_details_button(self, p: QPainter) -> None:
        rect = self.details_rect()
        fill = QColor(255, 255, 255, 52 if self._details_hovered else 30)
        if self._details_pressed:
            fill = QColor(255, 255, 255, 68)
        p.setBrush(QBrush(fill))
        p.setPen(QPen(QColor(255, 255, 255, 115), 1))
        p.drawRoundedRect(rect, 6, 6)
        p.setFont(_tweak_font(p.font(), bold=True, delta_pt=-1.0))
        p.setPen(QColor("white"))
        label = "Chi tiết"
        pct = getattr(self, "_pct", None)
        if pct is not None:
            label += f"  ·  {pct}"
        p.drawText(rect, Qt.AlignCenter, label)

    def _paint_status(self, p: QPainter, r: QRectF) -> None:
        """Small status/%% badge — populated by the live-progress phase."""
        st = getattr(self, "_status", None)
        if not st:
            return
        color = {
            "running": QColor("#f59e0b"), "success": QColor("#22c55e"),
            "failed": QColor("#ef4444"), "done": QColor("#22c55e"),
            # Xanh dương = ĐANG CHỜ SUẤT (trần số luồng), không phải đang chạy
            # và cũng không phải hỏng. Không phân biệt được hai thứ đó thì một
            # node Voice xếp hàng nhìn y hệt một node treo.
            "waiting": QColor("#38bdf8"),
        }.get(st, QColor("#94a3b8"))
        p.setBrush(QBrush(color))
        p.setPen(Qt.NoPen)
        p.drawEllipse(QRectF(NODE_W - 22, 9, 12, 12))
    def set_status(self, status: str | None, pct: str | None = None) -> None:
        self._status = status
        self._pct = pct
        self.update()

    # -- interaction -------------------------------------------------------
    def itemChange(self, change, value):
        if change == QGraphicsItem.ItemPositionHasChanged:
            self.block.x = float(self.pos().x())
            self.block.y = float(self.pos().y())
            self.editor.refresh_edges_of(self)
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, e) -> None:
        if self._swap_pressed:
            rect = self.swap_rect()
            activate = rect is not None and rect.contains(e.pos())
            self._swap_pressed = False
            self.update()
            if activate:
                self.editor.swap_menu(self, e.screenPos())
            e.accept()
            return
        if self._details_pressed:
            activate = self.details_rect().contains(e.pos())
            self._details_pressed = False
            self.update()
            if activate:
                self.editor.open_node_details(self)
            e.accept()
            return
        super().mouseReleaseEvent(e)
        self.editor.persist()

    def mousePressEvent(self, e) -> None:
        swap = self.swap_rect()
        if e.button() == Qt.LeftButton and swap is not None and swap.contains(e.pos()):
            self._swap_pressed = True
            self.update()
            e.accept()
            return
        if e.button() == Qt.LeftButton and self.details_rect().contains(e.pos()):
            self._details_pressed = True
            self.update()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e) -> None:
        swap = self.swap_rect()
        if swap is not None and swap.contains(e.pos()):
            self.editor.swap_menu(self, e.screenPos())
            e.accept()
            return
        if self.details_rect().contains(e.pos()):
            self.editor.open_node_details(self)
            e.accept()
            return
        self.editor.edit_block(self)
        e.accept()

    def hoverEnterEvent(self, e) -> None:
        self._hovered = True
        self.update()
        super().hoverEnterEvent(e)

    def hoverMoveEvent(self, e) -> None:
        if not self._hovered:
            self._hovered = True
            self.update()
        swap = self.swap_rect()
        hovered = self.details_rect().contains(e.pos())
        on_swap = swap is not None and swap.contains(e.pos())
        if hovered != self._details_hovered or on_swap != self._swap_hovered:
            self._details_hovered = hovered
            self._swap_hovered = on_swap
            self.setCursor(Qt.PointingHandCursor if (hovered or on_swap)
                           else Qt.OpenHandCursor)
            self.update()
        super().hoverMoveEvent(e)

    def hoverLeaveEvent(self, e) -> None:
        self._details_hovered = False
        self._details_pressed = False
        self._swap_hovered = False
        self._swap_pressed = False
        self._hovered = False
        self.setCursor(Qt.ArrowCursor)
        self.update()
        super().hoverLeaveEvent(e)

    def contextMenuEvent(self, e) -> None:
        self.editor.node_menu(self, e.screenPos())
        e.accept()


# --------------------------------------------------------------------------- #
class EdgeItem(QGraphicsPathItem):
    """A directed connection from one node's output port to another's input."""

    def __init__(self, editor: "GraphEditor", edge: Edge,
                 src: NodeItem, dst: NodeItem) -> None:
        super().__init__()
        self.editor = editor
        self.edge = edge
        self.src = src
        self.dst = dst
        self.setZValue(0)
        self.setFlag(QGraphicsItem.ItemIsSelectable, True)
        self._active = False
        self._bypassed = False
        self._hovered = False
        self._dash = 0.0
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.PointingHandCursor)
        self.update_path()

    def hoverEnterEvent(self, e) -> None:
        self._hovered = True
        self.update()
        super().hoverEnterEvent(e)

    def hoverLeaveEvent(self, e) -> None:
        self._hovered = False
        self.update()
        super().hoverLeaveEvent(e)

    def _src_point(self) -> QPointF:
        ports = self.src.out_ports
        if not ports:
            return self.src.scenePos()
        return ports[min(self.edge.source_port, len(ports) - 1)].center_scene()

    def _dst_point(self) -> QPointF:
        ports = self.dst.in_ports
        if not ports:
            return self.dst.scenePos()
        return ports[min(self.edge.target_port, len(ports) - 1)].center_scene()

    def update_path(self) -> None:
        a, b = self._src_point(), self._dst_point()
        dx = max(40.0, abs(b.x() - a.x()) * 0.5)
        path = QPainterPath(a)
        path.cubicTo(QPointF(a.x() + dx, a.y()), QPointF(b.x() - dx, b.y()), b)
        self.setPath(path)

    def set_active(self, active: bool) -> None:
        self._active = active
        self.update()

    def set_bypassed(self, bypassed: bool) -> None:
        """Sợi dây mà lần chạy này KHÔNG dùng tới (node nguồn bị bỏ qua).

        Node đích vẫn chạy, nhưng nó lấy dữ liệu từ checkpoint của chính nó
        chứ không phải từ sợi này. Vẽ mờ hẳn để không ai hiểu nhầm là đang có
        dữ liệu chảy qua.
        """
        if bypassed == self._bypassed:
            return
        self._bypassed = bypassed
        self.update()

    def advance_dash(self) -> None:
        if self._active:
            self._dash = (self._dash - 1.4) % 24.0
            self.update()

    def paint(self, p: QPainter, opt, w=None) -> None:
        p.setRenderHint(QPainter.Antialiasing)
        if self.isSelected():
            pen = QPen(QColor("#e5484d"), 2.5)
        elif self._bypassed:
            pen = QPen(QColor("#3f4a63"), 1.6)
            pen.setStyle(Qt.DotLine)
        elif self._active:
            pen = QPen(QColor("#38bdf8"), 2.6)
            pen.setStyle(Qt.CustomDashLine)
            pen.setDashPattern([5, 4])
            pen.setDashOffset(self._dash)
        elif self._hovered:
            pen = QPen(QColor("#e2e8f0"), 2.8)
        else:
            pen = QPen(QColor("#94a3b8"), 2.0)
        # Đầu bo tròn và góc nối mềm: đường cong không còn bị gãy khúc ở khớp.
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(self.path())
        self._paint_arrow(p, pen.color())

    def _paint_arrow(self, p: QPainter, col: QColor) -> None:
        path = self.path()
        b = path.pointAtPercent(1.0)
        c = path.pointAtPercent(0.94)
        ang = math.atan2(b.y() - c.y(), b.x() - c.x())
        size = 9.0
        tip = b
        left = QPointF(b.x() - size * math.cos(ang - 0.5), b.y() - size * math.sin(ang - 0.5))
        right = QPointF(b.x() - size * math.cos(ang + 0.5), b.y() - size * math.sin(ang + 0.5))
        p.setBrush(QBrush(col))
        p.setPen(QPen(col, 1))
        p.drawPolygon(QPolygonF([tip, left, right]))


# --------------------------------------------------------------------------- #
class GraphScene(QGraphicsScene):
    def __init__(self, editor: "GraphEditor") -> None:
        super().__init__()
        self.editor = editor
        self._pending: PortItem | None = None
        self._temp: QGraphicsPathItem | None = None

    def drawBackground(self, p: QPainter, rect: QRectF) -> None:
        # Nền chuyển sắc nhẹ theo chiều dọc thay vì một mảng phẳng: mặt lưới
        # có chiều sâu, node nổi hẳn lên trên.
        sky = QLinearGradient(QPointF(rect.left(), rect.top()),
                              QPointF(rect.left(), rect.bottom()))
        colors = theme.active_palette()
        sky.setColorAt(0.0, QColor(colors["surface2"]))
        sky.setColorAt(1.0, QColor(colors["bg"]))
        p.fillRect(rect, QBrush(sky))
        step = 24
        left = int(rect.left()) - (int(rect.left()) % step)
        top = int(rect.top()) - (int(rect.top()) % step)
        pts = []
        y = top
        while y < rect.bottom():
            x = left
            while x < rect.right():
                pts.append(QPointF(x, y))
                x += step
            y += step
        p.setPen(QPen(QColor(colors["line"]), 1.3))
        p.drawPoints(QPolygonF(pts))

    # -- rubber-band connection -------------------------------------------
    def begin_connection(self, port: PortItem) -> None:
        self._pending = port
        self._temp = QGraphicsPathItem()
        pen = QPen(QColor("#e5484d"), 2)
        pen.setStyle(Qt.DashLine)
        self._temp.setPen(pen)
        self._temp.setZValue(3)
        self.addItem(self._temp)

    def update_connection(self, scene_pos: QPointF) -> None:
        if not (self._temp and self._pending):
            return
        a = self._pending.center_scene()
        dx = max(40.0, abs(scene_pos.x() - a.x()) * 0.5)
        path = QPainterPath(a)
        path.cubicTo(QPointF(a.x() + dx, a.y()),
                     QPointF(scene_pos.x() - dx, scene_pos.y()), scene_pos)
        self._temp.setPath(path)

    def finish_connection(self, scene_pos: QPointF) -> None:
        src = self._pending
        self._clear_pending()
        if not src:
            return
        target = next((it for it in self.items(scene_pos)
                       if isinstance(it, PortItem) and it.side == "in"), None)
        if target and target.node is not src.node:
            self.editor.add_edge(src.node, src.index, target.node, target.index)

    def cancel_connection(self) -> None:
        self._clear_pending()

    def _clear_pending(self) -> None:
        if self._temp:
            self.removeItem(self._temp)
        self._temp = None
        self._pending = None


# --------------------------------------------------------------------------- #
class GraphView(QGraphicsView):
    def __init__(self, scene: GraphScene) -> None:
        super().__init__(scene)
        self.setRenderHint(QPainter.Antialiasing)
        self.setDragMode(QGraphicsView.RubberBandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        self.setRenderHint(QPainter.TextAntialiasing)
        self.setToolTip("Lăn chuột để phóng to/thu nhỏ · giữ chuột giữa để kéo cả sơ đồ")
        self._pan = False
        self._pan_start = QPointF()

    def wheelEvent(self, e) -> None:
        factor = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MiddleButton:
            self._pan = True
            self._pan_start = e.position()
            self.setCursor(Qt.ClosedHandCursor)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e) -> None:
        if self._pan:
            d = e.position() - self._pan_start
            self._pan_start = e.position()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - int(d.y()))
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e) -> None:
        if e.button() == Qt.MiddleButton and self._pan:
            self._pan = False
            self.setCursor(Qt.ArrowCursor)
            e.accept()
            return
        super().mouseReleaseEvent(e)

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.scene().editor.delete_selected()
            e.accept()
            return
        if e.key() == Qt.Key_Escape:
            self.scene().cancel_connection()
        super().keyPressEvent(e)


# --------------------------------------------------------------------------- #
class BranchDialog(QDialog):
    """Edit a GPT/Gemini node's output branches: how many .txt files it makes,
    and what each file is for. The order IS the order GPT generates the files
    (which the user dictates in the prompt): File 1 = the first file, etc."""

    def __init__(self, labels: list[str], parent=None, node_name: str = "GPT",
                 unit: str = "file .txt") -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Nhánh ra của {node_name} — mỗi {unit} là một nhánh")
        self.setMinimumWidth(460)
        self._names = list(labels) or [""]
        self._edits: list[QLineEdit] = []

        root = QVBoxLayout(self)
        info = QLabel(
            f"Mỗi dòng = 1 {unit} {node_name} sinh ra, THEO ĐÚNG THỨ TỰ "
            "trong prompt của bạn.\n"
            f"File 1 = {unit} {node_name} tạo đầu tiên, File 2 = cái thứ hai… "
            "Ghi rõ nhiệm vụ của từng file rồi nối cổng tương ứng sang bước sau.")
        info.setObjectName("Muted")
        info.setWordWrap(True)
        root.addWidget(info)

        top = QHBoxLayout()
        top.addWidget(QLabel(f"Số {unit}:"))
        self.spin = QSpinBox()
        self.spin.setRange(1, 12)
        self.spin.setValue(max(1, len(self._names)))
        self.spin.valueChanged.connect(self._rebuild)
        top.addWidget(self.spin)
        top.addStretch(1)
        root.addLayout(top)

        self.rows_box = QVBoxLayout()
        root.addLayout(self.rows_box)
        self._rebuild(self.spin.value())

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        root.addWidget(bb)

    def _rebuild(self, n: int) -> None:
        cur = [e.text() for e in self._edits] if self._edits else list(self._names)
        while self.rows_box.count():
            w = self.rows_box.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        self._edits = []
        for i in range(n):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(QLabel(f"File {i + 1}:"))
            e = QLineEdit(cur[i] if i < len(cur) else "")
            e.setPlaceholderText("nhiệm vụ của file này (vd: nhân vật / bối cảnh / lời thoại)")
            h.addWidget(e, 1)
            self.rows_box.addWidget(row)
            self._edits.append(e)

    def accept(self) -> None:
        labels = [e.text().strip() for e in self._edits]
        if len(labels) > 1 and any(not label for label in labels):
            QMessageBox.warning(
                self, "Thiếu tên nhánh",
                "Hãy ghi nhiệm vụ cho từng file để nhìn vào sơ đồ biết rõ "
                "File 1, File 2… dùng làm gì.")
            return
        super().accept()

    def labels(self) -> list[str]:
        return [e.text().strip() for e in self._edits]


# --------------------------------------------------------------------------- #
class GraphEditor(QDialog):
    """Full-window graph editor for one item. Emits runRequested(item)."""

    runRequested = Signal(object)

    def __init__(self, item: Item, db, cfg, parent=None) -> None:
        super().__init__(parent)
        self.item = item
        self.db = db
        self.cfg = cfg
        self.setWindowTitle(f"Sơ đồ — {item.name}")
        self.resize(1120, 740)
        self.nodes: dict[str, NodeItem] = {}
        self.edge_items: list[EdgeItem] = []
        self._running_node_ids: set[str] = set()
        self._skipped_node_ids: set[str] = set()
        self._node_events: dict[str, list[dict]] = {}
        self._detail_dialogs: dict[str, NodeDetailsDialog] = {}
        self._edge_anim_timer = QTimer(self)
        self._edge_anim_timer.setInterval(40)
        self._edge_anim_timer.timeout.connect(self._advance_edge_animation)

        self.scene = GraphScene(self)
        self.scene.setSceneRect(-3000, -3000, 6000, 6000)
        self.view = GraphView(self.scene)
        self._build_ui()

        self._seed_if_needed()
        self._load()
        self._fit()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        bar = QHBoxLayout()
        self.add_combo = QComboBox()
        self.add_combo.addItem("+ Thêm node", None)
        for bt in NODE_ORDER:
            self.add_combo.addItem(BLOCK_LABELS[bt], bt.value)
        self.add_combo.activated.connect(self._on_add)
        self.add_combo.setFixedWidth(160)
        run_btn = QPushButton("▶ Chạy")
        run_btn.clicked.connect(lambda: self.runRequested.emit(self.item))
        fit_btn = QPushButton("Vừa khung")
        fit_btn.clicked.connect(self._fit)
        hint = QLabel("Kéo node để di chuyển · kéo từ chấm phải → chấm trái để nối · "
                      "node đủ đầu vào sẽ tự chạy song song · "
                      "▾ trên node GPT/Gemini/Claude để đổi qua lại (giữ nguyên dây) · "
                      "chuột giữa kéo nền · lăn chuột để zoom · Delete để xóa")
        hint.setObjectName("Muted")
        bar.addWidget(self.add_combo)
        bar.addWidget(run_btn)
        bar.addWidget(fit_btn)
        bar.addStretch(1)
        root.addLayout(bar)
        root.addWidget(hint)
        root.addWidget(self.view, 1)

    # -- build from item ---------------------------------------------------
    def _seed_if_needed(self) -> None:
        """Give a never-graphed item a sensible left→right chain so existing
        (linear) items open connected instead of as a pile of nodes."""
        if self.item.edges or not self.item.blocks:
            return
        if not any(b.x or b.y for b in self.item.blocks):
            for i, b in enumerate(self.item.blocks):
                b.x, b.y = i * 220.0, 0.0
        chain = [b for b in self.item.blocks if b.enabled]
        self.item.edges = [Edge(source=a.id, target=b.id) for a, b in zip(chain, chain[1:])]
        self.db.upsert_item(self.item)

    def _load(self) -> None:
        seeded_default = False
        for b in self.item.blocks:
            seeded_default = seed_library_default(b, self.cfg) or seeded_default
            self._add_node_item(b)
        for e in list(self.item.edges):
            self._add_edge_item(e)
        if seeded_default:
            self.persist()

    def _add_node_item(self, block: Block) -> NodeItem:
        n = NodeItem(self, block)
        self.scene.addItem(n)
        self.nodes[block.id] = n
        return n

    def _add_edge_item(self, edge: Edge) -> EdgeItem | None:
        s, d = self.nodes.get(edge.source), self.nodes.get(edge.target)
        if not s or not d:
            return None
        ei = EdgeItem(self, edge, s, d)
        self.scene.addItem(ei)
        self.edge_items.append(ei)
        return ei

    # -- persistence -------------------------------------------------------
    def persist(self) -> None:
        self.db.upsert_item(self.item)

    def refresh_edges_of(self, node: NodeItem) -> None:
        for ei in self.edge_items:
            if ei.src is node or ei.dst is node:
                ei.update_path()

    # -- live execution animation -----------------------------------------
    def handle_engine_event(self, ev: dict) -> None:
        """Reflect executor progress on the open graph without affecting execution.

        While a node is running, every incoming edge is animated in the data-flow
        direction.  Node badges are updated from the same engine events.
        """
        event_type = ev.get("type")
        if event_type == "item_start":
            self._node_events.clear()
            for dialog in list(self._detail_dialogs.values()):
                dialog.reset_run()
            self._running_node_ids.clear()
            self._skipped_node_ids.clear()
            for node in self.nodes.values():
                node.set_status(None)
            self._refresh_bypassed_edges()
            self._set_active_edges(set())
            return

        node_id = str(ev.get("node") or "")
        if node_id in self.nodes:
            self._buffer_node_event(node_id, ev)
            dialog = self._detail_dialogs.get(node_id)
            if dialog is not None:
                dialog.apply_event(ev)

        if event_type == "graph_node_waiting":
            # Đã đủ số node cùng loại chạy song song -> node này xếp hàng. Nói
            # thẳng ra thay vì để nó nằm im không badge: người dùng đọc cái im
            # lặng đó thành "app đơ".
            node = self.nodes.get(str(ev.get("node") or ""))
            if node is not None:
                node.set_status("waiting", f"chờ suất ({ev.get('limit')})")
            return

        if event_type == "graph_node_start":
            node_id = str(ev.get("node") or "")
            if node_id:
                self._running_node_ids.add(node_id)
            node = self.nodes.get(node_id)
            if node is not None:
                node.set_status("running")
            self._set_active_edges(self._running_node_ids)
            return

        if event_type == "graph_node_done":
            node_id = str(ev.get("node") or "")
            node = self.nodes.get(node_id)
            if node is not None:
                node.set_status("done")
            self._running_node_ids.discard(node_id)
            self._set_active_edges(self._running_node_ids)
            return

        if event_type == "graph_node_skipped":
            # Node bị CẮT khỏi lần chạy này: node đích phía sau đã có checkpoint
            # riêng nên không cần nó chạy lại. Dây ra của nó không mang gì cả.
            node_id = str(ev.get("node") or "")
            node = self.nodes.get(node_id)
            if node is not None:
                node.set_status("done", "dùng lại")
            if node_id:
                self._skipped_node_ids.add(node_id)
                self._refresh_bypassed_edges()
                self._set_active_edges(self._running_node_ids)
            return

        if event_type in ("edit_progress", "flow_progress"):
            # Long stages (ffmpeg render, Flow batch) otherwise show only a
            # blinking dot: put the real number on the node badge.
            node = self.nodes.get(str(ev.get("node") or ""))
            if node is not None:
                node.set_status("running", _progress_badge(ev))
            return

        if event_type == "item_done":
            status = str(ev.get("status") or "")
            for node_id in list(self._running_node_ids):
                if str(ev.get("node") or "") != node_id:
                    terminal_event = {**ev, "node": node_id}
                    self._node_events.setdefault(node_id, []).append(terminal_event)
                    dialog = self._detail_dialogs.get(node_id)
                    if dialog is not None:
                        dialog.apply_event(terminal_event)
                node = self.nodes.get(node_id)
                if node is not None:
                    if status in {"failed", "cancelled", "partial",
                                  "completed_with_errors"}:
                        node.set_status("failed")
                    else:
                        node.set_status("done")
            self._running_node_ids.clear()
            self._set_active_edges(set())

    def _buffer_node_event(self, node_id: str, ev: dict) -> None:
        """Giữ lại sự kiện để bảng Chi tiết mở sau vẫn dựng được trạng thái.

        Sự kiện tiến độ chỉ mang con số mới nhất, nên gộp đè lên bản cũ cùng
        loại/profile. Không gộp thì một lần chạy dài tích hàng chục nghìn sự
        kiện, và mở Chi tiết giữa chừng phải phát lại hết — đúng lúc treo máy.
        """
        events = self._node_events.setdefault(node_id, [])
        payload = dict(ev)
        kind = str(ev.get("type") or "")
        if kind in COLLAPSIBLE_EVENTS:
            key = (kind, str(ev.get("profile") or ""))
            for pos in range(len(events) - 1, -1, -1):
                previous = events[pos]
                if (str(previous.get("type") or ""),
                        str(previous.get("profile") or "")) == key:
                    events[pos] = payload
                    return
        events.append(payload)

    def open_node_details(self, node: NodeItem) -> None:
        """Open or focus the non-modal live detail table for ``node``."""
        block_id = node.block.id
        current = self._detail_dialogs.get(block_id)
        if current is not None:
            current.show()
            current.raise_()
            current.activateWindow()
            return
        dialog = NodeDetailsDialog(self.item, node.block, self.db, self.cfg, self)
        dialog.setAttribute(Qt.WA_DeleteOnClose, True)
        self._detail_dialogs[block_id] = dialog
        for event in self._node_events.get(block_id, []):
            dialog.apply_event(event)
        dialog.destroyed.connect(
            lambda _obj=None, bid=block_id: self._detail_dialogs.pop(bid, None))
        dialog.show()

    def _refresh_bypassed_edges(self) -> None:
        for edge_item in self.edge_items:
            edge_item.set_bypassed(
                edge_item.edge.source in self._skipped_node_ids)

    def _set_active_edges(self, target_node_ids: set[str]) -> None:
        any_active = False
        for edge_item in self.edge_items:
            # Node đang chạy thì mọi dây VÀO nó sáng lên — trừ dây đến từ một
            # node bị bỏ qua: dây đó không mang dữ liệu nào lần này, cho chạy
            # hoạt ảnh trên đó là nói dối người xem.
            active = (edge_item.edge.target in target_node_ids
                      and edge_item.edge.source not in self._skipped_node_ids)
            edge_item.set_active(active)
            any_active = any_active or active
        if any_active:
            if not self._edge_anim_timer.isActive():
                self._edge_anim_timer.start()
        else:
            self._edge_anim_timer.stop()

    def _advance_edge_animation(self) -> None:
        active = False
        for edge_item in self.edge_items:
            if edge_item._active:
                edge_item.advance_dash()
                active = True
        if not active:
            self._edge_anim_timer.stop()

    # -- editing -----------------------------------------------------------
    def _on_add(self, idx: int) -> None:
        val = self.add_combo.itemData(idx)
        self.add_combo.setCurrentIndex(0)
        if not val:
            return
        b = Block(type=BlockType(val))
        seed_library_default(b, self.cfg)
        center = self.view.mapToScene(self.view.viewport().rect().center())
        b.x, b.y = float(center.x()), float(center.y())
        self.item.blocks.append(b)
        self._add_node_item(b)
        self.persist()

    def edit_block(self, node: NodeItem) -> None:
        if BlockParamsDialog(node.block, self).exec():
            save_library_default(node.block, self.cfg)
            node.rebuild()
            self._prune_edges()
            self.persist()

    def add_edge(self, src_node: NodeItem, src_index: int, dst_node: NodeItem,
                 dst_index: int = 0) -> None:
        if self._creates_cycle(src_node.block.id, dst_node.block.id):
            QMessageBox.warning(self, "Vòng lặp", "Không thể nối tạo thành vòng lặp.")
            return
        for ei in self.edge_items:
            if (ei.edge.source == src_node.block.id and ei.edge.source_port == src_index
                    and ei.edge.target == dst_node.block.id
                    and ei.edge.target_port == dst_index):
                return  # already connected
        e = Edge(source=src_node.block.id, target=dst_node.block.id,
                 source_port=src_index, target_port=dst_index)
        self.item.edges.append(e)
        self._add_edge_item(e)
        self.persist()

    def _creates_cycle(self, src_id: str, dst_id: str) -> bool:
        if src_id == dst_id:
            return True
        adj: dict[str, list[str]] = {}
        for ei in self.edge_items:
            adj.setdefault(ei.edge.source, []).append(ei.edge.target)
        seen: set[str] = set()
        stack = [dst_id]
        while stack:
            n = stack.pop()
            if n == src_id:
                return True
            if n in seen:
                continue
            seen.add(n)
            stack.extend(adj.get(n, []))
        return False

    def node_menu(self, node: NodeItem, screen_pos) -> None:
        m = QMenu(self)
        m.addAction("Xem chi tiết", lambda: self.open_node_details(node))
        m.addSeparator()
        m.addAction("Sửa tham số", lambda: self.edit_block(node))
        m.addAction("Tắt" if node.block.enabled else "Bật", lambda: self._toggle(node))
        if node.block.type in SWAP_CHOICES:
            sub = m.addMenu("Đổi loại node")
            self._fill_swap_menu(sub, node)
        if node.block.type in BRANCHABLE:
            m.addAction("Đặt số nhánh ra (file)…", lambda: self._set_branches(node))
        m.addAction("Nhân bản", lambda: self._duplicate(node))
        m.addSeparator()
        m.addAction("Xóa", lambda: self._remove_node(node, persist=True))
        m.exec(screen_pos)

    # -- đổi loại node (GPT ⇄ Gemini ⇄ Claude) -----------------------------
    def swap_menu(self, node: NodeItem, screen_pos) -> None:
        """Danh sách nhỏ hiện ngay dưới mũi tên ▾ của node."""
        if node.block.type not in SWAP_CHOICES:
            return
        m = QMenu(self)
        self._fill_swap_menu(m, node)
        m.exec(screen_pos)

    def _fill_swap_menu(self, menu: QMenu, node: NodeItem) -> None:
        for bt in SWAP_CHOICES[node.block.type]:
            act = menu.addAction(BLOCK_LABELS.get(bt, bt.value))
            act.setCheckable(True)
            if bt == node.block.type:
                act.setChecked(True)
                act.setEnabled(False)
                continue
            act.triggered.connect(
                lambda _checked=False, target=bt: self.swap_node_type(node, target))

    def swap_node_type(self, node: NodeItem, new_type: BlockType) -> None:
        """Đổi loại node tại chỗ: dây nối, nhánh ra và vị trí giữ nguyên."""
        if new_type == node.block.type:
            return
        if node.block.id in self._running_node_ids:
            # Executor cầm thẳng đối tượng Block và đọc .type đúng lúc node
            # chạy: đổi giữa chừng là đổi luôn nền tảng của lượt đang chạy.
            QMessageBox.information(
                self, "Node đang chạy",
                "Node này đang chạy. Đợi nó xong (hoặc dừng mục) rồi hãy đổi loại.")
            return
        target_label = BLOCK_LABELS.get(new_type, new_type.value)
        if produces_images(node.block) and not nodes.attr(
                new_type, "image_capable", False):
            # Loại đích không vẽ ảnh (vd Claude). Nói trước, vì node đang được
            # nối vào Đổi tên / Ghép video như một nguồn ảnh: đổi xong là nhánh
            # đó hết ra ảnh.
            answer = QMessageBox.question(
                self, f"{target_label} không tạo ảnh",
                f"Node đang đặt «Đầu ra mỗi nhánh = ảnh». {target_label} "
                "chỉ tạo file văn bản, nên cài đặt đó sẽ bị bỏ và các nhánh ra "
                "chuyển thành file .txt.\n\nVẫn đổi?")
            if answer != QMessageBox.Yes:
                return
        losing = dropped_content_labels(node.block, new_type)
        if losing:
            # Đổi Prompt ⇄ Đọc danh sách: hai loại chứa nội dung ở hai ô khác
            # nhau, nên nội dung đang gõ không đi theo được. Mất chữ thì phải
            # hỏi trước, không im lặng xoá.
            answer = QMessageBox.question(
                self, f"Đổi sang {target_label}",
                f"{target_label} không có ô {', '.join(f'«{name}»' for name in losing)}, "
                "nên nội dung đang có ở đó sẽ bị bỏ. Dây nối, vị trí và các ô "
                "còn lại giữ nguyên.\n\nVẫn đổi?")
            if answer != QMessageBox.Yes:
                return
        if not swap_block_type(node.block, new_type):
            return
        dialog = self._detail_dialogs.pop(node.block.id, None)
        if dialog is not None:
            # Bảng chi tiết đọc kết quả theo thư mục của loại cũ; mở lại là ra
            # đúng của loại mới.
            dialog.close()
        self._node_events.pop(node.block.id, None)
        node.set_status(None)
        node.rebuild()
        node.update()
        self._prune_edges()
        self.persist()

    def _toggle(self, node: NodeItem) -> None:
        node.block.enabled = not node.block.enabled
        node.update()
        self.persist()

    def _duplicate(self, node: NodeItem) -> None:
        src = node.block
        clone = Block(type=src.type, enabled=src.enabled,
                      params=copy.deepcopy(src.params), x=src.x + 40, y=src.y + 40)
        self.item.blocks.append(clone)
        self._add_node_item(clone)
        self.persist()

    def _set_branches(self, node: NodeItem) -> None:
        cur = [str(x) for x in (node.block.params.get("outputs") or [])]
        dlg = BranchDialog(
            cur, self, BLOCK_LABELS.get(node.block.type, node.block.type.value),
            unit="ảnh" if produces_images(node.block) else "file .txt")
        if not dlg.exec():
            return
        labs = dlg.labels()
        if len(labs) >= 2 or (len(labs) == 1 and labs[0]):
            node.block.params["outputs"] = labs
        else:
            node.block.params.pop("outputs", None)  # back to a single default output
        node.rebuild()
        self._prune_edges()
        self.persist()

    # -- deletion ----------------------------------------------------------
    def delete_selected(self) -> None:
        changed = False
        for ei in list(self.edge_items):
            if ei.isSelected():
                self._remove_edge(ei)
                changed = True
        for node in list(self.nodes.values()):
            if node.isSelected():
                self._remove_node(node)
                changed = True
        if changed:
            self.persist()

    def _remove_edge(self, ei: EdgeItem) -> None:
        if ei in self.edge_items:
            self.edge_items.remove(ei)
        if ei.edge in self.item.edges:
            self.item.edges.remove(ei.edge)
        self.scene.removeItem(ei)

    def _remove_node(self, node: NodeItem, persist: bool = False) -> None:
        for ei in [e for e in self.edge_items if e.src is node or e.dst is node]:
            self._remove_edge(ei)
        if node.block in self.item.blocks:
            self.item.blocks.remove(node.block)
        self.nodes.pop(node.block.id, None)
        self.scene.removeItem(node)
        self._cancel_queued_uploads(node.block.id)
        if persist:
            self.persist()

    def _cancel_queued_uploads(self, block_id: str) -> None:
        """Xóa node Đăng YouTube thì hủy luôn các lượt nó đã xếp lịch.

        Node ghi việc vào hàng đợi rồi kết thúc ngay, nên việc sống lâu hơn node.
        Không dọn theo thì node biến mất khỏi sơ đồ mà video vẫn cứ lên kênh.
        Chỉ đụng việc CHƯA ĐĂNG — lịch sử video đã lên (kèm link) phải giữ.
        """
        dropped = self.db.delete_youtube_jobs(
            node_id=block_id, statuses=("pending", "running"))
        if dropped:
            QMessageBox.information(
                self, "Đã hủy lượt đăng",
                f"Node vừa xóa còn {dropped} lượt đăng YouTube đang chờ trong hàng "
                "đợi. Đã hủy hết — sẽ không có video nào lên kênh nữa.")

    def _prune_edges(self) -> None:
        """Drop edges whose source port no longer exists (after fewer branches)."""
        for ei in list(self.edge_items):
            s = self.nodes.get(ei.edge.source)
            if s and ei.edge.source_port >= len(s.out_ports):
                self._remove_edge(ei)

    # -- view helpers ------------------------------------------------------
    def _fit(self) -> None:
        if not self.nodes:
            return
        rect = self.scene.itemsBoundingRect().adjusted(-60, -60, 60, 60)
        self.view.fitInView(rect, Qt.KeepAspectRatio)

    def closeEvent(self, e) -> None:
        self.persist()
        super().closeEvent(e)
