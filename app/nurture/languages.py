"""Nước được gán cho kênh -> ngôn ngữ đi tìm kiếm.

Gán kênh ở Đan Mạch thì phải gõ tiếng Đan Mạch vào ô tìm kiếm. Một kênh khai là
Đan Mạch nhưng suốt ngày tìm bằng tiếng Anh là mâu thuẫn ngay ở tín hiệu dễ thấy
nhất, nên bảng này là bắt buộc chứ không phải trang trí.

Bảng chỉ để GỢI Ý MẶC ĐỊNH. Kênh vẫn có ô "ngôn ngữ" riêng ghi đè được, vì
"kinh tế Hàn" nhưng khán giả Việt thì tìm bằng tiếng Việt mới đúng.
"""
from __future__ import annotations

# code: (tên nước tiếng Việt, tên ngôn ngữ để nhắc Groq, mã hl của YouTube)
COUNTRIES: dict[str, tuple[str, str, str]] = {
    "DK": ("Đan Mạch", "Danish (dansk)", "da"),
    "SE": ("Thụy Điển", "Swedish (svenska)", "sv"),
    "NO": ("Na Uy", "Norwegian (norsk)", "no"),
    "FI": ("Phần Lan", "Finnish (suomi)", "fi"),
    "DE": ("Đức", "German (Deutsch)", "de"),
    "NL": ("Hà Lan", "Dutch (Nederlands)", "nl"),
    "FR": ("Pháp", "French (français)", "fr"),
    "ES": ("Tây Ban Nha", "Spanish (español)", "es"),
    "IT": ("Ý", "Italian (italiano)", "it"),
    "PT": ("Bồ Đào Nha", "Portuguese (português)", "pt"),
    "BR": ("Brazil", "Brazilian Portuguese", "pt"),
    "PL": ("Ba Lan", "Polish (polski)", "pl"),
    "CZ": ("Séc", "Czech (čeština)", "cs"),
    "RO": ("Romania", "Romanian (română)", "ro"),
    "GR": ("Hy Lạp", "Greek (ελληνικά)", "el"),
    "TR": ("Thổ Nhĩ Kỳ", "Turkish (Türkçe)", "tr"),
    "RU": ("Nga", "Russian (русский)", "ru"),
    "UA": ("Ukraine", "Ukrainian (українська)", "uk"),
    "US": ("Mỹ", "English (US)", "en"),
    "GB": ("Anh", "English (UK)", "en"),
    "CA": ("Canada", "English (Canada)", "en"),
    "AU": ("Úc", "English (Australia)", "en"),
    "IE": ("Ireland", "English (Ireland)", "en"),
    "KR": ("Hàn Quốc", "Korean (한국어)", "ko"),
    "JP": ("Nhật Bản", "Japanese (日本語)", "ja"),
    "CN": ("Trung Quốc", "Simplified Chinese (简体中文)", "zh-Hans"),
    "TW": ("Đài Loan", "Traditional Chinese (繁體中文)", "zh-Hant"),
    "TH": ("Thái Lan", "Thai (ไทย)", "th"),
    "ID": ("Indonesia", "Indonesian (Bahasa Indonesia)", "id"),
    "MY": ("Malaysia", "Malay (Bahasa Melayu)", "ms"),
    "PH": ("Philippines", "Filipino/English", "en"),
    "IN": ("Ấn Độ", "Hindi (हिन्दी)", "hi"),
    "VN": ("Việt Nam", "Vietnamese (tiếng Việt)", "vi"),
    "MX": ("Mexico", "Mexican Spanish", "es"),
    "AR": ("Argentina", "Argentine Spanish", "es"),
    "SA": ("Ả Rập Xê Út", "Arabic (العربية)", "ar"),
    "IL": ("Israel", "Hebrew (עברית)", "he"),
    "ZA": ("Nam Phi", "English (South Africa)", "en"),
}

DEFAULT_COUNTRY = "US"


def country_items() -> list[tuple[str, str]]:
    """(mã, nhãn hiển thị) đã sắp theo tên nước — dùng đổ vào combobox."""
    rows = [(code, f"{name} ({code})") for code, (name, _, _) in COUNTRIES.items()]
    return sorted(rows, key=lambda r: r[1])


def language_of(country: str) -> str:
    """Tên ngôn ngữ để nhắc Groq (không phải mã ISO — model hiểu tên rõ hơn)."""
    entry = COUNTRIES.get(str(country or "").upper())
    return entry[1] if entry else COUNTRIES[DEFAULT_COUNTRY][1]


def hl_of(country: str) -> str:
    """Mã ``hl`` để YouTube trả giao diện/gợi ý đúng thứ tiếng."""
    entry = COUNTRIES.get(str(country or "").upper())
    return entry[2] if entry else "en"


def country_name(country: str) -> str:
    entry = COUNTRIES.get(str(country or "").upper())
    return entry[0] if entry else str(country or "?")


# Tên gọi khác mà người dùng hay gõ vào ô "ngôn ngữ tìm kiếm".
_ALIASES = {
    "vi": ("tiếng việt", "tieng viet", "vietnamese", "việt"),
    "ko": ("tiếng hàn", "tieng han", "korean", "hàn"),
    "ja": ("tiếng nhật", "tieng nhat", "japanese", "nhật"),
    "en": ("tiếng anh", "tieng anh", "english", "anh"),
    "da": ("tiếng đan mạch", "danish", "dansk", "đan mạch"),
    "zh-Hans": ("tiếng trung", "chinese", "trung"),
}


def hl_of_language(name: str) -> str:
    """Mã ``hl`` suy từ TÊN ngôn ngữ người dùng gõ tay — "" nếu không đoán được.

    Cần cho ô "Ngôn ngữ tìm kiếm" ghi đè: kênh gán Hàn Quốc nhưng khán giả Việt
    thì phải soi comment theo tiếng Việt, không phải theo nước của kênh. Đoán
    không ra thì trả "" để bên gọi BỎ QUA phép soi, chứ đừng soi nhầm chuẩn rồi
    vứt hết comment đúng.
    """
    text = str(name or "").strip().lower()
    if not text:
        return ""
    for entry_language, hl in ((v[1].lower(), v[2]) for v in COUNTRIES.values()):
        if entry_language == text or text in entry_language:
            return hl
    for hl, names in _ALIASES.items():
        if any(alias in text for alias in names):
            return hl
    return ""
