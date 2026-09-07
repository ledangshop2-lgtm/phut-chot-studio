"""Giá của việc "dò xem đã có file chưa" phải là MỘT lượt quét, không phải N.

Ba chỗ trong app đều hỏi cùng một câu — số thứ tự nào đã có media trên đĩa? —
và cả ba trước đây trả lời bằng cách glob riêng cho từng số. Với 500 prompt
trong một thư mục 500 file, đó là 500 lượt quét toàn thư mục trước khi node kịp
chạy dòng đầu tiên; trên ổ mạng hoặc khi Defender đang soi thì nó thành hàng
chục giây đứng hình.

Sổ đổi tên còn tệ hơn: nó bị mở và parse lại cho từng số, rồi parse thêm một
lần nữa cho từng bí danh bên trong.

Các test dưới đây đếm đúng những thứ đó, nên một lần "tối ưu ngược" về sau sẽ
làm chúng đỏ ngay.
"""
from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

from app.core import media_guard
from app.engine import resume as resume_mod
from app.engine.executor import WorkflowExecutor

REAL = b"video" * 30_000          # trên ngưỡng 100 KB
TINY = b"x" * 500                 # dưới ngưỡng -> hàng lỗi


class NumberedMediaIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_groups_media_by_its_global_number(self):
        (self.dir / "1.mp4").write_bytes(REAL)
        (self.dir / "2.png").write_bytes(REAL)
        (self.dir / "10.mp4").write_bytes(REAL)

        index = media_guard.numbered_media_index(self.dir)

        self.assertEqual(sorted(index), [1, 2, 10])
        self.assertEqual(index[1][0].name, "1.mp4")

    def test_half_downloaded_and_foreign_names_are_left_out(self):
        """``7.mp4.crdownload`` khớp glob ``7.*`` nhưng KHÔNG phải video số 7.

        Tính nhầm nó là "số 7 đã xong" thì prompt đó không bao giờ chạy lại mà
        cũng chẳng có file nào.
        """
        (self.dir / "7.mp4.crdownload").write_bytes(REAL)
        (self.dir / "ghi_chu.txt").write_bytes(REAL)
        (self.dir / "8.mp4").write_bytes(REAL)

        self.assertEqual(sorted(media_guard.numbered_media_index(self.dir)), [8])

    def test_the_whole_folder_is_read_once_no_matter_how_many_numbers(self):
        for number in range(1, 51):
            (self.dir / f"{number}.mp4").write_bytes(REAL)

        with patch.object(pathlib.Path, "iterdir", autospec=True,
                          side_effect=pathlib.Path.iterdir) as spy:
            found = WorkflowExecutor._flow_saved_by_number(
                self.dir, list(range(1, 51)), min_bytes=media_guard.min_media_bytes())

        self.assertEqual(len(found), 50)
        self.assertEqual(spy.call_count, 1)          # 1 lượt quét, không phải 50

    def test_undersized_media_is_still_dropped_and_not_reclaimed(self):
        (self.dir / "1.mp4").write_bytes(TINY)
        (self.dir / "2.mp4").write_bytes(REAL)

        found = WorkflowExecutor._flow_saved_by_number(
            self.dir, [1, 2], min_bytes=media_guard.min_media_bytes())

        self.assertEqual(sorted(found), [2])
        self.assertFalse((self.dir / "1.mp4").exists())


class RenameSidecarReadTests(unittest.TestCase):
    """Sổ ``.rename_aliases.json`` phải được parse một lần, không phải N lần."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        resume_mod._ALIAS_CACHE.clear()
        self.addCleanup(resume_mod._ALIAS_CACHE.clear)
        aliases = {f"{n:06d}_file_01_anh.png": f"canh_{n}.png" for n in range(1, 21)}
        for target in aliases.values():
            (self.dir / target).write_bytes(REAL)
        (self.dir / resume_mod.RENAME_ALIASES_NAME).write_text(
            json.dumps({"version": 1, "aliases": aliases}), encoding="utf-8")

    def _count_parses(self, work):
        with patch.object(resume_mod.json, "loads", wraps=resume_mod.json.loads) as spy:
            work()
        return spy.call_count

    def test_one_lookup_parses_the_sidecar_once_not_once_per_alias(self):
        calls = self._count_parses(
            lambda: resume_mod.renamed_paths(self.dir, "000001_file_01_*"))
        self.assertEqual(calls, 1)

    def test_repeated_lookups_reuse_the_parsed_sidecar(self):
        resume_mod.renamed_paths(self.dir, "000001_file_01_*")
        calls = self._count_parses(lambda: [
            resume_mod.renamed_paths(self.dir, f"{n:06d}_file_01_*")
            for n in range(1, 21)])
        self.assertEqual(calls, 0)

    def test_a_rewritten_sidecar_is_read_again(self):
        """Nhớ theo dấu vết file, nên node Đổi tên ghi thêm là thấy ngay."""
        first = resume_mod.renamed_paths(self.dir, "000001_file_01_*")
        self.assertEqual([p.name for p in first], ["canh_1.png"])

        (self.dir / "moi.png").write_bytes(REAL)
        resume_mod.record_rename_alias(self.dir / "canh_1.png", self.dir / "moi.png")
        (self.dir / "canh_1.png").unlink()

        again = resume_mod.renamed_paths(self.dir, "000001_file_01_*")
        self.assertEqual([p.name for p in again], ["moi.png"])

    def test_the_original_name_still_wins_while_it_exists(self):
        """Luật cũ giữ nguyên: file gốc còn dùng được thì nó thắng bí danh."""
        (self.dir / "000001_file_01_anh.png").write_bytes(REAL)
        found = resume_mod.renamed_paths(self.dir, "000001_file_01_*")
        self.assertEqual([p.name for p in found], ["000001_file_01_anh.png"])


if __name__ == "__main__":
    unittest.main()
