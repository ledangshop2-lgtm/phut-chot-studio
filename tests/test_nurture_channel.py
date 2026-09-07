"""Nuôi kênh: nhịp người, comment sạch, và tính TÁCH BIỆT.

Bốn thứ dễ hỏng nhất mà nhìn log không thấy:
1. Nhịp thao tác trôi về hằng số -> nhìn là biết máy.
2. Comment bị dán nguyên si phần thừa của model ("Comment: "…"") lên YouTube.
3. Comment ra sai thứ tiếng, hoặc dính emoji trong khi yêu cầu là cấm.
4. Vòng nuôi tranh profile với mục workflow đang chạy và ĐÓNG trình duyệt của họ.
"""
import asyncio
import random

from app.core.config import AppConfig
from app.core.db import Database
from app.core.models import ProfileRecord, ProfileRole, ProfileState, now
from app.nurture import voice_keys
from app.nurture.driver import NurtureDriver, clean_query, video_id_from_url
from app.nurture.groq_client import (
    GroqClient, GroqError, is_chat_model, parse_json_blob, strip_reasoning,
)
from app.nurture.human import Human, pick_watch_seconds, roll
from app.nurture.languages import hl_of, hl_of_language, language_of
from app.nurture.prompts import _context_block, check_language, clean_comment
from app.nurture.runner import NurtureRunner


# --- đồ giả ---------------------------------------------------------------
class FakeKeyboard:
    def __init__(self, page):
        self.page = page

    async def type(self, text):
        self.page.typed.append(text)

    async def press(self, key):
        self.page.typed.append(f"<{key}>")


class FakeMouse:
    def __init__(self, page):
        self.page = page

    async def wheel(self, dx, dy):
        self.page.wheels.append(dy)

    async def move(self, x, y, steps=1):
        self.page.moves.append((x, y))


class FakePage:
    def __init__(self):
        self.typed: list[str] = []
        self.wheels: list[int] = []
        self.moves: list[tuple] = []
        self.waits: list[int] = []
        self.keyboard = FakeKeyboard(self)
        self.mouse = FakeMouse(self)

    async def wait_for_timeout(self, ms):
        self.waits.append(int(ms))


def _db(tmp_path) -> Database:
    return Database(tmp_path / "nurture.db")


# --- nhịp người ------------------------------------------------------------
def test_pauses_are_random_inside_the_configured_window():
    human = Human(FakePage(), step_delay=(0.5, 1.5))
    delays = [asyncio.run(human.pause("thao tác")) for _ in range(40)]

    assert all(0.5 <= d <= 1.5 for d in delays)
    assert len(set(delays)) > 5, "delay lặp lại -> không thật sự ngẫu nhiên"


def test_a_reversed_window_is_swapped_instead_of_never_pausing():
    human = Human(FakePage(), step_delay=(2.0, 0.4))
    assert (human.delay_min, human.delay_max) == (0.4, 2.0)


def test_hesitation_is_occasional_and_much_longer_than_a_normal_pause():
    random.seed(11)
    page = FakePage()
    human = Human(page, step_delay=(0.5, 1.0))
    delays = [asyncio.run(human.hesitate(0.5)) for _ in range(80)]

    long_ones = [d for d in delays if d]
    assert long_ones, "không bao giờ chần chừ -> nhịp quá đều"
    assert len(long_ones) < 80, "lần nào cũng chần chừ cũng là một khuôn khác"
    assert all(d > 3.0 for d in long_ones)


def test_typing_goes_character_by_character_with_uneven_gaps():
    page = FakePage()
    human = Human(page, step_delay=(0.0, 0.0))
    asyncio.run(human.type_text("kinh te han quoc", typo_chance=0.0))

    # Ô tìm kiếm phải được GÕ, không phải dán một phát cả cụm.
    assert "".join(page.typed) == "kinh te han quoc"
    assert len(page.typed) == len("kinh te han quoc")
    assert len(set(page.waits)) > 3, "nhịp gõ đều tăm tắp -> lộ là máy"


def test_typing_sometimes_makes_a_typo_and_backspaces_it():
    random.seed(3)
    page = FakePage()
    human = Human(page, step_delay=(0.0, 0.0))
    asyncio.run(human.type_text("aaaaaaaaaaaaaaaaaaaa", typo_chance=0.9))

    assert "<Backspace>" in page.typed
    # Gõ nhầm rồi xoá thì nội dung cuối cùng vẫn phải đúng.
    text = ""
    for token in page.typed:
        text = text[:-1] if token == "<Backspace>" else text + token
    assert text == "aaaaaaaaaaaaaaaaaaaa"


def test_browse_scroll_goes_down_but_also_pulls_back_up():
    random.seed(5)
    page = FakePage()
    human = Human(page, step_delay=(0.0, 0.0))
    for _ in range(12):
        asyncio.run(human.browse_scroll((2, 7)))

    assert any(w > 0 for w in page.wheels)
    assert any(w < 0 for w in page.wheels), "chỉ vuốt xuống, không bao giờ kéo lại"


def test_scroll_is_split_into_several_wheel_notches():
    page = FakePage()
    human = Human(page, step_delay=(0.0, 0.0))
    asyncio.run(human.scroll(600))
    # Bánh xe thật quay nhiều nấc chứ không nhảy đúng 600px một phát.
    assert len(page.wheels) >= 2
    assert all(abs(w) < 600 for w in page.wheels)


def test_human_mode_off_removes_every_pause():
    human = Human(FakePage(), step_delay=(1.0, 2.0), enabled=False)
    assert asyncio.run(human.pause("x")) == 0.0
    assert asyncio.run(human.hesitate(1.0)) == 0.0


# --- thời lượng xem --------------------------------------------------------
def test_watch_time_follows_the_video_length_not_a_fixed_number():
    short = [pick_watch_seconds(120, (0.2, 0.7), (10, 3600)) for _ in range(30)]
    long = [pick_watch_seconds(3600, (0.2, 0.7), (10, 3600)) for _ in range(30)]

    assert all(24 <= s <= 84 for s in short)
    assert sum(long) / len(long) > sum(short) / len(short)
    assert len(set(short)) > 20, "xem video nào cũng đúng một số giây -> máy"


def test_watch_time_is_clamped_by_the_caps_at_both_ends():
    assert pick_watch_seconds(36000, (0.5, 0.5), (45, 900)) == 900
    assert pick_watch_seconds(10, (0.1, 0.1), (45, 900)) == 45


def test_unknown_duration_falls_back_to_the_cap_window():
    values = [pick_watch_seconds(0, (0.2, 0.7), (45, 900)) for _ in range(20)]
    assert all(45 <= v <= 900 for v in values)


def test_comment_rate_lands_near_the_configured_15_percent():
    random.seed(2026)
    hits = sum(1 for _ in range(20_000) if roll(0.15))
    assert 0.13 < hits / 20_000 < 0.17


# --- ngôn ngữ theo nước ----------------------------------------------------
def test_a_danish_channel_searches_in_danish_not_english():
    assert "Danish" in language_of("DK")
    assert hl_of("DK") == "da"
    assert "Korean" in language_of("KR")
    assert language_of("không-có-nước-này") == language_of("US")


# --- quảng cáo -------------------------------------------------------------
class AdPage(FakePage):
    """Trang giả có quảng cáo chèn, nút Bỏ qua sáng lên sau `skip_after` lượt hỏi."""

    def __init__(self, ad_slices=3, skip_after=1, hidden_twin=True):
        super().__init__()
        self.ad_left = ad_slices
        self.skip_after = skip_after
        self.asked = 0
        self.hidden_twin = hidden_twin
        self.clicks: list[tuple] = []
        self.length_seconds = 2400          # video thật 40 phút
        self.ad_duration = 15               # quảng cáo 15 giây

    async def evaluate(self, script, arg=None):
        if "ad-showing" in script:
            return self.ad_left > 0
        if "lengthSeconds" in script:
            return self.length_seconds
        if "v.duration" in script:
            # Thẻ <video> là của QUẢNG CÁO khi đang chèn.
            return self.ad_duration if self.ad_left > 0 else self.length_seconds
        if "getBoundingClientRect" in script:
            self.asked += 1
            if self.ad_left <= 0 or self.asked <= self.skip_after:
                return None                 # nút chưa sáng
            return {"x": 100.0, "y": 200.0, "w": 120.0, "h": 40.0}
        return None

    async def mouse_click(self, x, y):
        self.clicks.append((x, y))
        self.ad_left = 0                    # bấm Bỏ qua -> hết quảng cáo


class AdMouse(FakeMouse):
    async def click(self, x, y):
        await self.page.mouse_click(x, y)


def _ad_driver(page):
    page.mouse = AdMouse(page)
    return NurtureDriver(page, human=Human(page, step_delay=(0.0, 0.0)), hl="ja")


def test_a_skip_button_gets_clicked_when_an_ad_is_playing():
    page = AdPage()
    driver = _ad_driver(page)
    asyncio.run(driver.skip_ads(max_wait=30))

    assert page.clicks, "có nút Bỏ qua mà không bấm"
    assert not asyncio.run(driver.ad_showing()), "bấm rồi mà quảng cáo vẫn còn"


def test_it_waits_for_the_skip_button_instead_of_giving_up_on_the_first_look():
    # Nút Bỏ qua chỉ sáng sau vài giây. Hỏi một lần rồi bỏ cuộc thì mọi quảng
    # cáo đều bị ngồi xem hết.
    page = AdPage(skip_after=4)
    asyncio.run(_ad_driver(page).skip_ads(max_wait=30))
    assert page.clicks, "bỏ cuộc trước khi nút Bỏ qua kịp sáng"


def test_the_skip_click_is_not_dead_centre_on_the_button():
    # Cú click nào cũng rơi đúng tâm hình chữ nhật là thứ người thật không làm được.
    seen = set()
    for _ in range(25):
        page = AdPage()
        asyncio.run(_ad_driver(page).skip_ads(max_wait=30))
        seen.update(page.clicks)
    assert len(seen) > 5, "toạ độ bấm lặp lại -> lộ là máy"
    assert all(100 <= x <= 220 and 200 <= y <= 240 for x, y in seen)


def test_nothing_is_clicked_when_there_is_no_ad():
    page = AdPage(ad_slices=0)
    assert asyncio.run(_ad_driver(page).skip_ads(max_wait=5)) == 0.0
    assert page.clicks == []


def test_duration_uses_the_real_video_not_the_ad_that_is_playing():
    # video.duration TRONG lúc quảng cáo chạy là độ dài QUẢNG CÁO (15s). Lấy
    # nhầm số đó thì video 40 phút bị tính ra chỉ xem vài giây rồi thoát.
    page = AdPage()
    assert asyncio.run(_ad_driver(page).duration()) == 2400


def test_duration_refuses_to_guess_rather_than_return_the_ad_length():
    page = AdPage()
    page.length_seconds = 0              # videoDetails không đọc được
    assert asyncio.run(_ad_driver(page).duration()) == 0.0,         "đang có quảng cáo mà vẫn trả về độ dài của nó"


def test_ad_time_is_not_counted_as_watch_time():
    page = AdPage()
    driver = _ad_driver(page)
    watched = asyncio.run(driver.watch(30.0, idle_scroll_chance=0.0))
    # Quãng quảng cáo bị bỏ ra ngoài -> vẫn xem đủ 30 giây video thật.
    assert watched >= 30.0
    assert page.clicks, "quảng cáo giữa chừng không được bấm bỏ qua"


# --- link video ------------------------------------------------------------
def test_video_id_is_read_from_every_link_shape_youtube_uses():
    assert video_id_from_url("/watch?v=dQw4w9WgXcQ&list=X") == "dQw4w9WgXcQ"
    assert video_id_from_url("https://youtu.be/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert video_id_from_url("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert video_id_from_url("https://www.youtube.com/") == ""


# --- comment ---------------------------------------------------------------
def test_page_context_is_only_tone_help_not_the_thing_being_praised():
    block = _context_block({
        "description": "「世界一の絶景」を売る島がある",
        "comments": ["めっちゃ good", "続き待ってます"],
    })
    assert "「世界一の絶景」を売る島がある" in block
    assert "ĐỪNG chép lại" in block, "phải dặn đừng chép comment người khác"


def test_empty_page_context_adds_nothing_to_the_prompt():
    assert _context_block(None) == ""
    assert _context_block({"description": "  ", "comments": []}) == ""


def test_the_prompt_never_asks_for_a_timestamp_anymore():
    # Phụ đề đã bỏ hẳn (timedtext trả 200 rỗng), nên KHÔNG được còn chỗ nào
    # xui model ghi mốc — bịa "11:02 nói khá đúng" là lộ ngay.
    from app.nurture import prompts
    body = prompts.COMMENT_USER + prompts.COMMENT_SYSTEM
    for word in ("mốc thời gian", "timestamp", "11:02", "phụ đề"):
        assert word not in body, f"prompt vẫn còn nhắc {word!r}"
    assert "TIÊU ĐỀ" in prompts.COMMENT_USER


def test_comment_is_stripped_of_the_wrapper_the_model_adds():
    assert clean_comment('Comment: "11:02 nói khá chuẩn luôn"') == "11:02 nói khá chuẩn luôn"
    assert clean_comment("  đoạn cuối hơi lag ngl  ") == "đoạn cuối hơi lag ngl"
    assert clean_comment("xịn thật #youtube #viral") == "xịn thật"
    assert clean_comment("hay á\nCòn phương án 2: ...") == "hay á"


def test_no_emoji_ever_reaches_the_comment_box():
    # Cấm hẳn theo yêu cầu. Dặn trong prompt là chưa đủ — model vẫn thả emoji ở
    # một phần đáng kể số lượt, nên phải cắt ở khâu dọn.
    assert clean_comment("絶景ヤバいw 📈") == "絶景ヤバいw"
    assert clean_comment("cái twist đó đỉnh 🔥🔥🔥") == "cái twist đó đỉnh"
    assert clean_comment("hay phết á (^_^)") == "hay phết á"
    assert clean_comment("chuẩn luôn ✨👀") == "chuẩn luôn"


def test_quotes_are_stripped_even_when_an_emoji_sits_after_them():
    # Cắt emoji phải chạy TRƯỚC phép gỡ ngoặc: `"…" 🔥` thì ký tự cuối là emoji
    # nên phép gỡ ngoặc không nhận ra cặp bao ngoài và để nguyên dấu " lên YouTube.
    assert clean_comment('Comment: "cái twist đó đỉnh thật" 🔥🔥') == "cái twist đó đỉnh thật"


def test_machine_sounding_comments_are_rejected_instead_of_posted():
    for bad in ("Video rất hay, cảm ơn bạn đã chia sẻ!",
                "Rất hữu ích, chúc kênh phát triển",
                "Great video, thanks for sharing"):
        try:
            clean_comment(bad)
        except GroqError:
            continue
        raise AssertionError(f"đã để lọt comment máy móc: {bad}")


def test_an_essay_length_comment_is_rejected():
    try:
        clean_comment("x" * 400)
    except GroqError:
        return
    raise AssertionError("comment dài như bài luận vẫn được cho qua")


def test_json_from_the_model_is_read_even_inside_a_code_fence():
    assert parse_json_blob('```json\n["a", "b"]\n```') == ["a", "b"]
    assert parse_json_blob('Đây là kết quả: ["a"]') == ["a"]
    assert parse_json_blob('{"keywords": ["a"]}') == {"keywords": ["a"]}


def test_reasoning_scratchpad_never_reaches_the_comment_box():
    # qwen/qwen3.6-27b trả kèm khối <think> — dán thẳng lên YouTube là lộ cả prompt.
    assert strip_reasoning("<think>Ta nên viết gì nhỉ…</think>7:00 chuẩn") == "7:00 chuẩn"
    assert strip_reasoning("<thinking>abc</thinking>  ok  ") == "ok"
    assert strip_reasoning("không có khối nào") == "không có khối nào"


def test_a_truncated_reasoning_block_yields_nothing_rather_than_half_a_draft():
    # Cụt vì chạm max_tokens: model chưa kịp trả lời, đừng đăng nửa đoạn nháp.
    assert strip_reasoning("<think>đang nghĩ mà hết chỗ") == ""
    assert strip_reasoning("Câu trả lời<think>rồi nghĩ tiếp") == "Câu trả lời"


def test_guard_and_speech_models_are_kept_out_of_the_chat_list():
    # Kiểm chứng trên /models thật: 15 model, 6 cái dưới đây không viết được comment.
    for bad in ("meta-llama/llama-prompt-guard-2-86m", "openai/gpt-oss-safeguard-20b",
                "whisper-large-v3-turbo", "canopylabs/orpheus-v1-english"):
        assert not is_chat_model(bad), bad
    for good in ("openai/gpt-oss-120b", "qwen/qwen3.6-27b", "llama-3.3-70b-versatile"):
        assert is_chat_model(good), good


def test_every_default_model_is_a_usable_chat_model():
    assert all(is_chat_model(m) for m in AppConfig().groq.models)


# --- soi ngôn ngữ ----------------------------------------------------------
def test_a_vietnamese_answer_on_a_danish_channel_is_rejected():
    # Lỗi quan sát thật: model nhỏ bám theo tiếng của PROMPT thay vì của kênh.
    try:
        check_language("đúng quá thì dân chủ đó 28 29 30 rồi", hl_of("DK"))
    except GroqError as exc:
        assert "tiếng Việt" in str(exc)
        return
    raise AssertionError("comment tiếng Việt vẫn lọt lên kênh Đan Mạch")


def test_real_danish_comments_pass_the_check():
    for good in ("7:00 voksede med 60 procent virker ret sandsynligt",
                 "den danske økonomi voksede med 29 procent",
                 "31% vækst, eksport boom 😱"):
        check_language(good, hl_of("DK"))


def test_a_latin_answer_on_a_korean_channel_is_rejected():
    try:
        check_language("this is clearly english not korean at all", hl_of("KR"))
    except GroqError:
        check_language("11:02 진짜 객관적으로 말하네", hl_of("KR"))   # tiếng Hàn thì qua
        return
    raise AssertionError("comment tiếng Anh vẫn lọt lên kênh Hàn")


def test_vietnamese_is_allowed_when_vietnamese_is_the_target():
    check_language("11:02 nói khá khách quan á", "vi")


def test_an_unknown_language_skips_the_check_instead_of_rejecting_everything():
    check_language("bất cứ thứ gì", "")          # không biết chuẩn -> cho qua


def test_an_overridden_language_is_matched_back_to_its_code():
    # Kênh gán Hàn Quốc nhưng khán giả Việt -> phải soi theo tiếng Việt.
    assert hl_of_language("tiếng Việt") == "vi"
    assert hl_of_language("Vietnamese (tiếng Việt)") == "vi"
    assert hl_of_language("Danish (dansk)") == "da"
    assert hl_of_language("thứ tiếng nào đó lạ hoắc") == ""


# --- key mượn của VOICE ----------------------------------------------------
def test_groq_keys_are_read_from_the_voice_projects_settings_file(tmp_path):
    ini = tmp_path / "settings.ini"
    ini.write_text(
        "[window]\ngeometry=@ByteArray(\\x1\\xd9\\xd0)\n"
        "[batch_tts]\ngroq_model=whisper-large-v3-turbo\n"
        "groq_api_keys=gsk_mot gsk_hai,gsk_ba\n"
        "[batch]\nrows_json=\"[{\\\"a\\\": 1}]\"\n",
        encoding="utf-8")

    # Đọc bằng tay chứ không configparser: dòng @ByteArray phải không làm sập.
    assert voice_keys.split_keys(voice_keys.read_raw(ini)) == \
        ["gsk_mot", "gsk_hai", "gsk_ba"]


def test_a_missing_voice_settings_file_is_not_an_error(tmp_path):
    assert voice_keys.read_raw(tmp_path / "không-có.ini") == ""

    cfg = AppConfig()
    cfg.groq.voice_settings_path = str(tmp_path / "không-có.ini")
    assert voice_keys.keys_from_voice(cfg) == []
    assert "Không thấy" in voice_keys.describe(cfg)


def test_voice_keys_and_manual_keys_are_merged_without_duplicates(tmp_path):
    ini = tmp_path / "settings.ini"
    ini.write_text("[batch_tts]\ngroq_api_keys=gsk_chung gsk_voice\n", encoding="utf-8")
    cfg = AppConfig()
    cfg.groq.voice_settings_path = str(ini)
    cfg.groq.api_keys = ["gsk_chung", "gsk_tay"]

    assert GroqClient(cfg).resolve_keys() == ["gsk_chung", "gsk_voice", "gsk_tay"]


def test_turning_off_the_voice_source_leaves_only_the_manual_keys(tmp_path):
    ini = tmp_path / "settings.ini"
    ini.write_text("[batch_tts]\ngroq_api_keys=gsk_voice\n", encoding="utf-8")
    cfg = AppConfig()
    cfg.groq.voice_settings_path = str(ini)
    cfg.groq.api_keys = ["gsk_tay"]
    cfg.groq.use_voice_keys = False

    assert GroqClient(cfg).resolve_keys() == ["gsk_tay"]


def test_the_key_cache_is_only_rebuilt_when_asked(tmp_path):
    ini = tmp_path / "settings.ini"
    ini.write_text("[batch_tts]\ngroq_api_keys=gsk_cu\n", encoding="utf-8")
    cfg = AppConfig()
    cfg.groq.voice_settings_path = str(ini)
    client = GroqClient(cfg)
    assert client.resolve_keys() == ["gsk_cu"]

    ini.write_text("[batch_tts]\ngroq_api_keys=gsk_moi\n", encoding="utf-8")
    assert client.resolve_keys() == ["gsk_cu"], "đọc lại file mỗi lượt gọi là phí"
    assert client.resolve_keys(refresh=True) == ["gsk_moi"]


def test_having_no_key_anywhere_says_where_to_put_one(tmp_path):
    cfg = AppConfig()
    cfg.groq.voice_settings_path = str(tmp_path / "trống.ini")
    try:
        asyncio.run(GroqClient(cfg).chat("a", "b"))
    except GroqError as exc:
        assert "VOICE" in str(exc)
        return
    raise AssertionError("không có key mà vẫn gọi API")


def test_a_query_is_flattened_to_one_line():
    assert clean_query("  kinh tế\n Hàn   Quốc ") == "kinh tế Hàn Quốc"
    assert len(clean_query("x" * 200)) == 90


# --- vòng nền: tách biệt và không tranh profile ---------------------------
class FakeGpm:
    def __init__(self):
        self.started: list[str] = []
        self.closed: list[str] = []

    def start(self, profile_id, **kwargs):
        self.started.append(profile_id)
        return {"remote_debugging_port": 9222}

    def close_profile(self, profile_id):
        self.closed.append(profile_id)


class FakePm:
    def __init__(self, db):
        self.db = db

    def acquire(self, profile_id: str) -> bool:
        profile = self.db.get_profile(profile_id)
        if profile and profile.state == ProfileState.FREE:
            self.db.set_profile_state(profile_id, ProfileState.IN_USE)
            return True
        return False

    def release(self, profile_id: str, **kwargs) -> None:
        self.db.set_profile_state(profile_id, ProfileState.FREE)


def _runner(tmp_path):
    db = _db(tmp_path)
    db.upsert_profiles([ProfileRecord(id="p1", name="Kênh DK",
                                      role=ProfileRole.OTHER)])
    cfg = AppConfig()
    return db, NurtureRunner(db, FakeGpm(), FakePm(db), cfg)


def test_channels_are_stored_and_counted_independently_of_workflow_items(tmp_path):
    db, _ = _runner(tmp_path)
    channel_id = db.upsert_nurture_channel(
        {"profile_id": "p1", "profile_name": "Kênh DK", "country": "DK",
         "topic": "kinh tế"})

    db.bump_nurture_counters(channel_id, videos=3, comments=1, sessions=1)
    db.bump_nurture_counters(channel_id, videos=2, comments=0, sessions=1)
    row = db.list_nurture_channels()[0]

    assert (row["videos_watched"], row["comments_posted"], row["sessions_done"]) == (5, 1, 2)
    assert db.list_items() == [], "nuôi kênh không được đẻ ra mục workflow nào"


def test_only_enabled_and_due_channels_are_picked_up(tmp_path):
    db, runner = _runner(tmp_path)
    ready = db.upsert_nurture_channel({"profile_id": "p1", "enabled": 1})
    db.upsert_nurture_channel({"profile_id": "p1", "enabled": 0})
    later = db.upsert_nurture_channel({"profile_id": "p1", "enabled": 1})
    db.update_nurture_channel(later, next_run_at=now() + 3600)

    due = [row["id"] for row in runner.due_channels()]
    assert due == [ready]


def test_a_channel_already_in_a_session_is_not_started_twice(tmp_path):
    db, runner = _runner(tmp_path)
    channel_id = db.upsert_nurture_channel({"profile_id": "p1", "enabled": 1})
    runner._active.add(channel_id)
    assert runner.due_channels() == []


def test_rest_between_sessions_is_random_inside_the_configured_window(tmp_path):
    db, runner = _runner(tmp_path)
    runner.cfg.nurture.rest_minutes = (45.0, 180.0)
    moments = []
    for _ in range(25):
        channel_id = db.upsert_nurture_channel({"profile_id": "p1"})
        moments.append(runner._reschedule(channel_id) - now())

    assert all(45 * 60 - 5 <= m <= 180 * 60 + 5 for m in moments)
    assert len(set(int(m) for m in moments)) > 15, "giờ hẹn lặp lại -> quá đều"


def test_a_failed_session_retries_much_sooner_than_a_normal_rest(tmp_path):
    db, runner = _runner(tmp_path)
    channel_id = db.upsert_nurture_channel({"profile_id": "p1"})
    delay = runner._reschedule(channel_id, error="GPM offline") - now()

    assert delay < 45 * 60
    assert db.list_nurture_channels()[0]["last_error"] == "GPM offline"


def test_a_busy_profile_is_never_closed_out_from_under_a_running_item(tmp_path):
    db, runner = _runner(tmp_path)
    profile = db.get_profile("p1")
    db.set_profile_state("p1", ProfileState.IN_USE)         # mục khác đang chạy
    runner.open_profiles.remember("p1", "http://127.0.0.1:9222")

    acquired, piggyback = runner._reserve(profile)
    assert not acquired and piggyback, "phải bám tab riêng, không được khoá profile"
    assert runner.open_profiles.held("p1")

    runner._release(profile, acquired=acquired, piggyback=bool(piggyback))
    assert runner.gpm.closed == [], "đã đóng trình duyệt của mục đang chạy!"
    assert not runner.open_profiles.held("p1")
    assert db.get_profile("p1").state == ProfileState.IN_USE  # trả nguyên trạng


def test_a_busy_profile_is_postponed_when_piggybacking_is_off(tmp_path):
    db, runner = _runner(tmp_path)
    runner.cfg.nurture.piggyback_when_busy = False
    db.set_profile_state("p1", ProfileState.IN_USE)

    try:
        runner._reserve(db.get_profile("p1"))
    except RuntimeError as exc:
        assert "đang bận" in str(exc)
        return
    raise AssertionError("profile đang bận mà vẫn chen vào")


def test_a_free_profile_is_locked_and_closed_normally(tmp_path):
    db, runner = _runner(tmp_path)
    acquired, piggyback = runner._reserve(db.get_profile("p1"))

    assert acquired and not piggyback
    assert db.get_profile("p1").state == ProfileState.IN_USE
    runner._release(db.get_profile("p1"), acquired=True, piggyback=False)
    assert runner.gpm.closed == ["p1"]
    assert db.get_profile("p1").state == ProfileState.FREE


def test_a_channel_pointing_at_a_missing_profile_fails_loudly(tmp_path):
    db, runner = _runner(tmp_path)
    assert runner._pick_profile("Kênh DK").id == "p1"
    assert runner._pick_profile("p1").id == "p1"
    assert runner._pick_profile("kênh không tồn tại") is None
    assert runner._pick_profile("") is None


def test_a_session_error_is_logged_and_rescheduled_without_killing_the_loop(tmp_path):
    db, runner = _runner(tmp_path)
    channel_id = db.upsert_nurture_channel(
        {"profile_id": "không-có", "profile_name": "mất rồi", "enabled": 1})

    result = asyncio.run(runner.run_session(db.list_nurture_channels()[0]))

    assert "error" in result
    assert runner._active == set(), "kênh lỗi vẫn bị coi là đang chạy -> kẹt vĩnh viễn"
    assert db.list_nurture_channels()[0]["next_run_at"] > now()
    assert db.list_nurture_log(channel_id)[0]["kind"] == "error"
