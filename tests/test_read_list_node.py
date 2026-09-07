"""Node Đọc danh sách: lấy việc sẵn từ .xlsx/.csv/.txt vào sơ đồ.

Cùng một đường đọc file với node "Điền thêm vào cuối", nên bộ test này khoá lại
đúng những chỗ người dùng hay chạm: chọn cột theo tên/chữ cái/số, đoán dòng
tiêu đề, bỏ cột STT khi lấy cả dòng, và báo lỗi ĐỌC ĐƯỢC khi gõ sai cột.
"""
from __future__ import annotations

import asyncio
import pathlib
import tempfile
import unittest
from types import SimpleNamespace

from app import nodes
from app.core.models import BlockType
from app.nodes import _appender, read_list


def _run(params: dict):
    ctx = SimpleNamespace(block=SimpleNamespace(params=params), params=params)
    return asyncio.run(read_list.run(ctx))


class ReadListTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def write(self, name: str, text: str) -> pathlib.Path:
        path = self.tmp / name
        path.write_text(text, encoding="utf-8")
        return path

    def xlsx(self, name: str, table: list[list[str]]) -> pathlib.Path:
        """Ghi một .xlsx thật bằng chính bộ ghi của node "Điền thêm vào cuối"."""
        path = self.tmp / name
        info = _appender.inspect(path)
        _appender.create(info, table[0], table[1:])
        return path

    # -- cột ---------------------------------------------------------------
    def test_a_named_column_is_read_from_xlsx(self):
        path = self.xlsx("viec.xlsx", [
            ["STT", "Tiêu đề", "Ghi chú"],
            ["1", "Cá voi xanh", "xong"],
            ["2", "Rùa biển", ""],
        ])

        values = read_list.read_values({"path": str(path), "column": "Tiêu đề"})

        self.assertEqual(values, ["Cá voi xanh", "Rùa biển"])

    def test_a_column_letter_and_a_column_number_mean_the_same_column(self):
        path = self.xlsx("viec.xlsx", [
            ["STT", "Tiêu đề"],
            ["1", "Cá voi xanh"],
        ])

        self.assertEqual(read_list.read_values({"path": str(path), "column": "B"}),
                         ["Cá voi xanh"])
        self.assertEqual(read_list.read_values({"path": str(path), "column": "2"}),
                         ["Cá voi xanh"])

    def test_the_index_column_is_dropped_when_the_whole_row_is_taken(self):
        """Lấy cả dòng là muốn nội dung, không muốn cột STT đi kèm."""
        path = self.xlsx("viec.xlsx", [
            ["STT", "Tiêu đề", "Ghi chú"],
            ["1", "Cá voi xanh", "xong"],
        ])

        values = read_list.read_values({"path": str(path), "separator": " | "})

        self.assertEqual(values, ["Cá voi xanh | xong"])

    def test_a_missing_column_says_what_the_columns_are(self):
        path = self.xlsx("viec.xlsx", [["STT", "Tiêu đề"], ["1", "Cá voi"]])

        with self.assertRaises(RuntimeError) as caught:
            read_list.read_values({"path": str(path), "column": "Mô tả"})

        self.assertIn("Tiêu đề", str(caught.exception))

    # -- csv / txt ---------------------------------------------------------
    def test_csv_reads_by_header_name(self):
        path = self.write("viec.csv", "Tiêu đề,Ghi chú\nCá voi,xong\nRùa,\n")

        values = read_list.read_values({"path": str(path), "column": "Ghi chú"})

        self.assertEqual(values, ["xong"])       # ô trống bị bỏ, không thành ""

    def test_txt_without_a_header_keeps_every_line(self):
        path = self.write("prompt.txt", "dòng một\ndòng hai\n\ndòng ba\n")

        values = read_list.read_values({"path": str(path)})

        self.assertEqual(values, ["dòng một", "dòng hai", "dòng ba"])

    def test_a_txt_never_loses_its_first_line_to_header_guessing(self):
        """.txt là danh sách prompt thuần: đoán tiêu đề ở đó là nuốt mất việc."""
        path = self.write("prompt.txt", "Cá voi xanh\nRùa biển\n")

        auto = read_list.read_values({"path": str(path)})
        forced = read_list.read_values({"path": str(path), "has_header": "Có"})

        self.assertEqual(auto, ["Cá voi xanh", "Rùa biển"])
        self.assertEqual(forced, ["Rùa biển"])   # ép thì mới bỏ dòng đầu

    def test_a_header_in_a_csv_can_be_forced_off(self):
        path = self.write("viec.csv", "Tiêu đề,Ghi chú\nCá voi,xong\n")

        auto = read_list.read_values({"path": str(path), "column": "1"})
        forced = read_list.read_values({
            "path": str(path), "column": "1", "has_header": "Không"})

        self.assertEqual(auto, ["Cá voi"])       # tự nhận: dòng đầu là tiêu đề
        self.assertEqual(forced, ["Tiêu đề", "Cá voi"])

    # -- lọc ---------------------------------------------------------------
    def test_skip_and_limit_cut_the_list(self):
        path = self.write("prompt.txt", "\n".join(f"dòng {i}" for i in range(1, 7)))

        values = read_list.read_values({
            "path": str(path), "has_header": "Không", "skip": 2, "limit": 2})

        self.assertEqual(values, ["dòng 3", "dòng 4"])

    # -- lỗi cấu hình ------------------------------------------------------
    def test_a_missing_file_is_reported_before_anything_runs(self):
        with self.assertRaises(RuntimeError) as caught:
            read_list.read_values({"path": str(self.tmp / "khong-co.xlsx")})

        self.assertIn("không tồn tại", str(caught.exception))

    def test_a_header_only_sheet_says_so(self):
        path = self.xlsx("trong.xlsx", [["STT", "Tiêu đề"]])

        with self.assertRaises(RuntimeError) as caught:
            read_list.read_values({"path": str(path)})

        self.assertIn("tiêu đề", str(caught.exception))

    # -- nối vào sơ đồ -----------------------------------------------------
    def test_run_emits_one_packet_per_row(self):
        path = self.write("prompt.txt", "một\nhai\n")

        ports = _run({"path": str(path), "has_header": "Không"})

        self.assertEqual([packet.value for packet in ports[0]], ["một", "hai"])

    def test_the_node_is_a_registered_source_that_produces_a_list(self):
        spec = nodes.spec_for(BlockType("read_list"))

        self.assertIsNotNone(spec)
        self.assertEqual(spec.inputs, ())                  # node nguồn
        self.assertEqual(spec.produces.value, "text_list")
        self.assertIn(BlockType("read_list"), nodes.types())

    def test_the_detail_table_shows_the_rows_before_the_node_runs(self):
        path = self.write("prompt.txt", "một\nhai\n")
        block = SimpleNamespace(params={"path": str(path), "has_header": "Không"})

        rows = read_list.configured_rows(block)

        self.assertEqual([row["prompt"] for row in rows], ["một", "hai"])

    def test_the_detail_table_shows_the_error_instead_of_crashing(self):
        block = SimpleNamespace(params={"path": ""})

        rows = read_list.configured_rows(block)

        self.assertEqual(rows[0]["status"], "error")
        self.assertIn("chưa chọn tệp", rows[0]["error"])


if __name__ == "__main__":
    unittest.main()
