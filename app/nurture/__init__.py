"""Nuôi kênh YouTube — chạy song song và TÁCH HẲN khỏi sơ đồ node.

Không có node nào ở đây, không đi qua WorkflowExecutor, không tranh hàng đợi
"Chạy tất cả". Đây là một vòng nền riêng: tới lượt kênh nào thì mở profile của
kênh đó, tìm kiếm bằng đúng tiếng của nước được gán, vuốt chọn đại một video để
xem, âm thầm lấy phụ đề, và 15% số lượt thì để lại một comment do Groq viết.
"""
from .runner import NurtureRunner

__all__ = ["NurtureRunner"]
