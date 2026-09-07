"""Excel nhập hàng loạt: bảng phải GỌN, phải đủ node, và chở theo thông số mẫu.

Một mẫu Prompt → GPT → Flow → Voice → Edit → Đăng YouTube có hơn tám mươi tham
số. Đổ hết vào bảng nhập thì không ai dò nổi cột nào là cột nào, mà chín phần
mười trong số đó là cài đặt tái dùng của mẫu chứ không đổi theo từng mục. Nhóm
test này khoá bốn điều:

* bảng chỉ giữ ô thật sự đổi theo từng mục (Voice, Edit không có cột nào),
* node Đăng YouTube — thứ trước đây bị bỏ sót hoàn toàn — chọn được KÊNH,
  giờ đăng và nhãn AI cho từng mục,
* dòng 2 của chính sheet nhập ghi thông số mẫu đang cài, dữ liệu từ dòng 3,
* thông số của MỌI node vẫn xem được trong file, ở sheet HUONG_DAN.
"""
from __future__ import annotations

import dataclasses
import pathlib
import zipfile
from xml.etree import ElementTree as ET

import pytest

import app.nodes as nodes  # noqa: F401 - nạp registry trước khi đọc BlockType
from app.core import template_excel as tx
from app.core.models import Block, BlockType, Edge, WorkflowTemplate

_NS = tx._XLSX_NS


def _template(*, branches=("Kịch bản", "Mô tả ảnh"), wire_second_branch=False):
    """Mẫu giống sơ đồ thật: Prompt → GPT (2 nhánh) → Flow, kèm Voice, Edit, YouTube."""
    blocks = [
        Block(id="b-prompt", type=BlockType.PROMPT, params={"text": ""}),
        Block(id="b-gpt", type=BlockType.GPT, params={"outputs": list(branches)}),
        Block(id="b-flow", type=BlockType.FLOW, params={"model": "Veo 3.1 - Lite"}),
        Block(id="b-voice", type=BlockType.VOICE,
              params={"voice_mode": "fixed", "voice_id": "vi_nam_1", "speed": 1.1}),
        Block(id="b-edit", type=BlockType.EDIT, params={"resolution": "1080p"}),
        Block(id="b-youtube", type=BlockType.YOUTUBE,
              params={"profile": "kenh-cu", "publish_at": "18h-20h",
                      "visibility": "public", "end_screen": True}),
    ]
    edges = [Edge(id="e1", source="b-prompt", source_port=0,
                  target="b-gpt", target_port=0)]
    if wire_second_branch:
        edges.append(Edge(id="e2", source="b-gpt", source_port=1,
                          target="b-flow", target_port=0))
    return WorkflowTemplate(id="tpl-1", name="Mẫu thử", blocks=blocks, edges=edges)


def _headers(template) -> list[str]:
    return [col.header for col in tx.columns_for_template(template)]


def _header_like(template, prefix: str) -> str:
    return next(h for h in _headers(template) if h.startswith(prefix))


def _fill(path: pathlib.Path, rows: list[dict[str, str]]) -> None:
    """Điền dữ liệu vào NHAP_DU_LIEU đúng như người dùng gõ: bắt đầu từ dòng 3."""
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    sheet = ET.fromstring(parts["xl/worksheets/sheet1.xml"])
    head = sheet.find(f"{{{_NS}}}sheetData").find(f"{{{_NS}}}row")
    index = {(cell.find(f".//{{{_NS}}}t").text or ""): tx._cell_col_index(cell.attrib["r"])
             for cell in head.findall(f"{{{_NS}}}c")}
    xml = []
    for number, values in enumerate(rows, start=tx.FIRST_DATA_ROW):
        cells = "".join(tx._cell(f"{tx._column_ref(index[header])}{number}", value)
                        for header, value in values.items())
        xml.append(f'<row r="{number}">{cells}</row>')
    parts["xl/worksheets/sheet1.xml"] = (
        parts["xl/worksheets/sheet1.xml"].decode("utf-8")
        .replace("</sheetData>", "".join(xml) + "</sheetData>").encode("utf-8"))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, blob in parts.items():
            archive.writestr(name, blob)


def _roundtrip(tmp_path, template, rows, **kwargs):
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path)
    _fill(path, rows)
    return tx.items_from_template_excel(template, path, **kwargs)


def _block(item, block_type):
    return next(b for b in item.blocks if b.type is block_type)


def _sheet_text(path: pathlib.Path, sheet_name: str) -> str:
    with zipfile.ZipFile(path) as archive:
        return archive.read(tx._workbook_sheet_paths(archive)[sheet_name]).decode("utf-8")


def _branching_gpt(monkeypatch):
    """Cho node GPT khai thêm "outputs" để cột Số nhánh ra xuất hiện trở lại."""
    from app.nodes import registry

    original = registry.spec_for
    patched = dataclasses.replace(original(BlockType.GPT),
                                  excel_keys=("output_kind", "outputs"))
    monkeypatch.setattr(registry, "spec_for", lambda block_type: (
        patched if str(getattr(block_type, "value", block_type)) == BlockType.GPT.value
        else original(block_type)))


# -- bảng gọn --------------------------------------------------------------
def test_only_per_item_parameters_get_a_column():
    template = _template()
    headers = _headers(template)

    # Voice và Ghép video chạy hoàn toàn bằng thông số của mẫu: không cột nào.
    assert not [h for h in headers if h.startswith("Voice")]
    assert not [h for h in headers if h.startswith("Ghép video")]
    # Flow có 35 tham số nhưng chỉ nhân vật là thứ đổi theo từng mục.
    flow = [h for h in headers if h.startswith("Flow")]
    assert len(flow) == 4 and all("nhân vật" in h.lower() for h in flow)
    # Model/encoder/độ phân giải là cài đặt tái dùng — không lên bảng nhập.
    assert not [h for h in headers if "Model" in h or "Encoder" in h]
    # Cả mẫu 6 node vẫn dưới 15 cột thay vì hơn 80 như trước.
    assert len(headers) < 15


def test_gpt_only_asks_whether_the_branch_is_an_image():
    """Node AI chỉ còn ĐÚNG một ô: nhánh này ra ảnh hay ra .txt."""
    gpt = [h for h in _headers(_template()) if h.startswith("GPT")]
    assert gpt == ["GPT A | Đầu ra mỗi nhánh"]


def test_settings_that_belong_to_the_template_take_no_column():
    """Tệp đính kèm, số nhánh, số lần thử lại: sửa trên sơ đồ, không phải ở Excel."""
    headers = _headers(_template())
    assert not [h for h in headers if "đính kèm" in h.lower()]
    assert not [h for h in headers if "Số nhánh" in h]
    assert not [h for h in headers if "thử lại" in h.lower()]


def test_prompt_stays_required_and_short_named():
    headers = _headers(_template())
    assert "Prompt A [BẮT BUỘC]" in headers


# -- node đăng bài ----------------------------------------------------------
def test_publisher_node_can_pick_the_channel_per_item():
    """Cùng một mẫu nhưng mỗi lô đăng một kênh — phải chọn được ngay trong Excel."""
    headers = [h for h in _headers(_template()) if h.startswith("Đăng YouTube")]
    assert len(headers) == 3
    assert any("Kênh đăng" in h for h in headers)
    assert any("Giờ đăng" in h for h in headers)
    assert any("AI use" in h for h in headers)
    # End screen, playlist, timeout… là cài đặt của mẫu, không lên bảng.
    assert not [h for h in headers if "End screen" in h or "timeout" in h.lower()]


def test_channel_and_publish_time_reach_the_item(tmp_path):
    template = _template()
    items = _roundtrip(tmp_path, template, [{
        "Prompt A [BẮT BUỘC]": "x",
        _header_like(template, "Đăng YouTube A | Kênh đăng"): "Kênh Số 2",
        _header_like(template, "Đăng YouTube A | Giờ đăng"): "21h",
    }])
    youtube = _block(items[0], BlockType.YOUTUBE)
    assert youtube.params["profile"] == "Kênh Số 2"
    assert youtube.params["publish_at"] == "21h"
    # Ô để trống thì giữ nguyên cài đặt của mẫu.
    assert youtube.params["end_screen"] is True


def test_a_channel_name_that_does_not_exist_is_refused(tmp_path):
    """Gõ nhầm tên kênh phải lộ ra LÚC NHẬP, không phải tới giờ đăng mới biết."""
    template = _template()
    with pytest.raises(tx.TemplateExcelError) as exc:
        _roundtrip(tmp_path, template, [{
            "Prompt A [BẮT BUỘC]": "x",
            _header_like(template, "Đăng YouTube A | Kênh đăng"): "kênh ma",
        }], profile_names={"p-1": "Kênh Số 2"})
    assert "không thấy profile" in str(exc.value)


def test_a_channel_name_that_exists_passes_the_check(tmp_path):
    template = _template()
    items = _roundtrip(tmp_path, template, [{
        "Prompt A [BẮT BUỘC]": "x",
        _header_like(template, "Đăng YouTube A | Kênh đăng"): "kênh số 2",
    }], profile_names={"p-1": "Kênh Số 2"})
    assert _block(items[0], BlockType.YOUTUBE).params["profile"] == "kênh số 2"


# -- thông số mẫu nằm ngay trên bảng nhập -----------------------------------
def test_the_data_sheet_prints_the_template_settings_on_row_two(tmp_path):
    template = _template()
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path)
    with zipfile.ZipFile(path) as archive:
        rows = tx._read_sheet_rows(archive, "xl/worksheets/sheet1.xml", [])
    headers = {index: str(value) for index, value in rows[1].items()}
    settings = {headers[index]: str(value) for index, value in rows[2].items()}
    assert settings["Tên mục"].startswith("▼ THÔNG SỐ MẪU ĐANG CÀI")
    assert settings[_header_like(template, "Đăng YouTube A | Giờ đăng")] == "18h-20h"
    assert settings[_header_like(template, "Đăng YouTube A | Kênh đăng")] == "kenh-cu"


def test_the_settings_row_shows_the_channel_name_not_the_gpm_id(tmp_path):
    template = _template()
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path, {"kenh-cu": "Kênh Số 1"})
    with zipfile.ZipFile(path) as archive:
        rows = tx._read_sheet_rows(archive, "xl/worksheets/sheet1.xml", [])
    headers = {index: str(value) for index, value in rows[1].items()}
    settings = {headers[index]: str(value) for index, value in rows[2].items()}
    assert settings[_header_like(template, "Đăng YouTube A | Kênh đăng")] == "Kênh Số 1"


def test_row_two_never_becomes_an_item(tmp_path):
    """Dòng thông số là bản in để xem — gõ đè lên nó cũng không sinh mục."""
    template = _template()
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path)
    _fill(path, [{"Tên mục": "Mục thật", "Prompt A [BẮT BUỘC]": "x"}])
    items = tx.items_from_template_excel(template, path)
    assert [item.name for item in items] == ["Mục thật"]


def test_an_empty_sheet_points_at_row_three(tmp_path):
    template = _template()
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path)
    with pytest.raises(tx.TemplateExcelError) as exc:
        tx.items_from_template_excel(template, path)
    assert "DÒNG 3" in str(exc.value)


# -- số nhánh (node phải tự khai mới có cột) --------------------------------
def test_branch_count_accepts_a_plain_number(tmp_path, monkeypatch):
    _branching_gpt(monkeypatch)
    items = _roundtrip(tmp_path, _template(), [
        {"Tên mục": "Ba nhánh", "Prompt A [BẮT BUỘC]": "x",
         "GPT A | Số nhánh ra": "3"}])
    assert _block(items[0], BlockType.GPT).params["outputs"] == [
        "Nhánh 1", "Nhánh 2", "Nhánh 3"]


def test_branch_names_can_be_typed_out(tmp_path, monkeypatch):
    _branching_gpt(monkeypatch)
    items = _roundtrip(tmp_path, _template(), [
        {"Prompt A [BẮT BUỘC]": "x",
         "GPT A | Số nhánh ra": "Kịch bản; Mô tả ảnh; Tiêu đề"}])
    assert _block(items[0], BlockType.GPT).params["outputs"] == [
        "Kịch bản", "Mô tả ảnh", "Tiêu đề"]


def test_one_branch_falls_back_to_the_node_default(tmp_path, monkeypatch):
    _branching_gpt(monkeypatch)
    items = _roundtrip(tmp_path, _template(), [
        {"Prompt A [BẮT BUỘC]": "x", "GPT A | Số nhánh ra": "1"}])
    assert "outputs" not in _block(items[0], BlockType.GPT).params


def test_blank_branch_cell_keeps_the_template_branches(tmp_path):
    items = _roundtrip(tmp_path, _template(), [{"Prompt A [BẮT BUỘC]": "x"}])
    assert _block(items[0], BlockType.GPT).params["outputs"] == ["Kịch bản", "Mô tả ảnh"]


def test_cutting_branches_below_a_wired_port_is_refused(tmp_path, monkeypatch):
    """Rút nhánh xuống dưới cổng đang có dây thì node dưới mất đầu vào."""
    _branching_gpt(monkeypatch)
    template = _template(wire_second_branch=True)
    with pytest.raises(tx.TemplateExcelError) as exc:
        _roundtrip(tmp_path, template, [
            {"Prompt A [BẮT BUỘC]": "x", "GPT A | Số nhánh ra": "1"}])
    assert "nối dây từ 2 nhánh" in str(exc.value)


def test_absurd_branch_counts_are_refused(tmp_path, monkeypatch):
    _branching_gpt(monkeypatch)
    with pytest.raises(tx.TemplateExcelError) as exc:
        _roundtrip(tmp_path, _template(), [
            {"Prompt A [BẮT BUỘC]": "x", "GPT A | Số nhánh ra": "999"}])
    assert f"1 đến {tx.MAX_BRANCHES}" in str(exc.value)


# -- thông số của mẫu đi kèm ------------------------------------------------
def test_the_guide_sheet_lists_every_node_of_the_template(tmp_path):
    template = _template()
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path)
    with zipfile.ZipFile(path) as archive:
        # Bảng thông số đã gộp vào HUONG_DAN, không còn sheet thứ ba để lạc.
        assert set(tx._workbook_sheet_paths(archive)) == {
            "NHAP_DU_LIEU", "HUONG_DAN", "_META"}
    guide = _sheet_text(path, "HUONG_DAN")
    # Thông số bị bỏ khỏi bảng nhập vẫn phải xem được trong file tải về.
    assert "vi_nam_1" in guide and "Veo 3.1 - Lite" in guide and "1080p" in guide
    # Kể cả node không có một cột nào ở bảng nhập.
    assert "Voice A" in guide and "Ghép video (Edit) A" in guide

    rows = {(node, param): value for node, param, value, _ in
            tx.template_settings_rows(template)}
    assert rows[("Voice A", "Tốc độ nói (1.0 = chuẩn)")] == "1.1"
    assert rows[("GPT A", "Số nhánh ra")] == "2 nhánh: Kịch bản; Mô tả ảnh"
    editable = {(node, param): flag for node, param, _, flag in
                tx.template_settings_rows(template)}
    assert editable[("Voice A", "Tốc độ nói (1.0 = chuẩn)")] == "Không"
    assert editable[("GPT A", "Đầu ra mỗi nhánh")] == "Có"


def test_untouched_settings_survive_the_import(tmp_path):
    """Bỏ cột đi không được làm mất giá trị — mục sinh ra phải giữ nguyên."""
    items = _roundtrip(tmp_path, _template(), [{"Prompt A [BẮT BUỘC]": "xin chào"}])
    voice = _block(items[0], BlockType.VOICE)
    assert voice.params["voice_id"] == "vi_nam_1" and voice.params["speed"] == 1.1
    assert _block(items[0], BlockType.FLOW).params["model"] == "Veo 3.1 - Lite"
    assert _block(items[0], BlockType.EDIT).params["resolution"] == "1080p"
    assert _block(items[0], BlockType.YOUTUBE).params["profile"] == "kenh-cu"


def test_a_workbook_from_an_older_layout_is_rejected_with_advice(tmp_path):
    """Đổi bộ cột thì chữ ký đổi theo, file cũ phải bị chặn chứ không nhập nhầm."""
    template = _template()
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path)
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    meta = parts["xl/worksheets/sheet3.xml"].decode("utf-8").replace(
        tx.schema_signature(template), "chu-ky-cu")
    parts["xl/worksheets/sheet3.xml"] = meta.encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, blob in parts.items():
            archive.writestr(name, blob)
    with pytest.raises(tx.TemplateExcelError) as exc:
        tx.items_from_template_excel(template, path)
    assert "tải lại Excel mẫu mới" in str(exc.value)


def test_a_workbook_from_the_previous_format_is_rejected(tmp_path):
    """File v1 có dữ liệu ngay dòng 2 — nhập bằng luật mới là mất một mục."""
    template = _template()
    path = tmp_path / "nhap.xlsx"
    tx.export_template_excel(template, path)
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts["xl/worksheets/sheet3.xml"] = parts["xl/worksheets/sheet3.xml"].decode(
        "utf-8").replace(">2<", ">1<").encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, blob in parts.items():
            archive.writestr(name, blob)
    with pytest.raises(tx.TemplateExcelError) as exc:
        tx.items_from_template_excel(template, path)
    assert "Hãy tải lại Excel mẫu mới" in str(exc.value)


# -- khai báo của node ------------------------------------------------------
def test_every_node_that_takes_attachments_blanks_them_when_saving_a_template():
    """Tệp đính kèm là của lần chạy: lưu mẫu phải xoá, dù không còn cột Excel."""
    for spec in nodes.all_specs():
        if not spec.accepts_attachments:
            continue
        blank = dict(spec.template_blank or {})
        assert blank.get("attachments") == [], f"{spec.type} quên xoá attachments"


def test_flow_nodes_blank_every_character_slot():
    """Nhân vật là nội dung của lần chạy — bỏ sót ô nào là mẫu dính ảnh cũ."""
    for spec in nodes.all_specs():
        keys = {key for key, *_ in nodes.schemas().get(BlockType(spec.type), [])}
        characters = {key for key in keys if key.startswith("character_")}
        if not characters:
            continue
        assert characters <= set(spec.template_blank or {}), (
            f"{spec.type} còn ô nhân vật không được xoá khi lưu mẫu")
        # …và vẫn nhập được từng mục, vì node tự khai chúng trong excel_keys.
        assert characters <= set(tx.excel_param_keys(BlockType(spec.type)))


def test_a_node_can_override_which_keys_reach_the_workbook(monkeypatch):
    """Luật suy ra không hợp với node nào thì node đó tự khai, không sửa lõi."""
    from app.nodes import registry

    original = registry.spec_for
    voice = dataclasses.replace(original(BlockType.VOICE), excel_keys=("speed",))
    monkeypatch.setattr(registry, "spec_for", lambda block_type: (
        voice if str(getattr(block_type, "value", block_type)) == BlockType.VOICE.value
        else original(block_type)))

    assert tx.excel_param_keys(BlockType.VOICE) == ("speed",)
    assert [h for h in _headers(_template()) if h.startswith("Voice")] == [
        "Voice A | Tốc độ nói (1.0 = chuẩn)"]
