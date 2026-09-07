# Gemini Watermark Remover — GUI PyQt6

Giao diện desktop (PyQt6) cho công cụ
[GargantuaX/gemini-watermark-remover](https://github.com/GargantuaX/gemini-watermark-remover).

Phần xử lý ảnh do gói Node chính thức `@pilio/gemini-watermark-remover` đảm nhiệm
(thuật toán reverse alpha blending), GUI chỉ lo chọn file, chạy CLI và xem trước.

## Chạy

Bấm shortcut **“Gemini Watermark Remover”** trên Desktop, hoặc:

```bash
python D:\drop\gwr-gui\app.py
```

`run.bat` chạy kèm cửa sổ console (dùng khi cần xem lỗi).

## Cấu trúc

| Đường dẫn | Nội dung |
|---|---|
| `app.py` | Toàn bộ GUI PyQt6 |
| `backend/` | `package.json` + `node_modules` chứa gói xử lý và `sharp` |
| `samples/` | 2 ảnh Gemini mẫu để thử |
| `app.ico`, `run.bat` | Icon và launcher |

## Cách dùng

1. Kéo–thả ảnh/video vào danh sách, hoặc bấm **Chọn ảnh…** / **Chọn thư mục…**
2. Chọn nơi lưu: cùng thư mục ảnh gốc (thêm hậu tố `_clean`) hoặc một thư mục riêng.
3. Bấm **Xóa watermark**. Kết quả hiện ở khung “SAU”; tick
   *Phóng to góc dưới–phải* để soi kỹ vùng watermark.

Định dạng hỗ trợ: `.png .jpg .jpeg .webp .avif .tif .tiff .bmp` và video
`.mp4 .webm .mov .m4v` (video không có xem trước).

Ảnh không phải của Gemini sẽ được báo **Bỏ qua — không tìm thấy watermark** và
giữ nguyên, không tạo file mới.

## XOÁ LUÔN tại lề — chế độ MẶC ĐỊNH

Bật sẵn khi mở app. Lề mặc định **73px**, logo **48px**. Không dò, không quét,
không kiểm định — cứ thế xoá tại đúng ô đó, ~0.1 giây một ảnh.

**Bấm thẳng lên ảnh xem trước để đặt ô xoá.** Khung đỏ hiện đúng vùng sẽ bị xử lý;
chỗ bấm thành tâm ô. Hai spinbox lề tự cập nhật theo. Khung xem trước mặc định đã
phóng to góc dưới–phải nên nhắm rất dễ. Không cần đoán số lề nữa.

Khung đỏ chỉ vẽ ở khung **TRƯỚC**. Khung **SAU** để trống marker và hiển thị
**kết quả trực tiếp**: kéo thanh α, dời ô, đổi cỡ logo — ảnh bên phải đổi theo ngay
(~17ms mỗi lần cập nhật). Chỉnh tới lúc vừa mắt rồi mới bấm xoá thật.

Nút **α tự chọn** tính giúp mức α làm mất dấu viền logo rõ nhất, lấy đó làm điểm
khởi đầu rồi tinh chỉnh bằng tay.

Muốn quay lại chế độ tự động dò (danh mục khổ chuẩn + quét sâu) thì **bỏ tick**.

App giải ngược thẳng phép trộn alpha tại ô đó:

```
gốc = (ảnh_có_watermark − 255·α) / (1 − α)      với α = template × độ_đậm
```

Độ đậm `α` để **tự chọn** thì app dò mức làm triệt tiêu cấu trúc viền hình logo
còn sót (đối sánh gradient) — đo trên ảnh có đáp án thì lệch không quá 0.02 so với
giá trị thật. Cũng có thể tự đặt nếu biết rõ.

Đối chiếu với engine gốc trên ảnh nó xử lý được: hai bên khớp nhau tới sai số
trung bình **0.36/255** — cùng một phép toán, chỉ bỏ câu hỏi “có nên làm không”.

| Ảnh thử (có đáp án chuẩn) | Sai số trước → sau | Hỏng ngoài ô |
|---|---|---|
| watermark rất mờ | 4.01 → **0.60** | 0 |
| watermark mờ | 6.64 → **0.85** | 0 |
| watermark bình thường | 10.05 → **0.95** | 0 |
| ảnh vốn sạch | gây sai số 1.63 | 0 |

Chế độ này **không tự bảo vệ** — đó là chủ đích. Ép xoá lên ảnh không có watermark
vẫn làm đổi pixel (ít thôi, vì α tự chọn sẽ tụt xuống mức thấp nhất), và ép sai lề
thì sẽ xoá nhầm chỗ. Nó làm đúng thứ được bảo, không hỏi lại.

## Quét sâu (bật sẵn)

Engine gốc chỉ dò một số ít vị trí `(cỡ logo, lề)` mà nó biết Gemini hay dùng.
Thực tế Gemini có những bản render đặt logo ở lề khác — ví dụ logo 48px ở lề
**73px** trên ảnh 1376×768 — và engine sẽ báo “không tìm thấy” dù logo nhìn rõ mồn một.

Khi engine gốc bó tay, app tự động:

1. Dò logo bằng **đối sánh mẫu** (`locator.py`) với chính bộ alpha template của
   engine, trên toàn góc dưới–phải.
2. **Dịch ảnh** sao cho logo rơi đúng vào một vị trí engine có dò
   (`np.roll`, đảo ngược được chính xác).
3. Cho **engine thật** xử lý — giữ nguyên toàn bộ thuật toán gốc, không tự chế lại.
4. Dịch ngược kết quả, rồi **chỉ chép lại đúng vùng logo** vào ảnh gốc.

Nếu đối sánh mẫu không đủ chắc — ảnh nền sáng, watermark rất mờ — app chuyển sang
**quét vét cạn**: thử lần lượt các mức lề 16–128px (tối đa 20 lượt, ~20s) và để
chính bộ kiểm định của engine phán. Engine từ chối đúng trên ảnh sạch, đó là thứ
làm cho việc quét vét cạn an toàn.

Nhờ vậy phần ảnh ngoài ô watermark giữ nguyên từng pixel. Kết quả quét sâu luôn
lưu dạng PNG để tránh nén lại. Bỏ tick *Quét sâu khi không tìm thấy* nếu muốn tắt.

`backend/alpha/*.f32` là alpha template trích từ engine bằng `backend/dump_alpha.mjs`.

## Chặn báo nhầm

Trên ảnh minh hoạ nền trắng phẳng, engine gốc đôi khi **báo có watermark ở nơi
không có** — với đúng cùng `applied`/`qualityStatus`/`confidence` như một lần xoá
thật, nên không thể dựa vào metadata của nó để phân biệt.

App kiểm chứng bằng thứ khác: **engine đã sửa những pixel nào**. Một lần xoá thật
sơn lại gần trọn hình logo (đo được ~44% diện tích mẫu); một lần báo nhầm chỉ sửa
một mẩu vụn (~5%). Dưới ngưỡng 18% thì kết quả bị loại, ảnh gốc giữ nguyên, và app
chuyển sang quét sâu.

## Giới hạn đã đo

Thử nghiệm trên ảnh minh hoạ phẳng nền trắng, ghép watermark thật với các độ đậm
khác nhau (có ảnh gốc để đối chiếu chính xác):

| Độ đậm watermark | Kết quả |
|---|---|
| Bình thường (gain 0.6) | Xoá sạch — sai số 10.05 → **0.28**, không hỏng pixel nào ngoài ô |
| Mờ (gain 0.4) | **Bỏ qua** — xoá được một phần nhưng để lại vết, thà giữ nguyên |
| Rất mờ (gain 0.25) | **Bỏ qua** — nếu cố xoá sẽ làm ảnh xấu đi |
| Không có | **Bỏ qua** đúng |

Chỗ logo đè lên vùng **trắng tinh** thì vốn không mất thông tin gì (trộn alpha với
nền trắng không đổi pixel), nên cũng không có gì để khôi phục.

## Khi bị báo “không tìm thấy watermark”

Chọn file đó trong danh sách, phần chú thích dưới khung xem trước sẽ giải thích lý
do cụ thể (`backend/inspect.mjs` đọc vân tay của file):

- **Khổ ảnh không nằm trong danh sách khổ chuẩn Gemini** → ảnh đã bị cắt / đổi cỡ,
  hoặc là ảnh chụp màn hình. Phải dùng file gốc bấm nút tải xuống từ Gemini.
- **Đúng khổ chuẩn nhưng vùng watermark sạch** → ảnh vốn không có watermark, hoặc
  đã được xoá từ trước. Nếu DPI ≠ 72 hoặc file là JPG thì gần như chắc chắn ảnh đã
  bị một phần mềm khác lưu lại.

Thuật toán giải ngược đúng phép trộn alpha của Gemini nên phải khớp từng pixel với
logo gốc — mọi thao tác cắt, resize, nén lại hay chụp màn hình đều làm hỏng phép
tính này.

## Yêu cầu

- Node.js (đã có: `C:\Program Files\nodejs\node.exe`)
- Python 3.11 + PyQt6

Cài lại backend nếu cần:

```bash
npm install --prefix D:\drop\gwr-gui\backend
```
