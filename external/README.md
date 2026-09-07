# external/

Hai dự án **do chính chúng ta viết** nhưng có vòng đời riêng: chúng chạy bằng
Python khác, có phụ thuộc nặng, và mở được như ứng dụng độc lập. Chúng nằm ở
đây thay vì trong `app/` để `app/` không phải gánh torch/CUDA hay PyQt6.

Trước ngày 30/08/2026 hai thư mục này nằm rải rác ngoài kho
(`D:\WORK\VOICE` và `D:\WORK\YOUTUBE\TOOL\CODE\code`). Hậu quả: copy dự án sang
máy khác là thiếu nửa luồng chạy, và không có cách nào sao lưu cả hệ thống bằng
một lần.

| Thư mục | Ai gọi | Gọi thế nào |
|---|---|---|
| `voice/` | `app/nodes/voice.py` | `voice/.venv/Scripts/python.exe voice_cli.py <spec.json>` |
| `edit/` | `app/nodes/edit.py` | `python edit_cli.py <spec.json>` |

Cả hai đều nói chuyện với app qua **stdout theo dòng**: `@@PROGRESS {...}` cho
tiến độ, `@@RESULT {...}` cho kết quả cuối. Không import chéo, không chia sẻ
tiến trình — nên một lượt TTS chết vì hết VRAM không kéo theo cửa sổ chính.

Đường dẫn tới hai thư mục này là **mặc định tính từ gốc kho**
(`app/core/config.py` → `VoiceConfig.project_dir` / `EditConfig.project_dir`),
vẫn đổi được ở **Cài đặt** nếu muốn trỏ ra nơi khác.

---

## voice/ — OmniVoice Studio

TTS zero-shot đa ngôn ngữ chạy trên GPU, kèm giao diện PySide6 riêng
(`run.bat`). Đọc `voice/README.md` để biết ba chế độ và thư viện giọng.

* `voice_cli.py` — cầu nối headless cho node Voice (TTS + phụ đề SRT qua Groq).
* `voices/` — 150+ giọng mẫu (`.wav` nghe thử + `.pt` prompt). **Có lên Git.**
* `.venv/` — torch 2.8 + CUDA 12.8, ~8.8 GB. **Không lên Git**, dựng lại bằng
  `requirements.txt` (xem README gốc, mục "Dựng lại sau khi clone").
* `settings.ini` — **không lên Git**: mục `[batch_tts]` giữ khoá Groq/Gemini mã
  hoá bằng Windows DPAPI. `app/nurture/voice_keys.py` đọc lại chính khoá đó nên
  không phải nhập hai lần.
* `backups/`, `outputs/` — bản cũ và kết quả chạy, không lên Git.

## edit/ — dựng video bằng ffmpeg

* `EDIT.py` — toàn bộ thuật toán: đọc timeline, ffprobe, dựng filter graph,
  Ken Burns cho ảnh tĩnh, gọi ffmpeg. Chạy `python external/edit/EDIT.py` vẫn
  mở cửa sổ PyQt6 như trước.
* `edit_cli.py` — bản headless cho node Edit: import `EDIT` nguyên vẹn, chỉ
  thay tín hiệu Qt bằng dòng `@@PROGRESS` / `@@RESULT`.

Cần **PyQt6** (`EDIT.py` import ở đầu file) và **ffmpeg + ffprobe trên PATH**.
Không tìm thấy ffmpeg trên PATH thì `EDIT._find_binary` còn dò tiếp
`external/edit/ffmpeg/bin/` và `external/ffmpeg/bin/`.
