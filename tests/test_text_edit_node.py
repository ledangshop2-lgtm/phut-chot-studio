"""Node Sửa văn bản: dọn rác AI, thay chữ, bọc khuôn — ngay trên sơ đồ.

Ba thứ phải chắc chắn đúng, vì kết quả của node này đi thẳng vào prompt Flow và
vào giọng đọc Voice:

* rác markdown bị bóc mà CHỮ giữ nguyên;
* ô "Thay bằng" là chữ thật, không bị hiểu thành mã regex;
* gói dữ liệu là FILE THẬT không bao giờ bị sửa thành đường dẫn hỏng.
"""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace

from app import nodes
from app.core.models import BlockType
from app.engine.stage import StageOutput
from app.nodes import text_edit


def _run(params: dict, packets: list[StageOutput]):
    ctx = SimpleNamespace(
        inputs=packets, params=params,
        block=SimpleNamespace(params=params),
        is_file_packet=lambda packet: bool(packet.file)
        and str(packet.value) == str(packet.file))
    return asyncio.run(text_edit.run(ctx))


class TransformTests(unittest.TestCase):
    def edit(self, text: str, **params) -> str:
        return text_edit.transform(text, params)

    # -- dọn markdown ------------------------------------------------------
    def test_markdown_is_stripped_but_the_words_stay(self):
        text = "## Cảnh 1\n- **Cá voi** xanh bơi trong *ánh nắng*"

        out = self.edit(text, strip_markdown=True)

        self.assertEqual(out, "Cảnh 1\nCá voi xanh bơi trong ánh nắng")

    def test_a_code_fence_and_a_link_are_unwrapped(self):
        out = self.edit("```\nxem [tại đây](https://a.b/c)\n```",
                        strip_markdown=True)

        self.assertEqual(out, "xem tại đây")

    def test_quotes_around_the_whole_line_are_removed(self):
        self.assertEqual(self.edit('"Cá voi xanh"'), "Cá voi xanh")
        self.assertEqual(self.edit("“Cá voi xanh”"), "Cá voi xanh")
        # Dấu nháy Ở GIỮA câu là nội dung, không được đụng vào.
        self.assertEqual(self.edit('Cá voi "xanh" bơi'), 'Cá voi "xanh" bơi')

    def test_extra_spaces_collapse(self):
        self.assertEqual(self.edit("  Cá   voi    xanh  "), "Cá voi xanh")

    # -- thay chữ ----------------------------------------------------------
    def test_plain_find_and_replace_ignores_case_by_default(self):
        out = self.edit("Cá VOI xanh", find="voi", replace="heo")

        self.assertEqual(out, "Cá heo xanh")

    def test_the_replacement_is_literal_text_not_a_regex_backreference(self):
        """Người dùng gõ \\1 trong ô Thay bằng là muốn đúng hai ký tự đó."""
        out = self.edit("giá 100k", find="100k", replace=r"\1 nghìn")

        self.assertEqual(out, r"giá \1 nghìn")

    def test_regex_mode_can_delete_a_pattern(self):
        out = self.edit("Cảnh 12: cá voi", find=r"^Cảnh \d+:\s*", replace="",
                        regex=True)

        self.assertEqual(out, "cá voi")

    def test_a_broken_regex_says_so_instead_of_crashing_the_run(self):
        with self.assertRaises(RuntimeError) as caught:
            self.edit("gì đó", find="(", replace="", regex=True)

        self.assertIn("biểu thức chính quy", str(caught.exception))

    # -- khuôn, kiểu chữ, độ dài -------------------------------------------
    def test_the_template_wraps_the_line(self):
        out = self.edit("cá voi xanh", template="cinematic shot, {}, 4k")

        self.assertEqual(out, "cinematic shot, cá voi xanh, 4k")

    def test_a_template_without_a_placeholder_is_appended(self):
        out = self.edit("cá voi", template=", 4k")

        self.assertEqual(out, "cá voi, 4k")

    def test_case_modes(self):
        self.assertEqual(self.edit("cá VOI", case="CHỮ HOA"), "CÁ VOI")
        self.assertEqual(self.edit("cá VOI", case="chữ thường"), "cá voi")
        self.assertEqual(self.edit("cá voi", case="Viết Hoa Từng Từ"), "Cá Voi")
        self.assertEqual(self.edit("cá VOI xanh", case="Viết hoa đầu dòng"),
                         "Cá voi xanh")

    def test_cutting_stops_at_a_word_boundary(self):
        out = self.edit("Cá voi xanh bơi trong ánh nắng", max_chars=12)

        self.assertEqual(out, "Cá voi xanh")

    def test_the_template_is_applied_after_the_cut(self):
        """Cắt là để vừa ô tiêu đề; khuôn nằm ngoài phần bị cắt."""
        out = self.edit("Cá voi xanh bơi", max_chars=6, template="[{}]")

        self.assertEqual(out, "[Cá voi]")

    # -- chạy trên sơ đồ ---------------------------------------------------
    def test_each_incoming_line_is_edited_on_its_own(self):
        ports = _run({"template": "{} — 4k"},
                     [StageOutput("một"), StageOutput("hai")])

        self.assertEqual([packet.value for packet in ports[0]],
                         ["một — 4k", "hai — 4k"])

    def test_a_real_file_packet_passes_through_untouched(self):
        packet = StageOutput(r"D:\out\1.mp4", r"D:\out\1.mp4")

        ports = _run({"case": "CHỮ HOA", "template": "[{}]"}, [packet])

        self.assertEqual(ports[0][0].value, r"D:\out\1.mp4")
        self.assertEqual(ports[0][0].file, r"D:\out\1.mp4")

    def test_a_line_that_becomes_empty_is_dropped(self):
        ports = _run({"find": "bỏ đi", "replace": ""},
                     [StageOutput("bỏ đi"), StageOutput("giữ lại")])

        self.assertEqual([packet.value for packet in ports[0]], ["giữ lại"])

    def test_the_node_is_registered_as_a_replayable_transform(self):
        spec = nodes.spec_for(BlockType("text_edit"))

        self.assertIsNotNone(spec)
        self.assertTrue(spec.replayable_repair)
        self.assertEqual(spec.category.value, "transform")


if __name__ == "__main__":
    unittest.main()
