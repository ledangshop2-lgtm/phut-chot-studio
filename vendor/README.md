# vendor/

Mã của người khác, chép nguyên vào đây để app tự chạy được mà không phụ thuộc
một thư mục nào bên ngoài.

## gwr/ — Gemini Watermark Remover

Bản đầy đủ của bộ công cụ trước đây nằm ở `D:\drop\gwr-gui`, gồm:

| Đường dẫn | Nội dung |
|---|---|
| `app.py`, `run.bat`, `app.ico` | Cửa sổ PyQt6 dùng tay — vẫn chạy độc lập được: `python vendor/gwr/app.py` |
| `locator.py` | Dò logo bằng đối sánh mẫu, và **nạp alpha template** |
| `forced.py` | Phép giải ngược trộn alpha (`_unblend`) và phần dò độ đậm |
| `fallback.py` | Quét sâu: dịch ảnh cho engine nhận ra, và `looks_like_real_removal` |
| `backend/alpha/*.f32` | Alpha template trích từ engine bằng `backend/dump_alpha.mjs` |
| `backend/node_modules/@pilio/gemini-watermark-remover` | Engine Node chính chủ |
| `backend/inspect.mjs` | Đọc vân tay file + danh mục ô mà engine có dò |
| `samples/` | Hai ảnh Gemini mẫu |

Nguồn gốc: <https://github.com/GargantuaX/gemini-watermark-remover>.

### App dùng phần nào

`app/media/watermark.py` là chỗ duy nhất chạm vào thư mục này. Nó nạp
`locator`/`forced`/`fallback` **theo đường dẫn file** (không thêm `vendor/gwr`
vào `sys.path`, vì ở đó có `app.py` sẽ che mất gói `app` của dự án), rồi:

* dùng alpha template và `forced._unblend` cho đường xoá chạy trong tiến trình;
* gọi engine Node + `fallback.try_shifted_removal` làm đường dự phòng cuối, khi
  cả lô ảnh không dạy ra được ô watermark nào.

Cài lại phần Node nếu `node_modules` hỏng:

```bash
npm install --prefix "vendor/gwr/backend"
```

Không sửa gì trong `gwr/`: mọi thay đổi thuộc về app phải nằm ở
`app/media/watermark.py`, để lần cập nhật bộ gốc sau chỉ là chép đè.
