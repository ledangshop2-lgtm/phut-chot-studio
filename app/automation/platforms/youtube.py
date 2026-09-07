"""YouTube Studio uploader.

Mọi selector dưới đây đã được kiểm chứng TRỰC TIẾP trên studio.youtube.com
(giao diện tiếng Anh) bằng profile GPM "Flow 002" ngày 2026-08-14, bằng cách
chạy trọn một lượt đăng thật: chọn file -> Details -> Video elements ->
Initial check -> Visibility -> Publish. Những gì quan sát được và ảnh hưởng tới
code:

* Tiêu đề TỰ ĐỘNG lấy theo tên file (`1.mp4` -> tiêu đề "1"), nên node không
  đụng vào ô Title.
* Thumbnail dùng ``ytcp-thumbnail-uploader input#file-loader``
  (accept image/jpeg,image/png).
* Playlist mở ra ``ytcp-playlist-dialog``: ô lọc ``#search-input``, mỗi playlist
  là ``ytcp-checkbox-lit#checkbox-N`` (tên nằm ở phần tử CHA), đóng bằng "Done".
* Tags nằm trong ``#tags-container input#text-input`` (placeholder "Add tag"),
  mỗi tag kết thúc bằng dấu phẩy.
* "Show more" (``#toggle-button``) phải bấm mới hiện phần khai báo AI:
  ``tp-yt-paper-radio-button[name=VIDEO_HAS_ALTERED_CONTENT_YES|NO]`` — MẶC ĐỊNH
  KHÔNG CÓ Ô NÀO ĐƯỢC CHỌN.
* End screen có hai nút: ``#import-from-video-button`` ("Import from video")
  và ``#endscreens-button`` ("Add"); cả hai chỉ MỞ EDITOR End Screens, bảng chọn
  video nằm sau ``#import-endscreen-from-video-button`` ở trong editor đó (xem
  ghi chú dài ở ``YoutubeDriver``). Cả hai bị VÔ HIỆU khi video ngắn hơn 25 giây
  ("Your video must be 25 seconds or longer").
* Bước kiểm tra kết thúc khi footer hiện "Checks complete. No issues found.".
* Chọn ``tp-yt-paper-radio-button[name=PUBLIC]`` làm nút ``#done-button`` đổi chữ
  từ "Save" thành "Publish"; đăng xong hiện hộp thoại "Video published" kèm link.

Bổ sung 2026-08-28, cũng bằng một lượt đăng THẬT trên Flow 002 (đã publish
công khai). Ba thứ dưới đây từng làm hỏng lượt đăng mà KHÔNG ném ra lỗi nào:

* KHUNG NHÌN. Cửa sổ profile do GPM/window-grid xếp có lúc chỉ còn 848x315 (đo
  được; lần chạy sau là 1219x315). Hộp End screens đặt Save ở x=874 và timeline
  ở y=464..541 — nằm ngoài vùng nhìn, ``document.elementFromPoint`` trả về null,
  Playwright bấm trượt và im lặng. Cửa sổ rộng hẹp tuỳ lúc nên hỏng chập chờn.
  Xem ``ensure_viewport``.
* NẠP FILE. ``set_input_files`` từ chối thẳng file > 50 MB, nhưng với file vài
  chục MB thì KHÔNG từ chối — nó bơm cho tới lúc hết 30 giây rồi ném
  ``TimeoutError`` (đo được với video 31 MB). Xem ``attach_file``.
* BẢNG CHỌN VIDEO. Bản nháp vừa gửi lên đã kịp chiếm Ô ĐẦU TIÊN của lưới, nên
  lấy ô đầu một cách máy móc là nhập end screen từ chính nó. Xem
  ``set_end_screen``.

END SCREEN GỌN LẠI CÒN MỘT VIỆC (2026-09-01). Trước đây bước này còn hai thứ
nữa: đường lui "Add" -> lấy MẪU đầu tiên khi bảng chọn rỗng, và một đoạn kéo
mép phải của cảnh cuối trên timeline (ba tay nắm ``ytve-endscreen-marker`` nằm
ở LỚP KHÁC với ``ytve-endscreen-row``, phải ghép bằng toạ độ Y) cho phần tử
thôi tì vào mép cuối video. Bỏ cả hai. Giờ ``set_end_screen`` chỉ làm: mở bảng
chọn -> BẤM Ô VIDEO ĐĂNG GẦN NHẤT (bỏ qua ô nào là chính bản nháp đang đăng)
-> Save. Kênh chưa có video nào khác thì bỏ qua End screen, không gắn mẫu trống.

ĐĂNG SHORT (bổ sung 2026-08-31, cũng đo trên Flow 002 bằng một bản nháp thật
1080x1920 dài 40 giây). YouTube không có luồng riêng cho Short: vẫn hộp thoại
này, vẫn bốn bước đó, chính Studio tự xếp video DỌC dài không quá 3 phút vào
Shorts. Bốn khác biệt đã kiểm chứng:

* LINK KHÔNG DÙNG ĐỂ CHỐT SỚM ĐƯỢC. ``ytcp-uploads-dialog a#video-link`` cuối
  cùng sẽ thành ``https://youtube.com/shorts/<id>``, nhưng nó đi qua HAI đời
  giá trị: rỗng lúc trang Details vừa hiện, rồi ``https://youtu.be/<id>``, và
  chỉ sau khi YouTube soi xong file mới đổi sang ``/shorts/``. Kiểm chứng bằng
  một lượt đăng thật: hỏi ở giây thứ 8 ra "video thường", hỏi lại sau đó ra
  Short — cùng một file. "Chờ tới khi có giá trị" KHÔNG cứu được, vì giá trị
  đầu tiên đã sai sẵn. Đừng bao giờ quyết định gì ở bước Details dựa vào nó.
  Chỉ ``publish`` mới đọc link, và lúc đó nó đã đứng yên từ lâu.
* LINK BỊ HỤT. Vì thế hai selector cũ (``a[href*="youtu.be"]`` và
  ``a[href*="youtube.com/watch"]``) KHÔNG khớp gì trên một Short — mọi Short
  đăng xong đều trả về link rỗng. Giờ bám ``a#video-link`` trước.
* KHÔNG CÓ END SCREEN. Ở bước "Video elements" của một Short, ba nút
  ``#endscreens-button`` / ``#import-from-video-button`` / ``#cards-button``
  KHÔNG TỒN TẠI trong DOM (không phải bị disabled).
  Đây mới là chỗ duy nhất trong hộp thoại nói thật về loại video: hai nút loại
  trừ nhau tuyệt đối. Cả việc rẽ nhánh lẫn việc đối chiếu với tham số của node
  đều làm ở đây (``video_elements_kind``), không làm ở Details.
* THAY BẰNG "Related video". Dòng duy nhất ở đó là ``#upload-container`` với
  nút ``ytcp-button#shorts-content-links-add-button`` ("Add"). Bấm một cái là
  MỞ THẲNG ``ytcp-video-pick-dialog`` "Choose specific video" — cùng lưới
  ``ytcp-entity-card.card`` của End screen, không qua editor trung gian nào.
  Bấm một ô là nhập luôn: dòng hiện tên video, nút đổi thành "Edit", hộp thoại
  hiện "Saving…" — KHÔNG có nút Save nào để bấm. Xem ``set_related_video``.
* BẢNG CHỌN KHÔNG BAO GIỜ "ĐÓNG" THEO DOM. Bấm một ô xong, đo liên tục 12 giây:
  hộp thoại upload còn nguyên, dòng đã mang tên video, nút đã thành "Edit" —
  nhưng ``ytcp-video-pick-dialog`` vẫn còn đó và VẪN ĐỦ 8 ô. Nghĩa là KHÔNG có
  phép đo nào phân biệt được "đã đóng" với "còn mở", và mọi thao tác dọn dẹp
  "cho chắc" sau cú bấm đều là gõ Escape vào HỘP THOẠI UPLOAD — cả lượt đăng
  đóng lại, bản nháp nằm im ở Content. Mất hai bản nháp mới tìm ra chỗ này.
  Cách đúng: sau khi bấm ô thì KHÔNG dọn gì cả; chỉ ở hai đường thoát (bảng
  rỗng / bảng chỉ có chính mình) mới đóng, và đóng bằng nút X của bảng.
* ``#upload-container`` CÓ HAI CÁI. Trang Content phía sau cũng có một cái, và
  nó đứng trước trong DOM — mọi selector chạm tới dòng này phải bó trong
  ``ytcp-uploads-dialog``.
"""
from __future__ import annotations

import asyncio
import pathlib
import random
import re

from app.core.logging_setup import get_logger

UPLOAD_URL = "https://studio.youtube.com/channel/{channel}/videos/upload?d=ud"
STUDIO_URL = "https://studio.youtube.com/"

# Bước kiểm tra coi như xong khi thấy một trong các câu này ở footer.
CHECKS_DONE_RE = re.compile(
    r"checks complete|kiểm tra xong|no issues found|không phát hiện vấn đề", re.I)
VISIBILITY_RADIOS = {"public": "PUBLIC", "unlisted": "UNLISTED", "private": "PRIVATE"}

# Link video trong hộp thoại upload. ``a#video-link`` là thứ có mặt ở CẢ HAI
# dạng (``youtu.be/<id>`` cho video thường, ``youtube.com/shorts/<id>`` cho
# Short); hai selector theo href chỉ còn để đỡ cho giao diện cũ.
VIDEO_LINK_SELECTOR = (
    'ytcp-uploads-dialog a#video-link,'
    ' ytcp-uploads-dialog a[href*="youtu.be"],'
    ' ytcp-uploads-dialog a[href*="youtube.com/watch"],'
    ' ytcp-uploads-dialog a[href*="/shorts/"]')

# Hashtag người ta quen gắn cho Short. Chỉ thêm khi CHÍNH YOUTUBE đã xếp bản
# nháp vào Shorts, và chỉ khi mô tả chưa có sẵn.
SHORT_HASHTAG = "#Shorts"

# YouTube đã nâng trần thumbnail từ 2 MB lên 6 MB, cứ 2 MB là hủy oan cả lượt đăng.
THUMBNAIL_MAX_BYTES = 6 * 1024 * 1024


class YoutubeUploadError(RuntimeError):
    """Lượt đăng thất bại ở một bước cụ thể."""


class YoutubeDriver:
    """Điều khiển hộp thoại upload của YouTube Studio trên một tab có sẵn."""

    platform = "youtube"

    def __init__(self, page, *, step_delay: tuple[float, float] = (0.8, 2.5),
                 human: bool = True) -> None:
        self.page = page
        self.log = get_logger("youtube")
        low, high = (float(step_delay[0]), float(step_delay[1]))
        self._delay_min, self._delay_max = min(low, high), max(low, high)
        self.human = bool(human)
        # ĐIỂM KHÔNG QUAY LẠI: bật lên ngay khi file video được giao cho YouTube.
        # Từ giây đó Studio đã có một bản nháp, dù các bước sau có hỏng thế nào.
        # Đăng lại từ đầu = video thứ hai y hệt trên kênh, nên bên gọi phải xem
        # cờ này trước khi quyết định thử lại.
        self.video_sent = False

    # -- nhịp người dùng ---------------------------------------------------
    async def pause(self, what: str = "", *, scale: float = 1.0) -> float:
        """Nghỉ một khoảng NGẪU NHIÊN trước mỗi thao tác thật.

        Cùng lối với Flow: random tới mili-giây, gọi ngay trước hành động, và
        chỉ áp cho thao tác người dùng thật — vòng đọc trạng thái/chờ kiểm tra
        không tính, vì người thật cũng chỉ ngồi nhìn ở đó.
        """
        if not self.human:
            return 0.0
        low_ms = max(0, int(self._delay_min * 1000 * scale))
        high_ms = max(low_ms, int(self._delay_max * 1000 * scale))
        delay = random.randint(low_ms, high_ms) / 1000.0
        if delay <= 0:
            return 0.0
        if what:
            self.log.debug("nghỉ %.3fs -> %s", delay, what)
        await self.page.wait_for_timeout(int(delay * 1000))
        return delay

    async def wander(self) -> None:
        """Thỉnh thoảng cuộn lên/xuống vu vơ rồi mới làm việc chính.

        Người thật đọc lại form, lỡ tay cuộn quá rồi kéo ngược lại. Chuỗi thao
        tác chính xác tuyệt đối, không một cú cuộn thừa, mới là thứ trông giống
        máy.
        """
        if not self.human or random.random() > 0.45:
            return
        try:
            for _ in range(random.randint(1, 2)):
                amount = random.randint(120, 520) * random.choice((1, -1))
                await self.page.mouse.wheel(0, amount)
                await self.pause(scale=0.4)
            if random.random() < 0.5:            # kéo hụt rồi kéo ngược lại
                await self.page.mouse.wheel(0, random.randint(-260, -80))
                await self.pause(scale=0.4)
        except Exception as exc:  # noqa: BLE001
            self.log.debug("cuộn vu vơ bỏ qua: %s", exc)

    async def paste(self, locator, text: str) -> None:
        """Dán văn bản thay vì gõ từng ký tự.

        Gõ ``type()`` phát ra đúng một sự kiện phím mỗi ký tự với nhịp đều tăm
        tắp — dấu hiệu máy rõ nhất trên một form. Ở đây ghi vào clipboard rồi
        Ctrl+V như người thật; không dùng được clipboard thì rơi về
        ``insert_text`` (chèn cả cụm trong một lần, vẫn không gõ từng phím).
        """
        await locator.click()
        await self.pause("đặt con trỏ", scale=0.5)
        try:
            await self.page.evaluate("t => navigator.clipboard.writeText(t)", text)
            await self.page.keyboard.press("Control+V")
            await self.page.wait_for_timeout(250)
            return
        except Exception as exc:  # noqa: BLE001
            self.log.debug("clipboard không dùng được (%s) -> chèn thẳng", exc)
        await self.page.keyboard.insert_text(text)

    # -- helpers -----------------------------------------------------------
    async def _text(self, selector: str) -> str:
        try:
            return await self.page.evaluate(
                "sel => { const e = document.querySelector(sel);"
                " return e ? (e.innerText || '') : ''; }", selector)
        except Exception:  # noqa: BLE001
            return ""

    async def _click(self, selector: str, *, timeout: float = 15000,
                     human: bool = True) -> bool:
        loc = self.page.locator(selector).first
        try:
            await loc.wait_for(state="visible", timeout=timeout)
            await loc.scroll_into_view_if_needed(timeout=4000)
            if human and self.human:
                # Rê chuột tới rồi khựng một nhịp trước khi bấm.
                try:
                    await loc.hover(timeout=3000)
                except Exception:  # noqa: BLE001
                    pass
                await self.pause(f"bấm {selector}", scale=0.5)
            await loc.click(timeout=timeout)
            return True
        except Exception as exc:  # noqa: BLE001
            self.log.debug("click %s lỗi: %s", selector, exc)
            return False

    async def _disabled(self, selector: str) -> bool:
        return bool(await self.page.evaluate(
            "sel => { const e = document.querySelector(sel); if (!e) return true;"
            " return e.hasAttribute('disabled')"
            " || e.getAttribute('aria-disabled') === 'true'; }", selector))

    async def _exists(self, selector: str) -> bool:
        """Có trong DOM hay không, kể cả khi đang bị vô hiệu.

        Khác hẳn ``_disabled``: một nút KHÔNG TỒN TẠI và một nút có mặt nhưng
        bị khoá là hai tình huống khác nhau — cái đầu nghĩa là trang này thuộc
        loại khác, cái sau nghĩa là video này chưa đủ điều kiện.
        """
        return bool(await self.page.evaluate(
            "sel => !!document.querySelector(sel)", selector))

    async def _usable(self, selector: str) -> bool:
        """Có thật, ĐANG HIỆN, và không bị vô hiệu.

        Chỉ hỏi ``disabled`` là hụt: khi video đã có sẵn end screen, Studio giữ
        ``#import-from-video-button`` trong DOM nhưng ẩn nó đi (nút trên dòng
        đổi từ "Add" thành "Edit"). Lúc đó "không disabled" nhưng bấm vẫn trượt,
        và mỗi cú trượt là 15 giây chờ vô ích trước khi rơi về bảng mẫu.
        """
        return bool(await self.page.evaluate(
            "sel => { const e = document.querySelector(sel); if (!e) return false;"
            " if (e.hasAttribute('disabled')"
            " || e.getAttribute('aria-disabled') === 'true') return false;"
            " const r = e.getBoundingClientRect();"
            " return r.width > 1 && r.height > 1; }", selector))

    # Cửa sổ profile do GPM/window-grid xếp có thể rất hẹp. Kiểm chứng
    # 2026-08-28 trên Flow 002: viewport chỉ 848x315, trong khi hộp End screens
    # đặt nút Save ở x=874 và timeline ở y=464..541 — CẢ HAI nằm ngoài vùng nhìn,
    # ``document.elementFromPoint`` trả về null nên mọi cú bấm đều trượt mà
    # không báo lỗi. Đó chính là kiểu hỏng "lâu lâu mới bị": cửa sổ rộng hẹp tuỳ
    # lúc. Không đụng vào cửa sổ thật (đụng là phá lưới xếp ô của Flow), chỉ ép
    # KHUNG NHÌN của trang bằng CDP.
    MIN_VIEWPORT = (1280, 900)

    async def ensure_viewport(self) -> tuple[int, int]:
        """Bảo đảm trang có khung nhìn đủ rộng để với tới mọi nút của Studio.

        Override sống theo tab (còn nguyên cả khi phiên CDP đã ngắt), nên gọi
        nhiều lần không tốn gì. Cố tình KHÔNG gỡ lại: mỗi lượt đăng dùng một tab
        riêng và tab hỏng thì được giữ nguyên cho người dùng xem — trả về khung
        nhìn tí hon lúc đó chỉ làm khó thêm.
        """
        try:
            width, height = await self.page.evaluate(
                "() => [window.innerWidth, window.innerHeight]")
        except Exception as exc:  # noqa: BLE001
            self.log.debug("không đọc được khung nhìn: %s", exc)
            return (0, 0)
        want = (max(int(width), self.MIN_VIEWPORT[0]),
                max(int(height), self.MIN_VIEWPORT[1]))
        if want == (int(width), int(height)):
            return want
        session = None
        try:
            session = await self.page.context.new_cdp_session(self.page)
            await session.send("Emulation.setDeviceMetricsOverride", {
                "width": want[0], "height": want[1],
                "deviceScaleFactor": 1, "mobile": False})
        except Exception as exc:  # noqa: BLE001
            # Không ép được thì đăng tiếp bằng khung nhìn đang có: chật thì hỏng
            # ở bước End screen, còn ném lỗi ở đây là hỏng chắc chắn cả lượt.
            self.log.warning("không ép được khung nhìn %sx%s: %s", *want, exc)
            return (int(width), int(height))
        finally:
            if session is not None:
                try:
                    await session.detach()
                except Exception:  # noqa: BLE001
                    pass
        await self.page.wait_for_timeout(1200)
        self.log.info("khung nhìn %dx%d quá hẹp -> ép lên %dx%d",
                      int(width), int(height), *want)
        return want

    async def attach_file(self, selector: str, path: str) -> None:
        """Nạp file vào một <input type=file> bằng ĐƯỜNG DẪN, không đẩy nội dung.

        ``set_input_files`` của Playwright bơm NGUYÊN NỘI DUNG file qua kênh
        điều khiển. Đường đó hỏng theo hai kiểu khác nhau, và kiểu thứ hai từng
        làm chết cả lượt đăng:

        * > 50 MB: từ chối thẳng ("Cannot transfer files larger than 50Mb to a
          browser not co-located with the server").
        * <= 50 MB nhưng vẫn nặng (vài chục MB): KHÔNG từ chối, mà ngồi bơm cho
          tới khi hết 30 giây rồi ném ``TimeoutError`` — kiểm chứng 2026-08-28
          trên Flow 002 với một video 31 MB.

        Trình duyệt (GPM lẫn Chrome máy) luôn chạy ngay trên máy này, nên cách
        đúng là bảo nó TỰ MỞ đường dẫn bằng CDP ``DOM.setFileInputFiles``:
        không byte nào đi qua kênh điều khiển, nhanh và không phụ thuộc cỡ file.
        Chỉ khi CDP hỏng mới rơi về ``set_input_files``.
        """
        target = str(pathlib.Path(path))
        try:
            await self._attach_file_by_path(selector, target)
            return
        except Exception as exc:  # noqa: BLE001
            self.log.warning("nạp file qua CDP hỏng (%s) -> thử set_input_files", exc)
        await self.page.locator(selector).first.set_input_files(target)

    async def _attach_file_by_path(self, selector: str, target: str) -> None:
        session = await self.page.context.new_cdp_session(self.page)
        try:
            document = await session.send("DOM.getDocument")
            node = await session.send("DOM.querySelector", {
                "nodeId": document["root"]["nodeId"], "selector": selector})
            if not node.get("nodeId"):
                raise YoutubeUploadError(f"Không thấy ô chọn file: {selector}")
            await session.send("DOM.setFileInputFiles",
                               {"files": [target], "nodeId": node["nodeId"]})
        finally:
            try:
                await session.detach()
            except Exception:  # noqa: BLE001
                pass

    async def channel_url(self) -> str:
        await self.page.goto(STUDIO_URL, wait_until="domcontentloaded", timeout=90000)
        await self.page.wait_for_timeout(6000)
        match = re.search(r"/channel/([A-Za-z0-9_\-]+)", self.page.url or "")
        if not match:
            raise YoutubeUploadError(
                "Không xác định được kênh — profile này chưa đăng nhập YouTube Studio.")
        return match.group(1)

    # -- các bước ----------------------------------------------------------
    async def open_upload_dialog(self, channel: str = "") -> None:
        channel = channel or await self.channel_url()
        await self.page.goto(UPLOAD_URL.format(channel=channel),
                             wait_until="domcontentloaded", timeout=90000)
        await self.page.wait_for_selector("ytcp-uploads-file-picker input[type=file]",
                                          timeout=60000, state="attached")
        await self.page.wait_for_timeout(1500)

    async def select_video(self, video: str, *, timeout: float = 1800.0) -> None:
        path = pathlib.Path(video)
        if not path.is_file():
            raise YoutubeUploadError(f"Không thấy file video: {path}")
        self.log.info("đang tải lên %s (%.1f MB)", path.name,
                      path.stat().st_size / 1024 / 1024)
        await self.attach_file("ytcp-uploads-file-picker input[type=file]", str(path))
        self.video_sent = True          # từ đây Studio đã giữ một bản nháp
        # Trang Details hiện ngay khi upload bắt đầu; tiêu đề = tên file.
        await self.page.wait_for_selector("#title-textarea #textbox",
                                          timeout=int(timeout * 1000))
        await self.page.wait_for_timeout(4000)

    # -- link của bản nháp -------------------------------------------------
    async def video_link(self) -> str:
        """Link YouTube của bản nháp đang mở ("" nếu Studio chưa gắn).

        CHỈ gọi ở cuối lượt đăng. Ở bước Details ô này còn đang đổi giá trị
        (rỗng -> ``youtu.be/<id>`` -> ``youtube.com/shorts/<id>``), nên đọc sớm
        là đọc phải một câu trả lời sai — xem ghi chú đầu file.
        """
        return str(await self.page.evaluate(
            "sel => { const a = document.querySelector(sel);"
            " return a ? (a.href || '') : ''; }", VIDEO_LINK_SELECTOR) or "")

    @staticmethod
    def with_short_hashtag(description: str) -> str:
        """Gắn ``#Shorts`` vào cuối mô tả, trừ khi mô tả đã có sẵn."""
        text = str(description or "")
        if re.search(r"#shorts\b", text, re.I):
            return text
        return f"{text.rstrip()}\n\n{SHORT_HASHTAG}".lstrip()

    async def set_description(self, text: str) -> None:
        if not str(text or "").strip():
            return
        await self.wander()
        await self.pause("điền mô tả")
        await self.paste(self.page.locator("#description-textarea #textbox"), str(text))
        await self.page.wait_for_timeout(600)
        self.log.info("đã dán mô tả (%d ký tự)", len(str(text)))

    async def set_thumbnail(self, image: str) -> None:
        if not image:
            return
        path = pathlib.Path(image)
        if not path.is_file():
            raise YoutubeUploadError(f"Không thấy file thumbnail: {path}")
        if path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
            raise YoutubeUploadError(
                f"Thumbnail phải là JPG/PNG, đang là {path.suffix or '?'}: {path.name}")
        # Không chặn lượt đăng vì ảnh quá nặng: người dùng tự hủy được bằng cách
        # xóa mục trong hàng đợi. Chỉ ghi log để còn lần ra khi Studio nuốt ảnh.
        size = path.stat().st_size
        if size > THUMBNAIL_MAX_BYTES:
            self.log.warning(
                "thumbnail %s nặng %.1f MB, quá trần %.0f MB của YouTube — "
                "Studio có thể bỏ qua ảnh này",
                path.name, size / 1024 / 1024,
                THUMBNAIL_MAX_BYTES / 1024 / 1024)
        await self.attach_file("ytcp-thumbnail-uploader input#file-loader", str(path))
        await self.page.wait_for_timeout(5000)
        self.log.info("đã đặt thumbnail %s", path.name)

    # Kiểm chứng 2026-08-14: các hộp thoại của Studio (<ytcp-playlist-dialog>,
    # <ytve-endscreen-modal>) đều là VỎ CAO 0px — nội dung nằm trong lớp con định
    # vị tuyệt đối — và lớp phủ không hề mang class "opened". Hỏi "vỏ có visible
    # không" luôn cho ra "đã đóng" kể cả khi hộp thoại đang che kín màn hình.
    # Phép đo đúng duy nhất: có đứa con nào có kích thước thật hay không.
    _HAS_VISIBLE_CHILD_JS = """(selector) => {
      const host = document.querySelector(selector);
      if (!host) return false;
      return Array.from(host.querySelectorAll('*')).some(e => {
        const r = e.getBoundingClientRect();
        return r.width > 40 && r.height > 20;
      });
    }"""

    async def _has_visible_child(self, selector: str) -> bool:
        return bool(await self.page.evaluate(self._HAS_VISIBLE_CHILD_JS, selector))

    async def _playlist_dialog_open(self) -> bool:
        return await self._has_visible_child("ytcp-playlist-dialog")

    async def _close_playlist_dialog(self) -> None:
        """Đóng hộp thoại playlist BẰNG MỌI GIÁ.

        Bỏ nó mở là hỏng cả lượt đăng: lớp phủ của nó nuốt mọi cú click sau đó,
        nút Next bấm không ăn mà cũng không báo lỗi, và mãi tới bước Visibility
        mới lộ ra dưới dạng "không bấm được PUBLIC".
        """
        for attempt in range(3):
            if not await self._playlist_dialog_open():
                return
            try:
                done = self.page.locator("ytcp-playlist-dialog").get_by_text(
                    "Done", exact=True)
                if await done.count():
                    await done.last.click(timeout=5000)
            except Exception:  # noqa: BLE001
                pass
            await self.page.wait_for_timeout(1500)
            if not await self._playlist_dialog_open():
                return
            await self.page.keyboard.press("Escape")
            await self.page.wait_for_timeout(1500)
            self.log.debug("playlist dialog vẫn mở sau lần %d", attempt + 1)
        if await self._playlist_dialog_open():
            raise YoutubeUploadError(
                "Không đóng được hộp thoại playlist — lớp phủ sẽ chặn các bước sau.")

    async def select_first_playlist(self) -> str:
        """Chọn playlist ĐẦU TIÊN nếu kênh có playlist; không có thì bỏ qua.

        Mọi đường thoát đều đi qua ``finally`` để hộp thoại không bao giờ bị bỏ
        lại ở trạng thái mở — kể cả khi kênh chưa có playlist nào.
        """
        trigger = self.page.locator(
            "ytcp-video-metadata-playlists ytcp-dropdown-trigger").first
        if not await trigger.count():
            return ""
        await trigger.click()
        name = ""
        try:
            first = self.page.locator(
                "ytcp-playlist-dialog ytcp-checkbox-lit#checkbox-0").first
            try:
                await first.wait_for(state="visible", timeout=15000)
            except Exception:  # noqa: BLE001
                self.log.info("kênh chưa có playlist nào -> bỏ qua")
                return ""
            name = await self.page.evaluate(
                "() => { const c = document.querySelector("
                "'ytcp-playlist-dialog ytcp-checkbox-lit#checkbox-0');"
                " const p = c && c.parentElement;"
                " return p ? (p.innerText || '').trim() : ''; }")
            await first.click()
            await self.page.wait_for_timeout(1000)
        finally:
            await self._close_playlist_dialog()
        if name:
            self.log.info("đã thêm vào playlist đầu tiên: %s", name[:40])
        return name

    async def _expand_more(self) -> None:
        """Mở phần "Show more" MỘT LẦN.

        Tags và khai báo AI đều nằm dưới đó. Bấm lần nữa khi đã mở sẽ THU LẠI
        ("Show less") và làm hỏng bước sau, nên phải kiểm tra trước khi bấm.
        """
        expanded = await self.page.evaluate(
            "() => { const e = document.querySelector('#tags-container');"
            " if (!e) return false; const r = e.getBoundingClientRect();"
            " return r.width > 1 && r.height > 1; }")
        if expanded:
            return
        await self._click("#toggle-button")
        await self.page.wait_for_timeout(2000)

    async def add_tags(self, tags: list[str]) -> int:
        values = [str(t).strip() for t in (tags or []) if str(t).strip()]
        if not values:
            return 0
        await self._expand_more()
        box = self.page.locator("#tags-container input#text-input").first
        if not await box.count():
            self.log.warning("không thấy ô tags -> bỏ qua")
            return 0
        for index, value in enumerate(values):
            if index:
                await self.pause("từ khoá tiếp theo", scale=0.5)
            # Dán từng từ khoá rồi mới gõ dấu phẩy chốt — không gõ từng ký tự.
            await self.paste(box, value)
            await self.page.keyboard.press("Comma")
            await self.page.wait_for_timeout(250)
        self.log.info("đã dán %d từ khoá", len(values))
        return len(values)

    async def set_ai_disclosure(self, altered: bool | None) -> None:
        """Khai báo 'AI use'. None = để nguyên (YouTube không bắt buộc chọn)."""
        if altered is None:
            return
        await self._expand_more()
        name = ("VIDEO_HAS_ALTERED_CONTENT_YES" if altered
                else "VIDEO_HAS_ALTERED_CONTENT_NO")
        if await self._click(f"tp-yt-paper-radio-button[name={name}]"):
            await self.page.wait_for_timeout(1500)
            self.log.info("AI use = %s", "Yes" if altered else "No")
        else:
            self.log.warning("không bấm được ô khai báo AI use (%s)", name)

    STEPS = ("Details", "Video elements", "Initial check", "Visibility")

    async def current_step(self) -> int:
        """Chỉ số bước đang mở theo aria-selected của step badge (-1 nếu không rõ)."""
        return int(await self.page.evaluate(
            "() => { const b = document.querySelectorAll('[id^=step-badge-]');"
            " for (let i = 0; i < b.length; i++) {"
            "   if (b[i].getAttribute('aria-selected') === 'true') return i; }"
            " return -1; }"))

    async def next_step(self, expect: int | None = None) -> int:
        """Bấm Next và XÁC NHẬN đã sang bước mới.

        Nút Next bấm hụt (bị lớp phủ chặn) không ném lỗi gì cả, nên nếu không
        kiểm tra thì sự cố chỉ lộ ra ở bước sau chót và rất khó lần ngược.
        """
        before = await self.current_step()
        # Người thật liếc lại trang một lượt rồi mới bấm sang bước sau.
        await self.wander()
        await self.pause("sang bước kế tiếp")
        for attempt in range(3):
            await self._click("#next-button")
            for _ in range(10):
                await self.page.wait_for_timeout(1000)
                now_step = await self.current_step()
                if now_step > before or (expect is not None and now_step == expect):
                    return now_step
            self.log.warning("bấm Next lần %d chưa sang bước mới (đang ở %s)",
                             attempt + 1, self.STEPS[before] if 0 <= before < 4 else "?")
        raise YoutubeUploadError(
            "Không sang được bước kế tiếp — vẫn đứng ở "
            f"'{self.STEPS[before] if 0 <= before < 4 else '?'}'. "
            "Thường là do một hộp thoại con còn mở che mất nút Next.")

    # Kiểm chứng 2026-08-19 bằng một lượt đăng THẬT trên profile GPM "Flow 002"
    # (kênh có 8 video): dòng End screen ở bước "Video elements" có hai nút,
    # và đường đi tới video gần nhất dài hơn nó có vẻ:
    #
    #   #import-from-video-button ("Import from video" trên dòng End screen)
    #     -> KHÔNG mở bảng chọn video, mà mở EDITOR End Screens
    #        (<ytve-modal-host> + <ytve-editor> + <ytve-endscreen-template-picker>)
    #   #import-endscreen-from-video-button ("Import from video" TRONG editor)
    #     -> mới mở <ytcp-video-pick-dialog> tiêu đề "Choose specific video":
    #        lưới <ytcp-entity-card.card> xếp 5 ô một hàng, THỨ TỰ DOM ĐÚNG BẰNG
    #        thứ tự hiển thị, nên ô đầu tiên = ô trên cùng bên trái = video đăng
    #        gần nhất. Bấm một ô là nhập luôn, không có nút xác nhận nào nữa.
    #   #endscreens-button ("Add") -> cùng editor đó nhưng để chọn MẪU;
    #     từ 2026-09-01 không dùng nữa, chỉ còn để hỏi dòng này có bị
    #     khoá không.
    #
    # Nút lưu là <ytcp-button id="save-button"> của <ytve-modal-host> (cạnh
    # #discard-button), KHÔNG phải một <button> chữ "Save" trần như ghi chú cũ.
    # Lưu xong nút trên dòng End screen đổi từ "Add" thành "Edit".
    # Cả hai nút của dòng đều bị VÔ HIỆU khi video ngắn hơn 25 giây.
    END_SCREEN_BUTTON = "#endscreens-button"
    IMPORT_FROM_VIDEO_BUTTON = "#import-from-video-button"
    IMPORT_INSIDE_EDITOR_BUTTON = "#import-endscreen-from-video-button"
    VIDEO_PICK_CARDS = "ytcp-video-pick-dialog ytcp-entity-card.card"
    SAVE_BUTTON = "#save-button"

    async def _wait_for_cards(self, cards, seconds: float) -> int:
        for _ in range(max(1, int(seconds))):
            await self.page.wait_for_timeout(1000)
            found = await cards.count()
            if found:
                return found
        return 0

    # Nhãn của mọi ô trong bảng "Choose specific video", đúng thứ tự hiển thị.
    _PICK_LABELS_JS = r"""() => Array.from(document.querySelectorAll(
        'ytcp-video-pick-dialog ytcp-entity-card.card'))
      .map(c => (c.innerText || '').replace(/\s+/g, ' ').trim())"""

    @staticmethod
    def _same_title(left: str, right: str) -> bool:
        """So tiêu đề sau khi bỏ hết dấu cách và ký tự lạ.

        YouTube dựng tiêu đề từ TÊN FILE và bóp méo nó trên đường đi: file
        ``Orcas in 45 Seconds - 1080p.mp4`` thành tiêu đề ``Orcas in 45 Seconds
        1080p`` (mất dấu gạch), còn ô trong bảng chọn lại hiện khoảng trắng đôi.
        So thẳng chuỗi là trượt, nên chuẩn hoá trước.
        """
        first = re.sub(r"\W+", "", str(left or "").casefold())
        return bool(first) and first == re.sub(r"\W+", "", str(right or "").casefold())

    async def set_end_screen(self, *, skip_title: str = "") -> str:
        """Đặt End screen bằng đúng MỘT việc: bấm ô video đăng gần nhất.

        "Import from video" -> editor -> "Import from video" -> bảng chọn ->
        bấm ô đầu tiên KHÔNG PHẢI chính video đang đăng -> Save. Hết.

        Bỏ từ 2026-09-01: đường lui bảng mẫu (gắn một mẫu trống thì thà không
        gắn) và đoạn kéo ngắn cảnh cuối trên timeline. Kênh chưa có video nào
        khác thì trả về "" và đi tiếp — thiếu End screen không phải là lỗi.

        ``skip_title`` là tiêu đề của chính video đang đăng. CHÍNH NÓ CŨNG NẰM
        TRONG BẢNG CHỌN: kiểm chứng 2026-08-28 trên Flow 002, bản nháp vừa gửi
        lên đã kịp chiếm Ô ĐẦU TIÊN của lưới, nên lấy ô đầu một cách máy móc là
        nhập end screen TỪ CHÍNH NÓ — trỏ về mình, mà bản nháp thì chưa có end
        screen nào để nhập. YouTube index bản nháp nhanh chậm tuỳ lúc, nên hỏng
        kiểu này chập chờn, lâu lâu mới dính.

        MỌI đường thoát phải đóng sạch editor — bỏ nó mở thì lớp phủ nuốt luôn
        cú bấm Next ngay sau đó, y như cái bẫy của hộp thoại playlist.

        Video dưới 25 giây bị YouTube khoá cả dòng này; khi đó bỏ qua chứ không
        phải lỗi.
        """
        if await self._disabled(self.END_SCREEN_BUTTON):
            self.log.info("End screen bị khoá (video ngắn hơn 25 giây) -> bỏ qua")
            return "bị khoá"
        # Hộp End screens rộng hơn hẳn form Details; khung nhìn hẹp là bấm trượt
        # Save mà không hề báo lỗi.
        await self.ensure_viewport()
        if not await self._usable(self.IMPORT_FROM_VIDEO_BUTTON):
            self.log.info("không có nút Import from video dùng được (kênh chưa "
                          "có video, hoặc video đã sẵn end screen) -> bỏ qua")
            return ""
        if not await self._click(self.IMPORT_FROM_VIDEO_BUTTON):
            return ""

        cards = self.page.locator(self.VIDEO_PICK_CARDS)
        # Cú bấm trên chỉ mở editor. Bảng chọn video nằm sau MỘT nút import nữa
        # ở trong đó — chờ ngắn rồi bấm tiếp, chứ đứng chờ mãi thì hụt cả lượt.
        count = await self._wait_for_cards(cards, seconds=6)
        if not count:
            await self._click(self.IMPORT_INSIDE_EDITOR_BUTTON, timeout=20000)
            count = await self._wait_for_cards(cards, seconds=30)
        if not count:
            self.log.info("bảng chọn video không có ô nào (kênh chưa có video) "
                          "-> bỏ qua End screen")
            await self._close_end_screen_modal()
            return ""

        labels = await self.page.evaluate(self._PICK_LABELS_JS)
        index = next((slot for slot, text in enumerate(labels)
                      if not self._same_title(text, skip_title)), -1)
        if index < 0:
            self.log.info("bảng chọn chỉ có đúng video đang đăng (%d ô) "
                          "-> bỏ qua End screen", count)
            await self._close_end_screen_modal()
            return ""
        if index:
            self.log.info("bỏ qua %d ô đầu vì đó là chính video đang đăng (%s)",
                          index, str(skip_title)[:40])

        # Ô đầu tiên KHÔNG PHẢI bản nháp này = video đăng gần nhất thật sự.
        label = (labels[index] or "").strip()
        await self.wander()
        await self.pause("chọn video đăng gần nhất")
        await cards.nth(index).click(timeout=15000)
        await self.page.wait_for_timeout(4000)
        saved = await self._save_end_screen()
        label = (label or "video gần nhất")[:60]
        self.log.info("End screen: nhập từ video gần nhất trong %d video — %s%s",
                      count, label, "" if saved else " (chưa lưu được)")
        return label if saved else f"{label} - chưa lưu được"

    # Bước "Video elements" của MỘT SHORT không có End screen lẫn Cards; chỗ đó
    # là dòng "Related video" với đúng một nút. Kiểm chứng 2026-08-31 trên Flow
    # 002: nút này mở THẲNG bảng "Choose specific video" (cùng lưới
    # ``ytcp-entity-card.card``), bấm một ô là Studio lưu ngay — dòng hiện tên
    # video, nút đổi từ "Add" thành "Edit", không có nút Save nào cả.
    SHORT_RELATED_BUTTON = "#shorts-content-links-add-button"
    # PHẢI bó trong hộp thoại upload: trang Content phía sau cũng có một
    # ``#upload-container``, và ``querySelector`` lấy cái đầu tiên trong DOM.
    SHORT_RELATED_ROW = "ytcp-uploads-dialog #upload-container"

    async def video_elements_kind(self, timeout: float = 20.0) -> str:
        """Bước "Video elements" đang bày dòng của Short hay của video thường?

        Hỏi thẳng DOM thay vì suy ra từ link: hai nút này loại trừ nhau tuyệt
        đối, nên đây là câu trả lời không thể sai. Trả về "" khi hết giờ mà
        chưa thấy nút nào — trang chưa dựng xong, và bên gọi cứ đi tiếp theo
        đường video thường (đường đó tự bỏ qua khi không có End screen).
        """
        for _ in range(max(1, int(timeout))):
            if await self._exists(self.SHORT_RELATED_BUTTON):
                return "short"
            if await self._exists(self.END_SCREEN_BUTTON):
                return "video"
            await self.page.wait_for_timeout(1000)
        self.log.warning("bước Video elements không hiện dòng nào quen thuộc "
                         "sau %.0fs", timeout)
        return ""

    async def set_related_video(self, *, skip_title: str = "") -> str:
        """Short: nối "Video liên quan" tới video đăng gần nhất của kênh.

        Đây là chỗ đứng của End screen trên một Short. Cũng vì thế nó dùng lại
        đúng bảng chọn và đúng luật bỏ qua chính bản nháp đang đăng — bản nháp
        vẫn có thể đã kịp được index và chen vào ô đầu.

        Trả về nhãn video đã nối, hoặc "" khi kênh chưa có video nào khác. Không
        có đường lui bằng bảng mẫu như End screen: Short không có mẫu nào cả.
        """
        if not await self._usable(self.SHORT_RELATED_BUTTON):
            self.log.info("Short: không có nút Video liên quan dùng được "
                          "(kênh chưa có video, hoặc đã nối sẵn) -> bỏ qua")
            return ""
        await self.ensure_viewport()
        was = (await self._text(self.SHORT_RELATED_BUTTON)).strip()   # "Add"
        if not await self._click(self.SHORT_RELATED_BUTTON):
            return ""

        cards = self.page.locator(self.VIDEO_PICK_CARDS)
        count = await self._wait_for_cards(cards, seconds=30)
        if not count:
            self.log.info("Short: bảng chọn video rỗng -> bỏ qua Video liên quan")
            await self._dismiss_video_pick_dialog()
            return ""

        labels = await self.page.evaluate(self._PICK_LABELS_JS)
        index = next((slot for slot, text in enumerate(labels)
                      if not self._same_title(text, skip_title)), -1)
        if index < 0:
            self.log.info("Short: bảng chọn chỉ có đúng video đang đăng (%d ô) "
                          "-> bỏ qua Video liên quan", count)
            await self._dismiss_video_pick_dialog()
            return ""
        if index:
            self.log.info("Short: bỏ qua %d ô đầu vì đó là chính video đang đăng",
                          index)

        label = (labels[index] or "").strip()
        await self.wander()
        await self.pause("chọn video liên quan")
        await cards.nth(index).click(timeout=15000)
        await self.page.wait_for_timeout(3000)
        # TUYỆT ĐỐI KHÔNG dọn dẹp gì ở đây. Bấm một ô là bảng chọn tự đóng và
        # Studio tự lưu — nhưng cái lưới ô VẪN NẰM NGUYÊN trong DOM (đo được:
        # 8 ô còn đó suốt 12 giây sau cú bấm). Mọi phép "xem còn mở không" đều
        # ra "còn mở", và cú Escape dọn dẹp tiếp theo rơi vào HỘP THOẠI UPLOAD:
        # cả lượt đăng đóng lại, bản nháp nằm im ở Content. Đã mất hai bản nháp
        # vì đúng chỗ này.
        now = (await self._text(self.SHORT_RELATED_BUTTON)).strip()
        # Bằng chứng đã nhận: nhãn nút đổi ("Add" -> "Edit") hoặc dòng đã mang
        # tên video. Không thấy thì VẪN ĐI TIẾP — một Short thiếu video liên
        # quan vẫn là một Short đăng được.
        linked = bool(now and now != was) or \
            self._mentions(await self._text(self.SHORT_RELATED_ROW), label)
        label = (label or "video gần nhất")[:60]
        self.log.info("Short: Video liên quan = %s%s", label,
                      "" if linked else " (chưa chắc đã nhận)")
        return label if linked else f"{label} - chưa chắc đã nhận"

    @staticmethod
    def _mentions(haystack: str, title: str) -> bool:
        """Dòng đã mang tên video chưa, sau khi bỏ hết dấu cách và ký tự lạ.

        Chỉ so 20 ký tự đầu: dòng cắt bớt tiêu đề dài bằng dấu ba chấm.
        """
        flat = re.sub(r"\W+", "", str(title or "").casefold())[:20]
        return bool(flat) and flat in re.sub(
            r"\W+", "", str(haystack or "").casefold())

    VIDEO_PICK_CLOSE = "ytcp-video-pick-dialog #close"

    async def _dismiss_video_pick_dialog(self) -> None:
        """Đóng bảng chọn khi CHƯA bấm ô nào — chỉ dùng ở hai đường thoát.

        Bấm đúng nút X của chính bảng đó, không gõ Escape: sau cú bấm ô thì
        không thể biết bảng còn mở hay không (lưới ô ở lại DOM vĩnh viễn), nên
        Escape "cho chắc" là canh bạc mà mặt thua là đóng cả hộp thoại đăng.
        Ở đây thì chắc chắn bảng đang mở — ta vừa tự mở nó ra và chưa chọn gì.

        Không bấm được X thì ghi cảnh báo rồi đi tiếp: ``next_step`` sẽ báo lỗi
        rõ ràng nếu lớp phủ thật sự còn chắn, và một lỗi ồn ào ở đó tốt hơn một
        cú Escape lặng lẽ giết cả lượt đăng.
        """
        if await self._click(self.VIDEO_PICK_CLOSE, timeout=8000):
            await self.page.wait_for_timeout(1500)
            return
        self.log.warning("Short: không bấm được nút đóng bảng chọn video")

    async def _save_end_screen(self) -> bool:
        if not await self._click(self.SAVE_BUTTON, timeout=10000):
            modal = self.page.locator("ytve-endscreen-modal")
            for label in ("Save", "Lưu"):
                button = modal.get_by_text(label, exact=True)
                try:
                    if await button.count():
                        await button.last.click(timeout=8000)
                        break
                except Exception:  # noqa: BLE001
                    continue
        # Modal đóng lại là bằng chứng đã lưu; còn mở thì bước sau sẽ bị chặn.
        for _ in range(15):
            await self.page.wait_for_timeout(1000)
            if not await self._end_screen_modal_open():
                return True
        await self._close_end_screen_modal()
        return False

    async def _end_screen_modal_open(self) -> bool:
        return await self._has_visible_child("ytve-endscreen-modal")

    async def _close_end_screen_modal(self) -> None:
        """Không đóng được modal thì mọi bước sau sẽ bị lớp phủ chặn."""
        for _ in range(3):
            if not await self._end_screen_modal_open():
                return
            await self.page.keyboard.press("Escape")
            await self.page.wait_for_timeout(1500)
            discard = self.page.locator("ytve-endscreen-modal").get_by_text(
                "Discard changes", exact=True)
            try:
                if await discard.count():
                    await discard.last.click(timeout=5000)
                    await self.page.wait_for_timeout(1500)
            except Exception:  # noqa: BLE001
                pass
        if await self._end_screen_modal_open():
            raise YoutubeUploadError(
                "Không đóng được cửa sổ End screen — nó sẽ chặn các bước sau.")

    async def wait_checks(self, timeout: float = 3600.0) -> str:
        """Chờ tới khi YouTube báo kiểm tra xong (chỉ bắt tín hiệu XONG).

        Không phân biệt "xong, sạch" với "xong, có vấn đề bản quyền" — cả hai
        đều đi tiếp sang bước publish.
        """
        loop = asyncio.get_event_loop()
        start = loop.time()
        last = ""
        while loop.time() - start < timeout:
            text = " ".join(filter(None, [
                await self._text("ytcp-uploads-dialog .left-button-area"),
                await self._text("ytcp-video-upload-checks"),
            ]))
            text = re.sub(r"\s+", " ", text).strip()
            if text and text != last:
                last = text
                self.log.info("kiểm tra: %s", text[:100])
            if CHECKS_DONE_RE.search(text):
                return text
            await self.page.wait_for_timeout(5000)
        raise YoutubeUploadError(
            f"Sau {timeout / 60:.0f} phút YouTube vẫn chưa báo kiểm tra xong: {last[:120]}")

    async def publish(self, visibility: str = "public") -> str:
        """Đặt chế độ hiển thị rồi bấm Publish; trả về link video."""
        name = VISIBILITY_RADIOS.get(str(visibility or "public").lower(), "PUBLIC")
        await self.wander()
        if not await self._click(f"tp-yt-paper-radio-button[name={name}]"):
            raise YoutubeUploadError(f"Không chọn được chế độ hiển thị {name}")
        await self.page.wait_for_timeout(2500)
        # Ngập ngừng một nhịp trước cú bấm không thể rút lại.
        await self.pause("bấm Publish", scale=1.5)
        link = await self.video_link()
        if not await self._click("#done-button"):
            raise YoutubeUploadError("Không bấm được nút Publish")

        # PHẢI thấy bằng chứng đã đăng. Nếu chỉ bấm rồi tin là xong, một cú bấm
        # hụt sẽ khiến việc đăng bị ghi nhận "thành công" trong khi video vẫn
        # nằm ở dạng nháp.
        confirmed = await self._wait_published(visibility, timeout=90.0)
        link = confirmed.get("url") or link
        self.log.info("đã đăng: %s", (confirmed.get("text") or "")[:80])
        for label in ("Close", "Đóng"):
            button = self.page.get_by_role("button", name=label, exact=True)
            try:
                if await button.count():
                    await button.last.click(timeout=6000)
                    break
            except Exception:  # noqa: BLE001
                continue
        await self.page.wait_for_timeout(2000)
        return link

    # Hộp thoại upload CŨNG chứa sẵn "Video link https://youtu.be/…" từ trước khi
    # đăng, nên chỉ thấy link là chưa đủ để kết luận đã đăng. Hộp thoại xác nhận
    # thật là cái KHÔNG có step badge (Details/Video elements/…). Chỉ PUBLIC mới
    # có hộp này — xem ``_wait_published``.
    _PUBLISHED_JS = """() => {
      const vis = e => { const r = e.getBoundingClientRect();
                         return r.width > 40 && r.height > 40; };
      const dialogs = Array.from(
        document.querySelectorAll('tp-yt-paper-dialog, ytcp-dialog')).filter(vis);
      for (const d of dialogs) {
        if (d.querySelector('[id^=step-badge-]')) continue;   // đây là hộp upload
        const text = (d.innerText || '').replace(/\\s+/g, ' ').trim();
        if (!/video published|published|đã xuất bản|share a link|chia sẻ/i.test(text)) {
          continue;
        }
        const a = d.querySelector('a#video-link, a[href*="youtu.be"],'
          + ' a[href*="youtube.com/watch"], a[href*="/shorts/"]');
        return {text: text.slice(0, 200), url: a ? a.href : ''};
      }
      return null;
    }"""

    async def _wait_published(self, visibility: str = "public",
                              timeout: float = 90.0) -> dict:
        """Bằng chứng YouTube đã nhận cú bấm cuối. Hai chế độ, hai bằng chứng.

        PUBLIC: hộp thoại "Video published" kèm link chia sẻ.

        UNLISTED / PRIVATE: KHÔNG có hộp thoại nào cả. Kiểm chứng 2026-08-31
        trên Flow 002 bằng một Short đặt private, chạy trọn qua hàng đợi: nút
        chốt ghi "Save" chứ không phải "Publish", bấm xong ``ytcp-uploads-dialog``
        biến sạch khỏi DOM và Studio quay về danh sách Content — video nằm đó,
        đúng chế độ Private. Đứng chờ một câu "published" không bao giờ tới thì
        một lượt đăng ĐÚNG vẫn bị ghi là thất bại, và người dùng đi tìm bản nháp
        không tồn tại. Ở đây chính việc hộp thoại đóng lại là bằng chứng: bấm
        hụt thì nó còn nguyên.
        """
        public = str(visibility or "public").strip().lower() in ("", "public")
        loop = asyncio.get_event_loop()
        start = loop.time()
        while loop.time() - start < timeout:
            found = await self.page.evaluate(self._PUBLISHED_JS)
            if found:
                return found
            if not public and not await self._exists("ytcp-uploads-dialog"):
                self.log.info("hộp thoại đăng đã đóng -> đã lưu ở chế độ %s",
                              visibility)
                return {"text": f"đã lưu ở chế độ {visibility}", "url": ""}
            await self.page.wait_for_timeout(2000)
        raise YoutubeUploadError(
            "Đã bấm nút chốt nhưng hộp thoại đăng vẫn còn nguyên — "
            "video có thể vẫn đang ở dạng nháp, hãy kiểm tra lại trên Studio."
            if not public else
            "Đã bấm Publish nhưng YouTube không hiện xác nhận đã đăng — "
            "video có thể vẫn đang ở dạng nháp, hãy kiểm tra lại trên Studio.")

    # -- toàn bộ một lượt đăng --------------------------------------------
    def _require_kind(self, video_kind: str, elements_kind: str) -> None:
        """Loại video Studio bày ra phải khớp với loại người dùng đã chọn.

        ``elements_kind`` là kết quả của ``video_elements_kind`` — đọc từ bước
        "Video elements", chỗ DUY NHẤT trong hộp thoại nói thật về loại video.
        Không đối chiếu bằng link ở bước Details: link đi qua hai đời giá trị và
        đời đầu tiên đã sai sẵn, nên chốt ở đó là huỷ oan những lượt đăng đúng.

        Kiểm được thì file đã gửi lên rồi — không tránh được, YouTube chỉ nói
        sau khi nhận file. Nhưng vẫn CÒN TRƯỚC nút Publish: dừng ở đây để lại
        một bản NHÁP RIÊNG TƯ (xoá được), đi tiếp là đăng nhầm loại lên kênh.

        Lớp gác chính vẫn là phép đo ffprobe lúc xếp lịch, chạy khi chưa gửi gì.
        Chỗ này chỉ bắt những ca cái thước ngoài kia đo hụt.
        """
        wanted = str(video_kind or "auto").strip().lower()
        if elements_kind not in ("short", "video") or wanted not in ("short", "long"):
            return                       # không rõ, hoặc người dùng để "tự nhận"
        short = elements_kind == "short"
        if short == (wanted == "short"):
            return
        got, asked = ("Short", "video thường") if short else ("video thường", "Short")
        raise YoutubeUploadError(
            f"Node để 'Loại video = {asked}' nhưng YouTube xếp file này thành "
            f"{got}. Đã dừng trước khi đăng; bản nháp riêng tư còn trên Studio, "
            "hãy xoá nó rồi sửa lại file hoặc đổi tham số của node.")

    async def upload(self, *, video: str, thumbnail: str = "", description: str = "",
                     tags: list[str] | None = None, playlist_first: bool = True,
                     ai_altered: bool | None = None, end_screen: bool = True,
                     visibility: str = "public", channel: str = "",
                     video_kind: str = "auto", expect_short: bool | None = None,
                     short_hashtag: bool = True,
                     checks_timeout: float = 3600.0,
                     upload_timeout: float = 1800.0) -> dict:
        report: dict = {"video": video}
        # Trước mọi thứ: khung nhìn phải đủ rộng. Cửa sổ hẹp làm các nút nằm
        # ngoài vùng nhìn, và Playwright bấm trượt mà KHÔNG ném lỗi nào cả.
        await self.ensure_viewport()
        await self.open_upload_dialog(channel)
        await self.select_video(video, timeout=upload_timeout)
        report["title"] = await self.page.evaluate(
            "() => { const e = document.querySelector('#title-textarea #textbox');"
            " return e ? (e.innerText || '').trim() : ''; }")
        # Mô tả phải điền NGAY ở đây, mà hộp thoại thì chưa nói thật về loại
        # video cho tới bước sau. Nên #Shorts đi theo phép đo ffprobe của bên
        # gọi (``expect_short``) — thứ duy nhất đã biết chắc từ trước khi mở
        # trình duyệt. Không đo được thì thôi, không gắn.
        if expect_short and short_hashtag:
            description = self.with_short_hashtag(description)
        await self.set_description(description)
        await self.set_thumbnail(thumbnail)
        if playlist_first:
            report["playlist"] = await self.select_first_playlist()
        report["tags"] = await self.add_tags(tags or [])
        await self.set_ai_disclosure(ai_altered)
        await self.next_step(expect=1)               # Details -> Video elements
        # Chỗ duy nhất hộp thoại nói thật về loại video. Hỏi nó MỘT LẦN rồi
        # dùng cho cả hai việc: đối chiếu với tham số node, và rẽ nhánh.
        elements_kind = await self.video_elements_kind()
        report["short"] = elements_kind == "short"
        self.log.info("YouTube xếp video này là %s",
                      "SHORT" if report["short"] else "video thường")
        self._require_kind(video_kind, elements_kind)
        if end_screen:
            # Truyền tiêu đề xuống để bảng chọn video không lấy nhầm chính
            # bản nháp đang đăng. Short không có End screen — chỗ đó là dòng
            # "Video liên quan", cùng mục đích: trỏ người xem sang video khác.
            title = str(report.get("title") or "")
            if elements_kind == "short":
                report["related_video"] = await self.set_related_video(
                    skip_title=title)
            else:
                report["end_screen"] = await self.set_end_screen(skip_title=title)
        await self.next_step(expect=2)               # -> Initial check
        report["checks"] = await self.wait_checks(timeout=checks_timeout)
        await self.next_step(expect=3)               # -> Visibility
        report["url"] = await self.publish(visibility)
        return report
