# OmniVoice Studio

Giao diện desktop (PySide6) cho **[k2-fsa/OmniVoice](https://github.com/k2-fsa/OmniVoice)** —
TTS zero-shot đa ngôn ngữ (600+), nhân bản giọng & thiết kế giọng, chạy trên **GPU**.

## Chạy app

Nhấp đúp **`run.bat`** (hoặc `run_debug.bat` nếu muốn xem log trong console).

Lần đầu bấm **"Tải model"** trên thanh công cụ — app sẽ tải trọng số từ HuggingFace
(vài GB, chỉ tải một lần, sau đó cache lại). Model tải xong sẽ hiện "Sẵn sàng".

## Ba chế độ

| Chế độ | Cần gì | Dùng khi |
|--------|--------|----------|
| **Nhân bản giọng** | Chọn giọng trong thư viện, hoặc cung cấp file âm thanh + lời thoại | Dùng giọng có sẵn / tạo clone local |
| **Thiết kế giọng** | Các từ khoá tiếng Anh cố định (xem dưới) | Tạo giọng mới từ chữ |
| **Tự động** | Không cần gì | Đọc nhanh, giọng mặc định |

## Thư viện giọng mẫu

Chế độ **Nhân bản giọng** có thư viện **150 giọng người lớn/trung tuổi**, gồm nam và
nữ của **71 quốc gia/vùng**. Nhịp đọc được hạ nhẹ, cao độ bớt cao và delivery
được giữ điềm, ấm. Riêng Việt Nam dùng rõ ràng hai mẫu **giọng miền Bắc** (Ngọc
và Tuyên). Các locale khác dùng giọng neural chuẩn bản địa rồi chuyển thành hồ
sơ OmniVoice để dùng cục bộ. Bấm **▶** nghe thử, bấm **Sử dụng** để chọn.

Bộ bổ sung gồm 11 giọng uy tín, nhẹ nhàng: 3 tiếng Anh, 3 tiếng Hàn, 2 tiếng
Nhật và 3 tiếng Việt. Tất cả đều là người lớn/trung tuổi; không đưa giọng trẻ
em, thiếu niên, hoạt hình hoặc cao chói vào manifest. Ba giọng Anh mới dùng
Kokoro-82M local (Apache-2.0); các WAV và `.pt` đã được tạo sẵn nên lúc sử dụng
không cần Kokoro, Internet hay API.

Toàn bộ file nghe thử đã được cân về khoảng `-22 dBFS` để không bật âm lượng
đột ngột. Âm thanh tổng hợp mới mặc định xuất ở **50%**, được cân tự động về
khoảng `-22 dBFS`; có thể chỉnh thanh **Âm lượng đầu ra** trong tab Tham số.

Tạo lại / thêm quốc gia: sửa `standard_voice_catalog.py` rồi chạy:

```bash
.venv\Scripts\python.exe make_voices.py
```

Khôi phục/cập nhật riêng nhóm giọng người lớn bổ sung:

```bash
.venv\Scripts\python.exe add_adult_trusted_voices.py --build-prompts
```

Các giọng người dùng tự cung cấp được lưu riêng trong
`voices/user_cloned_voices.json` để không bị mất khi dựng lại bộ chuẩn. Có thể
nhập thêm bằng `import_user_voice_clone.py`; nên chọn một đoạn nói sạch 3–15
giây và cung cấp lời tham chiếu khớp chính xác với đoạn đó.

### Đọc văn bản dài và xuất MP3

Có thể dán văn bản trực tiếp hoặc bấm **Nạp file văn bản…**. App hỗ trợ `TXT`,
`MD`, `SRT`, `VTT` và `DOCX`; khi nạp phụ đề, số thứ tự/timestamp được bỏ đi để
model chỉ đọc phần lời.

Văn bản dài được tự đóng gói thành các lượt tối đa **3.000 ký tự**. Đây là giới
hạn trên, không phải độ dài cố định: app gom các câu liên tiếp và dừng sau câu
hoàn chỉnh gần nhất trước khi câu tiếp theo làm vượt giới hạn. Giao diện hiện
trước số ký tự, số câu, số lượt sinh
và tooltip chi tiết phạm vi câu của từng lượt. Nếu riêng một câu đã dài hơn
3.000 ký tự, app mới phải cắt tại dấu phân cách hoặc khoảng trắng gần giới hạn.

Các lượt được sinh tuần tự bằng cùng một giọng và cùng bộ tham số. Sau đó app
chèn ngẫu nhiên **0,70–1,15 giây** im lặng giữa hai lượt, ghép tất cả và tự lưu
thành **một file MP3 mono 192 kbps** trong `outputs/`. Tùy chọn cố định thời
lượng được tự bỏ qua khi có nhiều lượt để tránh ép 3.000 ký tự vào một thời
lượng quá ngắn.

### Sinh nhiều voice + SRT theo từng mục

Trên thanh công cụ chính, bấm **Nhân bản giọng hàng loạt + SRT**:

1. Bấm **Thêm văn bản nhập tay** để tạo từng hàng rồi nhập/dán trực tiếp, hoặc
   chọn một/nhiều file `TXT`; mỗi hàng cũng có nút **Chọn TXT…** riêng. Nội dung
   nạp vào vẫn có thể sửa trong bảng. App cũng đọc được `MD`, `SRT`, `VTT`,
   `DOCX` trong bộ lọc mở rộng.
2. App nhận diện ngôn ngữ cục bộ và tự chọn giọng yêu thích đầu tiên có cùng mã
   ngôn ngữ; nếu chưa có giọng yêu thích phù hợp thì dùng giọng thư viện cùng
   ngôn ngữ. Có thể gõ tên/nước/locale rồi chọn giọng khác bằng tay; lựa chọn tay
   sẽ được giữ nguyên. Popup tìm giọng dùng nền tối/chữ trắng tương phản cao.
3. Chọn thư mục lưu. Các tham số TTS (bước, CFG, tốc độ, âm lượng, chuẩn hóa)
   dùng chung từ tab **Tham số**. Tab này có thanh cuộn dọc để không bị che khi
   cửa sổ thấp.
4. Nhập một hoặc nhiều Groq API key, chọn số từ/cue (mặc định **1**) và số luồng
   SRT, rồi bắt đầu.

TTS luôn chạy lần lượt để không tranh GPU. App tạo các thư mục số `001`, `002`,
…; nếu đã có thư mục số cũ thì tự bắt đầu từ số kế tiếp, không ghi đè. Mỗi mục
cũng hiển thị số ký tự và số lượt sinh. **3.000 chỉ là giới hạn trên**: mỗi lượt
dừng ở cuối câu hoàn chỉnh trước giới hạn, nên có thể là 2.992, 2.998 ký tự hoặc
ngắn hơn. Chỉ khi một câu riêng lẻ đã dài quá 3.000 ký tự thì mới phải cắt trong
câu. Mỗi mục
có cấu trúc:

```text
001/
  text.txt
  voice.mp3
  voice.srt
  metadata.json
```

Sau khi tất cả MP3 đã sinh xong, app dùng thuật toán từ
`D:\WORK\YOUTUBE\TOOL\CODE\code\phude.py`: nén xuống OGG mono 16 kHz dưới giới
hạn upload, gọi Groq Whisper lấy timestamp từng từ, nhóm N từ thành một cue và
ghi SRT UTF-8. Giai đoạn này chạy đa luồng cho nhiều MP3; một mục lỗi không làm
dừng các mục còn lại. API key Groq được lưu bằng Windows DPAPI, không ghi dạng
văn bản thuần vào `settings.ini`.

### Clone hàng loạt trong app

Trong tab **Giọng nói**, bấm **Clone hàng loạt — mỗi giọng một hàng…**:

1. Bấm **Thêm nhiều MP3/WAV…** để tạo một hàng cho mỗi file.
2. Nhập đúng văn bản được nói trong từng file; ngôn ngữ có thể để **Tự nhận diện**.
3. Bấm **Clone lần lượt**. App xử lý tuần tự từng hàng để giới hạn tải GPU.
4. Hàng lỗi không làm dừng các hàng sau. Khi hoàn tất, giọng mới xuất hiện trong
   thư viện với nút **Sử dụng**.

Tên và ID được tạo tự động từ tên file, không cần nhập giới tính. Audio sạch
3–15 giây cho kết quả tốt nhất; app chấp nhận tối đa 60 giây.

Có thể dán Gemini API key rồi bấm **Gemini nhận diện tất cả văn bản**. App gửi
toàn bộ lời thoại của các hàng trong đúng một request text-only và ánh xạ kết
quả bằng mã hàng; không tải MP3 lên Gemini và không lưu API key dưới dạng văn
bản thuần. Hàng có độ tin cậy dưới 95% hoặc chứa nhiều ngôn ngữ phải chọn locale
thủ công.

App tự lưu trạng thái mỗi 5 giây và khi đóng: cửa sổ, chế độ, giọng đang chọn,
văn bản nháp, model/thiết bị, toàn bộ tham số tổng hợp và các hàng clone. Gemini
API key được mã hóa bằng Windows DPAPI theo tài khoản đăng nhập trước khi ghi
vào `settings.ini`; khóa không được lưu dưới dạng văn bản thuần.

Giọng được lưu ở `voices/` (mỗi giọng gồm `.wav` để nghe thử + `.pt` để clone
nhanh). Việc **tạo lại** mẫu cần Internet và gói `edge-tts`; việc **sử dụng** thư
viện sau đó vẫn chạy cục bộ bằng OmniVoice. Xem `voices/STANDARD_VOICES_NOTICE.md`
trước khi phân phối hoặc dùng thương mại.

## Ngôn ngữ nói (quan trọng)

**Ngôn ngữ do VĂN BẢN bạn nhập quyết định, không phải do giọng.** Model đọc đúng
ngôn ngữ của chữ:

- Gõ chữ Hàn → nói **tiếng Hàn**; gõ chữ Nhật → nói **tiếng Nhật**; v.v.
- OmniVoice có thể dùng một giọng để đọc chéo ngôn ngữ, nhưng để tự nhiên nhất
  nên chọn giọng có locale khớp với văn bản, ví dụ `vi-VN`, `ja-JP`, `ko-KR`.
- Câu **nghe thử (▶)** của từng giọng được đọc bằng ngôn ngữ bản địa tương ứng.

## Từ khoá cho "Thiết kế giọng"

Chỉ dùng các từ tiếng Anh sau, nối bằng dấu phẩy `, ` (vd `female, middle-aged, moderate pitch`):

- Giới tính: `female`, `male`
- Tuổi: `middle-aged`, `elderly` (giọng trẻ em/thiếu niên bị chặn)
- Cao độ: `very low pitch`, `low pitch`, `moderate pitch`, `high pitch`, `very high pitch`
- Chất giọng vùng: `british accent`, `american accent`, `indian accent`, `japanese accent`, `korean accent`, `chinese accent`, `australian accent`, `canadian accent`, `portuguese accent`, `russian accent`
- Đặc biệt: `whisper`

## Tính năng

- Nhập văn bản **bất kỳ ngôn ngữ nào** (Việt, Anh, Trung…).
- Sinh nhiều văn bản theo bảng, chọn giọng riêng từng hàng, xuất folder số và
  tạo SRT Groq đa luồng theo số từ.
- Chèn biểu cảm phi ngôn ngữ: `[laughter]`, `[sigh]`, `[breath]`…
- Tham số: số bước khuếch tán, tốc độ nói, âm lượng đầu ra, cố định thời lượng,
  chuẩn hoá văn bản.
- Lưu & tái sử dụng **hồ sơ giọng** (`.pt`) để clone lại nhanh.
- Nghe thử, xem waveform, tự động ghép/lưu MP3 vào `outputs/`, xuất "Lưu MP3".
- Chọn thiết bị (GPU/CPU) và độ chính xác (float16/float32).

## Môi trường

- Python 3.11 · PyTorch 2.8.0 + CUDA 12.8 · PySide6 · edge-tts 7.2.8
- Nhận diện ngôn ngữ để tự chọn giọng: **Gemini API** (key trong «Cài đặt»),
  không còn đoán cục bộ bằng langdetect.
- GPU: NVIDIA (RTX 3060 12GB đã kiểm thử)

## Tăng tốc (tuỳ chọn)

Cài FlashInfer để suy luận nhanh hơn:

```bash
.venv\Scripts\python.exe -m pip install flashinfer-python==0.6.15.post1 "flashinfer-jit-cache==0.6.15.post1+cu128" --extra-index-url https://flashinfer.ai/whl/cu128/
```
