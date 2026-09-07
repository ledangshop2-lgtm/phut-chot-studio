# workflow sản xuất video

Chạy workflow YouTube trên nhiều profile GPM cùng lúc: viết kịch bản (GPT /
Gemini / Claude) → dựng video (Google Flow) → đọc giọng (OmniVoice) → dựng
video hoàn chỉnh (EDIT) → đăng lên kênh. Mỗi mục là một **sơ đồ node** người
dùng tự nối.

Vào app: nhấp đúp **`run.bat`**.

## Đổi tên mục — lẻ và hàng loạt

Tên mục cũng là **tên thư mục lưu kết quả**, nên sau vài chục mục thì cái tên
gõ vội lúc tạo trở thành thứ khó tra nhất. Có hai đường sửa:

* **Một mục**: sửa trực tiếp ô tên trên thẻ mục.
* **Hàng loạt**: nút **✎ Đổi tên hàng loạt** nằm cạnh "Xóa đã chọn".

Tên mới dựng theo **profile mà node Đăng YouTube của mục đang trỏ tới**, cộng
ngày: `YT 001_31-08`. Mục không có node đăng (hoặc chưa chọn kênh) dùng **tên
mặc định** bạn điền, thành `nháp_31-08`. Dạng ngày chọn được (`31`, `31-08`,
`31-08-2026`, `2026-08-31`, kèm giờ), ngày cũng chọn được — đặt tên lô hôm qua
theo đúng hôm qua.

Hai chỗ dễ hỏng, cả hai đều đã xử lý sẵn:

* **Trùng tên** = trùng thư mục lưu, hai mục chạy song song ghi đè nhau. Mục
  thứ hai cùng kênh cùng ngày tự thành `YT 001_31-08_2`.
* **Thư mục kết quả đi theo tên mới** (bật sẵn). Không dời thì mục đã xong bỗng
  bị coi là chưa chạy và "Chạy tất cả" làm lại từ đầu — vì bằng chứng "đã xong"
  được dò lại theo tên hiện tại của mục.

Bảng xem trước hiện đủ *tên cũ → tên mới → theo kênh nào* trước khi bấm, và mục
**đang chạy** thì bị bỏ qua kèm lý do (executor đang ghi file vào thư mục mang
tên cũ).

## Tạo hàng loạt bằng Excel — bảng chỉ hỏi thứ đổi theo từng mục

Lưu một sơ đồ thành **mẫu**, rồi bấm **Tải Excel mẫu**: app sinh một file .xlsx
riêng cho mẫu đó, mỗi dòng bạn điền là một mục mới.

Bảng cố ý **không** liệt kê hết tham số. Một mẫu Prompt → GPT → Flow → Voice →
Edit → Đăng YouTube có hơn tám mươi tham số, mà chín phần mười là cài đặt tái
dùng của mẫu — model Flow, số bước Voice, encoder Edit — nhập lại từng dòng thì
vừa thừa vừa dễ gõ nhầm. Cột chỉ sinh ra cho thứ **đổi theo từng mục**:

| Node | Cột trong bảng nhập |
|---|---|
| Prompt | nội dung prompt (bắt buộc) |
| Truyền tệp / Đọc danh sách / Điền thêm vào cuối | đường dẫn tệp |
| GPT / Gemini | đầu ra là ảnh hay .txt |
| Claude | *không có cột nào* |
| **Đăng YouTube** | **kênh đăng (profile GPM)** · giờ đăng · khai báo AI use |
| Flow (công cụ / Fast) | tên và ảnh từng nhân vật |
| Voice · Ghép video (Edit) · Đổi tên · Tách · Chờ | *không có cột nào* — chạy đúng thông số đã cài trong mẫu |
| Kho nhạc nền / SFX | *không có cột nào* — lấy thư mục ở Cài đặt → Edit |

Quy tắc này không viết tay ở một danh sách nào cả: mặc định bảng lấy đúng
`required_content_keys` của mỗi file node trong `app/nodes/`. Node nào cần thêm
một hai ô thì tự khai `excel_keys` trong chính file của nó (`()` = không cột
nào) — không sửa `core/template_excel.py`. Thêm một khoá vào đó là bảng rộng
thêm một cột cho **mọi** node loại đó, nên cân nhắc trước khi thêm.

**Kênh đăng** là ô quan trọng nhất của một lô: cùng một mẫu nhưng mỗi lô video
đi một kênh khác. Gõ **tên profile** đúng như trong Quản lý Profile (dán id
cũng được). Gõ sai tên thì app chặn ngay lúc nhập và nói rõ dòng nào — không để
tới lượt đăng mới lộ ra khi cả lô đã nằm trong hàng đợi.

**Số nhánh ra** là cấu trúc của mẫu (sửa trên sơ đồ rồi lưu lại), nên mặc định
không chiếm cột. Node nào thật sự cần đổi số nhánh theo từng mục thì khai
`"outputs"` trong `excel_keys`; khi đó ô nhận một **con số** (`3` → ba nhánh)
hoặc tên từng nhánh ngăn bằng dấu `;`. Rút số nhánh xuống dưới cổng đang có dây
nối thì app từ chối nhập và nói rõ lý do.

Hai sheet trong file tải về:

* **NHAP_DU_LIEU** — **dòng 1** tên cột, **dòng 2** in sẵn thông số mẫu đang
  cài (nền xám, chỉ để xem — gõ đè lên cũng không sinh mục), **dữ liệu từ dòng
  3**, mỗi dòng một mục. Ô trống = giữ nguyên thông số mẫu. Ô "kênh đăng" hiện
  tên kênh chứ không phải dãy id.
* **HUONG_DAN** — kiểu dữ liệu, giá trị hợp lệ, ghi chú của từng cột; bên dưới
  là bảng **đầy đủ** thông số đang cài của **mọi** node (kể cả node không có
  cột), kèm cột nói rõ cái nào nhập riêng từng mục được.

Nhập vào bằng **Tạo hàng loạt từ Excel**. Cả file được kiểm tra xong mới ghi:
một dòng sai là không mục nào được tạo, nên không bao giờ có nửa lô hàng.

## "Chạy tất cả" bỏ qua mục nào — và vì sao mục của bạn bị chạy lại

Nhãn trên thẻ (*Hoàn thành*, *Đã hủy*) **không** phải căn cứ: nó vẫn ghi
"Hoàn thành" sau khi bạn sửa prompt hay đổi tên mục. Căn cứ là **file thật**:
app dò lại thư mục theo **tên mục hiện tại**, tìm dấu hoàn tất
`.local_completion/<node>.json` của những **node đích** trong sơ đồ, và mọi file
ghi trong dấu đó phải còn và không rỗng.

**Node đích** = nơi kết thúc một nhánh vật liệu:

| Sơ đồ | Đích |
|---|---|
| có **Ghép video** / **Đổi tên** | node đó (Đăng YouTube không tính — nó đẩy ra ngoài) |
| không có hai node trên | node **bền** cuối mỗi nhánh: Flow, Flow Fast, Voice, GPT/Gemini/Claude |

Dòng thứ hai là phần **mới sửa**. Trước đây chỉ Ghép video và Đổi tên mới được
tính là đích, nên một mục chỉ chạy **Flow rồi ghi .txt** không có đích nào cả →
"đã xong" luôn là *false* → **"Chạy tất cả" chạy lại nó mãi mãi** dù 150 video
đã nằm đủ trong thư mục. Giờ node bền cuối nhánh được ghi dấu ngay khi chạy
xong, nên lần chạy tới là bỏ qua đúng.

**Thư mục có từ trước** thì chưa có dấu (dấu chỉ được ghi lúc node chạy xong).
Hai đường xử lý:

* Chạy mục đó thêm một lượt — phần đã có được **dùng lại** chứ không làm lại,
  và cuối lượt dấu được ghi.
* Hoặc nói thẳng với app là nó xong rồi: **chuột phải vào thẻ → ✓ Đánh dấu đã
  xong**. App đọc lại file thật trong thư mục của từng node đích rồi ghi dấu
  theo đúng những file đang
  có; thiếu file thì nó báo chứ không đánh dấu bừa. App **không bao giờ** tự
  suy ra "xong" từ nhãn thẻ hay từ checkpoint dở dang.

---

## Toàn bộ dự án nằm trong đúng thư mục này

Trước đây ba nửa của cùng một luồng chạy nằm ở ba ổ khác nhau — sửa một chỗ là
quên hai chỗ, và copy sang máy khác thì thiếu. Giờ tất cả ở đây:

| Thư mục | Nội dung | Có lên Git? |
|---|---|---|
| `app/` | Toàn bộ ứng dụng: UI, engine, node, tự động hoá trình duyệt | ✅ |
| `external/voice/` | **OmniVoice Studio** — node Voice gọi `voice_cli.py` ở đây | ✅ (trừ `.venv`) |
| `external/edit/` | **EDIT.py + edit_cli.py** — node Edit gọi `edit_cli.py` ở đây | ✅ |
| `vendor/gwr/` | Bộ xoá watermark Gemini, chép nguyên bản vào kho | ✅ |
| `assets/audio/` | Kho nhạc nền + SFX (~1.1 GB) | ❌ quá nặng |
| `data/phutchot.db` | Mục, mẫu workflow, profile, hàng đợi đăng | ✅ |
| `config/settings.json` | Cấu hình máy này + khoá Groq nhập tay | ❌ (xem dưới) |
| `output/` | Kết quả chạy | ❌ |
| `tests/` | 70+ bài kiểm thử | ✅ |

Hai dự án trong `external/` **chạy độc lập được như trước**: `external/voice`
vẫn có `run.bat` mở giao diện OmniVoice, `external/edit/EDIT.py` vẫn mở được
cửa sổ dựng video bằng `python external/edit/EDIT.py`.

### Đường dẫn giờ tính từ gốc kho

`app/core/config.py` lấy `PROJECT_ROOT` từ chính vị trí file, nên mặc định của
`voice.project_dir` và `edit.project_dir` **đi theo thư mục dự án**. Đổi tên
thư mục hay clone sang ổ khác vẫn chạy, không phải vào Cài đặt sửa tay.

---

## Cài đặt trên một máy mới

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
```

Cần thêm, không cài bằng pip được:

* **FFmpeg** trên `PATH` — node Edit gọi `ffmpeg`/`ffprobe`.
* **GPM Login** đang chạy, REST mở ở `127.0.0.1:9495`.
* **Node.js** nếu muốn dùng đường xoá watermark dự phòng
  (`npm install --prefix "vendor/gwr/backend"`).

### Dựng lại sau khi clone

Hai thứ nặng cố ý không lên Git:

**1. Môi trường GPU của VOICE** (`external/voice/.venv`, ~8.8 GB — torch + CUDA):

```bash
python -m venv "external/voice/.venv"
"external/voice/.venv/Scripts/python.exe" -m pip install -r external/voice/requirements.txt
```

Lần chạy đầu, OmniVoice tải trọng số model từ HuggingFace (vài GB, cache lại).

**2. Kho nhạc nền / SFX** (`assets/audio/`, ~1.1 GB). Chép lại từ bản sao lưu
rồi trỏ đúng đường dẫn ở **Cài đặt → Kho nhạc nền / Kho SFX**. Thiếu nó thì mọi
thứ khác vẫn chạy, chỉ là video ra không có nhạc.

**3. Cấu hình**: chép `config/settings.example.json` thành
`config/settings.json`, thay `<PROJECT_ROOT>` bằng đường dẫn thật, rồi nhập lại
khoá trong **Cài đặt → 🔑 Khoá API** (khoá cố ý không có trong bản mẫu).

---

## Cài đặt → 🔑 Khoá API — mọi thứ phải nhập tay, một chỗ

GPT / Gemini / Claude / Flow chạy bằng trình duyệt trong profile GPM nên **không
cần khoá nào**: profile đó đăng nhập sẵn là đủ. Chỉ hai nhóm dưới đây phải nhập:

| Khoá | Ai dùng | Cất ở đâu |
|---|---|---|
| **Groq API key** | phụ đề SRT của node Voice + phần Nuôi kênh | cùng chỗ trên (Nuôi kênh dùng lại, hoặc nhập khoá riêng) |
| **Git token** | nút Đẩy lên Git | `config/settings.json` §`git`, mã hoá DPAPI |

Khoá Groq ghi thẳng vào `settings.ini` của VOICE — đúng file
`voice_cli.py` đọc lúc chạy — nên **không có bản sao thứ hai để lệch nhau**. Đổi
khoá ở đây là app VOICE thấy ngay, và ngược lại. Đang mở app VOICE thì đóng nó
trước khi lưu, không thì bên nào lưu sau đè bên kia.

## Cài đặt → Voice — thư viện giọng, ⭐ yêu thích, clone

Ba tab con:

* **Kết nối VOICE** — thư mục dự án, Python của `.venv`, model/thiết bị/kiểu số,
  mặc định phụ đề SRT. Nút **⟳ Kiểm tra dự án VOICE** soi đủ năm file cần có và
  đếm số giọng, thay vì để node Voice báo lỗi lúc đang chạy giữa chừng.

Node Voice ở chế độ `auto` dùng trực tiếp node GPT qua profile GPM đã đăng nhập
để nhận diện ngôn ngữ; không gọi Gemini API và không cần API key.

* **Thư viện giọng ⭐** — 158 giọng, gõ để lọc theo tên/nước/locale, tích ô là
  đánh dấu yêu thích. Node Voice để **Chế độ giọng = auto** thì chọn theo đúng
  thứ tự: ⭐ yêu thích đúng locale → ⭐ yêu thích cùng ngôn ngữ → giọng bất kỳ
  trong thư viện. Ghi thẳng vào `external/voice/favorites.json` ngay khi bấm,
  không đợi nút Lưu. **Thứ tự trong danh sách là thứ tự ưu tiên**, nên giọng đã
  yêu thích từ trước giữ nguyên chỗ, giọng mới nối vào sau.
* **Giọng clone 🎙️** — nút **➕ Clone giọng mới** cắt 3–15 giây từ một file âm
  thanh, chuẩn hoá âm lượng rồi tạo hồ sơ `.pt` bằng GPU của VOICE, và ghi vào
  cả `voices.json` lẫn `user_cloned_voices.json`. Cần **ffmpeg** trên `PATH`.
  Văn bản mẫu phải khớp **từng chữ** với đoạn vừa cắt — sai lời là giọng ra méo.
  Nút xoá gỡ giọng khỏi cả hai danh mục, khỏi `favorites.json`, và xoá `.wav`
  + `.pt`.

Việc clone chạy đúng `external/voice/import_user_voice_clone.py` chứ không chép
lại thuật toán sang đây: giọng clone từ PHÚT CHÓT phải giống hệt giọng clone từ
app VOICE, không thì cùng một người đọc ra hai chất khác nhau.

---

## Đẩy lên Git ngay trên thanh công cụ

Góc phải thanh công cụ là **chip Git**, tự làm mới sau mỗi 20 giây (chỉnh
được):

```
● main · 12 thay đổi · 3 chưa đẩy      [⬆ Đẩy]
```

Chấm vàng = có thứ chưa sao lưu, xanh = xong hết, xám = chưa tạo kho. Bấm **⬆
Đẩy** là đẩy luôn, không mở cửa sổ nào; bấm vào phần chữ để mở bảng đầy đủ.

### Nhập một lần, lần sau tự nhớ

Bảng Git có sẵn mọi ô cần thiết; bấm **💾 Lưu thông tin** là ghi xuống
`config/settings.json` (mục `git`) và áp luôn vào kho:

| Ô | Dùng để làm gì |
|---|---|
| **Địa chỉ kho** | `https://github.com/<tài-khoản>/<tên-kho>.git` — kho phải tạo sẵn, app không tự tạo |
| **Nhánh** | mặc định `main` |
| **Tên / Email** | git từ chối commit nếu chưa biết tác giả; điền đây là khỏi mở terminal |
| **Token** | Personal Access Token (GitHub → Settings → Developer settings, quyền `repo`) |
| **Tự đẩy** | bật + đặt nhịp phút → cứ tới giờ là tự `add`/`commit`/`push` |
| **Chỉ đẩy khi rảnh** | không đẩy trong lúc có mục đang chạy |
| **Mẫu lời commit** | dùng được `{ngay}`, `{gio}`, `{so_file}` |
| **Làm mới trạng thái** | nhịp chip đọc lại kho |

**Token được mã hoá bằng Windows DPAPI** trước khi ghi (`app/core/dpapi.py`,
cùng cách dự án VOICE cất khoá Groq): file cấu hình không chứa token đọc được,
và chép sang máy khác cũng vô dụng. Lúc đẩy, token đi qua **biến môi trường**
chứ không nằm trên dòng lệnh, không ghi vào `.git/config`, không nhét vào URL
remote. Để trống ô token thì dùng Git Credential Manager của Windows như
thường.

### Ba thứ nút này cố ý làm khác lệnh gõ tay

* Ghi lại `config/settings.example.json` — bản `settings.json` **đã lọc khoá**
  (kể cả token và phần `user:pass@` trong URL), đường dẫn trong kho rút thành
  `<PROJECT_ROOT>`. Nhờ vậy `tool_ids` của Flow, vai từng profile và mọi ngưỡng
  đã dò ra vẫn được sao lưu mà không đẩy khoá.
* Dò chuỗi hình dạng khoá API (`sk-…`, `gsk_…`, `ghp_…`, `AIza…`) trong phần
  vừa `add`. Thấy là **huỷ cả lượt** và báo file nào — đẩy nhầm khoá lên kho
  công khai thì phải thu hồi khoá, không sửa được bằng commit sau.
* **Không bao giờ `push --force`.** Máy chủ từ chối vì có commit mới hơn thì
  báo lỗi và bảo bạn `git pull --rebase` trước.

Vòng tự đẩy còn hai luật nữa: kho không có gì thay đổi thì **bỏ qua lượt đó**
(kho đầy commit rỗng thì lịch sử vô dụng), và ba lượt thất bại liên tiếp thì
**tự tắt** rồi báo đúng một lần — hộp thoại lỗi nửa tiếng một lần là lý do
người ta tắt hẳn tính năng.

> Kho này chứa `data/phutchot.db` (tên mục, tiêu đề video, hàng đợi đăng) và
> `config/settings.example.json`. Không có khoá API nào, nhưng vẫn nên để kho ở
> chế độ **private**.

---

## Kiểm thử

```bash
python -m pytest tests -q
```

Vài bài cần dự án thật (`external/edit/EDIT.py`, GPU của VOICE) và tự `skip`
khi máy không có.

`tests/conftest.py` đặt biến môi trường **`PHUTCHOT_CONFIG`** trỏ vào thư mục
tạm của từng bài, nên không bài nào ghi đè `config/settings.json` thật được nữa
— một bài quên monkeypatch `save_config` từng đủ để xoá sạch `tool_ids` của
Flow và đường kho nhạc. Biến đó cũng dùng được lúc chạy tay khi muốn thử một
cấu hình khác:

```powershell
$env:PHUTCHOT_CONFIG = "D:	hu\settings-thu.json"; python -m pytest tests -q
```
