"""Ngữ cảnh đọc thẳng từ DOM trang xem — thứ THAY THẾ phụ đề đã bị chặn.

Đường phụ đề đã bỏ hẳn: đo thật 2026-08-15 trên profile Flow 004, gọi chính
``baseUrl`` của caption track trả HTTP 200 với body DÀI 0 BYTE ở cả 4 định dạng
(raw/json3/srv3/vtt) trên cả 3 video, vì URL không có ``pot`` (proof-of-origin
token) mà YouTube nay đòi. Bảng "Hiện bản chép lời" cũng bung ra rỗng y hệt do
cùng lấy từ endpoint đó.

Câu comment nay neo vào TIÊU ĐỀ. Hai nguồn dưới đây chỉ thêm vào cho model bắt
được tone, và đã đo thật là ĐỌC ĐƯỢC bình thường:

* **Mô tả + tiêu đề + tên kênh** — lấy từ ``ytInitialPlayerResponse.videoDetails``
  chứ không bới DOM. Hai cách cho ra cùng kết quả (đã đối chiếu), nhưng
  ``videoDetails`` có ``videoId`` đi kèm nên **kiểm tra được là đúng video đang
  xem hay không** — điều hướng kiểu SPA giữ dữ liệu của video TRƯỚC một lúc, mà
  đọc DOM thì không có cách nào biết mình đang cầm dữ liệu cũ. Nó cũng cho luôn
  ``lengthSeconds`` và ``author`` mà không phải chờ DOM ổn định.
* **Vài comment top** — ``ytd-comment-thread-renderer #content-text`` (đo được
  40 thread trên video có bật bình luận, đọc ra đúng nội dung). Đọc chúng vừa
  cho model biết video nói gì, vừa cho nó bắt được TONE của khán giả kênh đó.

Cả hai đều chỉ ĐỌC dữ liệu có sẵn, không bấm, không mở panel — vẫn đúng nghĩa
"âm thầm" như yêu cầu ban đầu.
"""
from __future__ import annotations

from app.core.logging_setup import get_logger

log = get_logger("nurture-context")

_READ_JS = r"""
([maxComments, videoId]) => {
  const text = (el) => el ? (el.innerText || el.textContent || '')
                              .replace(/\s+/g, ' ').trim() : '';

  // Mô tả/tiêu đề/kênh lấy từ videoDetails — có videoId đi kèm nên KIỂM TRA
  // ĐƯỢC là đúng video đang xem. Không khớp thì thà trả rỗng còn hơn nạp nhầm
  // ngữ cảnh của video khác (xem docstring).
  let details = {};
  let stale = false;
  try {
    const d = window.ytInitialPlayerResponse.videoDetails;
    if (d && (!videoId || d.videoId === videoId)) details = d;
    else if (d) stale = true;
  } catch (e) {}

  const comments = Array.from(
      document.querySelectorAll('ytd-comment-thread-renderer'))
    .slice(0, maxComments)
    .map(t => text(t.querySelector('#content-text')))
    .filter(s => s.length > 3);

  // "Tính năng bình luận đã bị tắt" hiện dưới dạng ytd-message-renderer trong
  // #comments mà KHÔNG có ô nhập nào -> nhận ra ngay, khỏi chờ hết timeout.
  const box = document.querySelector('#comments');
  const disabled = !!(box
      && box.querySelector('ytd-message-renderer')
      && !box.querySelector('#placeholder-area'));

  return {
    description: String(details.shortDescription || '')
                   .replace(/\s+/g, ' ').trim().slice(0, 1200),
    title: String(details.title || ''),
    channel: String(details.author || ''),
    duration: Number(details.lengthSeconds || 0),
    comments,
    commentsDisabled: disabled,
    stale,
  };
}
"""


_EMPTY = {"description": "", "title": "", "channel": "", "duration": 0.0,
          "comments": [], "commentsDisabled": False, "stale": False}


async def read(page, *, max_comments: int = 6, video_id: str = "") -> dict:
    """Ngữ cảnh trang xem. Lỗi thì trả về khung rỗng chứ không ném.

    Truyền ``video_id`` để chặn dữ liệu của video TRƯỚC: điều hướng kiểu SPA
    giữ nguyên ``ytInitialPlayerResponse`` cũ một lúc, và một comment viết theo
    mô tả của video khác thì vô nghĩa với người đọc.
    """
    try:
        data = await page.evaluate(_READ_JS, [int(max_comments), str(video_id or "")])
    except Exception as exc:  # noqa: BLE001
        log.debug("đọc ngữ cảnh trang lỗi: %s", exc)
        return dict(_EMPTY)
    if data.get("stale"):
        log.info("dữ liệu trang còn của video trước -> bỏ phần mô tả")
    log.debug("ngữ cảnh: mô tả %d ký tự, %d comment, tắt cmt=%s",
              len(data.get("description") or ""), len(data.get("comments") or []),
              data.get("commentsDisabled"))
    return data


async def comments_disabled(page) -> bool:
    """Video khoá bình luận hay không — hỏi riêng cho rẻ.

    Không có phép này thì mỗi video khoá bình luận phải chờ hết 15 giây timeout
    của ``wait_for_selector`` rồi mới bỏ cuộc. Đo thật: 2 trong 3 video bốc ngẫu
    nhiên đều khoá bình luận, nên đây không phải trường hợp hiếm.
    """
    return bool((await read(page, max_comments=0)).get("commentsDisabled"))
