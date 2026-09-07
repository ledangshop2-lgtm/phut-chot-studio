"""Curated standard international voice catalog.

Each locale gets one female and one male Microsoft neural reference voice.
The build script resolves the current voice IDs dynamically, so the catalog
does not break when Microsoft adds or reorders voices.
"""

TEXTS = {
    "vi": "Khuya rồi, hãy nghỉ ngơi một chút nhé. Đừng lo lắng quá, mọi chuyện rồi sẽ ổn thôi.",
    "en": "It's getting late, so take a little rest. Don't worry too much; everything will be all right.",
    "zh_cn": "天色已经晚了，休息一下吧。别太担心，一切都会好起来的。",
    "zh_tw": "天色已經晚了，休息一下吧。別太擔心，一切都會好起來的。",
    "zh_hk": "夜喇，休息一陣啦。唔好太擔心，一切都會好起來嘅。",
    "ja": "もう遅いので、少し休んでください。あまり心配しないで、きっと大丈夫です。",
    "ko": "늦었으니 조금 쉬어요. 너무 걱정하지 마세요. 모든 일이 잘될 거예요.",
    "th": "ดึกแล้ว พักผ่อนสักหน่อยนะ อย่ากังวลมากเกินไป ทุกอย่างจะเรียบร้อยดี",
    "id": "Hari sudah larut, istirahatlah sebentar. Jangan terlalu khawatir, semuanya akan baik-baik saja.",
    "ms": "Hari sudah lewat malam, berehatlah sebentar. Jangan terlalu risau, semuanya akan baik-baik sahaja.",
    "km": "យប់ជ្រៅហើយ សូមសម្រាកបន្តិច។ កុំបារម្ភពេក អ្វីៗនឹងល្អប្រសើរ។",
    "lo": "ຄ່ຳແລ້ວ ພັກຜ່ອນໜ້ອຍໜຶ່ງເດີ. ຢ່າກັງວົນຫຼາຍ ທຸກຢ່າງຈະດີຂຶ້ນ.",
    "my": "ညနက်နေပြီ၊ ခဏနားလိုက်ပါ။ အရမ်းမစိုးရိမ်ပါနဲ့၊ အားလုံးအဆင်ပြေသွားမှာပါ။",
    "fr": "Il se fait tard, reposez-vous un peu. Ne vous inquiétez pas trop, tout ira bien.",
    "de": "Es ist schon spät, ruh dich ein wenig aus. Mach dir nicht zu viele Sorgen, alles wird gut.",
    "es": "Ya es tarde, descansa un poco. No te preocupes demasiado, todo estará bien.",
    "it": "Si è fatto tardi, riposati un po'. Non preoccuparti troppo, andrà tutto bene.",
    "pt": "Já está tarde, descanse um pouco. Não se preocupe tanto, vai ficar tudo bem.",
    "ru": "Уже поздно, немного отдохни. Не волнуйся слишком сильно, всё будет хорошо.",
    "uk": "Уже пізно, трохи відпочинь. Не хвилюйся надто сильно, усе буде добре.",
    "pl": "Jest już późno, odpocznij trochę. Nie martw się za bardzo, wszystko będzie dobrze.",
    "tr": "Geç oldu, biraz dinlen. Fazla endişelenme, her şey yoluna girecek.",
    "nl": "Het is al laat, rust even uit. Maak je niet te veel zorgen, alles komt goed.",
    "sv": "Det är sent, vila en stund. Oroa dig inte för mycket, allt kommer att bli bra.",
    "nb": "Det er sent, hvil deg litt. Ikke bekymre deg for mye, alt kommer til å ordne seg.",
    "da": "Det er sent, hvil dig lidt. Du skal ikke bekymre dig for meget, alt skal nok gå.",
    "fi": "On jo myöhä, lepää vähän. Älä huolehdi liikaa, kaikki järjestyy kyllä.",
    "cs": "Už je pozdě, trochu si odpočiň. Nedělej si příliš starosti, všechno bude v pořádku.",
    "el": "Είναι αργά, ξεκουράσου λίγο. Μην ανησυχείς πολύ, όλα θα πάνε καλά.",
    "he": "כבר מאוחר, כדאי לנוח קצת. אל תדאגו יותר מדי, הכול יהיה בסדר.",
    "ar": "لقد تأخر الوقت، خذ قسطًا من الراحة. لا تقلق كثيرًا، فكل شيء سيكون على ما يرام.",
    "ur": "رات کافی ہو گئی ہے، تھوڑا آرام کر لیں۔ زیادہ فکر نہ کریں، سب ٹھیک ہو جائے گا۔",
    "bn": "অনেক রাত হয়েছে, একটু বিশ্রাম নিন। বেশি চিন্তা করবেন না, সব ঠিক হয়ে যাবে।",
    "ne": "रात धेरै भइसक्यो, अलिकति आराम गर्नुहोस्। धेरै चिन्ता नगर्नुहोस्, सबै ठीक हुनेछ।",
    "si": "දැන් රෑ වෙලා, ටිකක් විවේක ගන්න. වැඩිය කනගාටු වෙන්න එපා, හැම දෙයක්ම හොඳ වේවි.",
    "fa": "دیر وقت شده است، کمی استراحت کن. زیاد نگران نباش، همه چیز درست می‌شود.",
    "sw": "Kumekuwa usiku, pumzika kidogo. Usijali sana, kila kitu kitakuwa sawa.",
    "ro": "Este târziu, odihnește-te puțin. Nu-ți face prea multe griji, totul va fi bine.",
    "hu": "Késő van, pihenj egy kicsit. Ne aggódj túl sokat, minden rendben lesz.",
    "bg": "Вече е късно, почини си малко. Не се тревожи прекалено, всичко ще бъде наред.",
    "hr": "Kasno je, malo se odmori. Ne brini previše, sve će biti u redu.",
    "sr": "Касно је, одмори се мало. Не брини превише, све ће бити у реду.",
    "sk": "Je už neskoro, trochu si oddýchni. Nerob si priveľké starosti, všetko bude v poriadku.",
    "sl": "Pozno je, malo se spočij. Ne skrbi preveč, vse bo v redu.",
    "lt": "Jau vėlu, šiek tiek pailsėk. Per daug nesijaudink, viskas bus gerai.",
    "lv": "Ir jau vēls, mazliet atpūties. Pārāk neuztraucies, viss būs labi.",
    "et": "On juba hilja, puhka natuke. Ära muretse liiga palju, kõik saab korda.",
    "is": "Það er orðið seint, hvíldu þig aðeins. Ekki hafa of miklar áhyggjur, allt verður í lagi.",
}


COUNTRIES = [
    # Đông Nam Á
    ("Việt Nam", "vi-VN", "vi", "Đông Nam Á"),
    ("Thái Lan", "th-TH", "th", "Đông Nam Á"),
    ("Indonesia", "id-ID", "id", "Đông Nam Á"),
    ("Malaysia", "ms-MY", "ms", "Đông Nam Á"),
    ("Philippines", "en-PH", "en", "Đông Nam Á"),
    ("Singapore", "en-SG", "en", "Đông Nam Á"),
    ("Campuchia", "km-KH", "km", "Đông Nam Á"),
    ("Lào", "lo-LA", "lo", "Đông Nam Á"),
    ("Myanmar", "my-MM", "my", "Đông Nam Á"),
    # Đông Á
    ("Trung Quốc", "zh-CN", "zh_cn", "Đông Á"),
    ("Đài Loan", "zh-TW", "zh_tw", "Đông Á"),
    ("Hồng Kông", "zh-HK", "zh_hk", "Đông Á"),
    ("Nhật Bản", "ja-JP", "ja", "Đông Á"),
    ("Hàn Quốc", "ko-KR", "ko", "Đông Á"),
    # Nam Á
    ("Ấn Độ", "en-IN", "en", "Nam Á"),
    ("Pakistan", "ur-PK", "ur", "Nam Á"),
    ("Bangladesh", "bn-BD", "bn", "Nam Á"),
    ("Nepal", "ne-NP", "ne", "Nam Á"),
    ("Sri Lanka", "si-LK", "si", "Nam Á"),
    # Châu Đại Dương
    ("Úc", "en-AU", "en", "Châu Đại Dương"),
    ("New Zealand", "en-NZ", "en", "Châu Đại Dương"),
    # Bắc Mỹ
    ("Mỹ", "en-US", "en", "Bắc Mỹ"),
    ("Canada", "en-CA", "en", "Bắc Mỹ"),
    # Tây và Bắc Âu
    ("Anh", "en-GB", "en", "Châu Âu"),
    ("Ireland", "en-IE", "en", "Châu Âu"),
    ("Pháp", "fr-FR", "fr", "Châu Âu"),
    ("Đức", "de-DE", "de", "Châu Âu"),
    ("Áo", "de-AT", "de", "Châu Âu"),
    ("Thụy Sĩ", "de-CH", "de", "Châu Âu"),
    ("Tây Ban Nha", "es-ES", "es", "Châu Âu"),
    ("Ý", "it-IT", "it", "Châu Âu"),
    ("Bồ Đào Nha", "pt-PT", "pt", "Châu Âu"),
    ("Hà Lan", "nl-NL", "nl", "Châu Âu"),
    ("Bỉ", "nl-BE", "nl", "Châu Âu"),
    ("Thụy Điển", "sv-SE", "sv", "Châu Âu"),
    ("Na Uy", "nb-NO", "nb", "Châu Âu"),
    ("Đan Mạch", "da-DK", "da", "Châu Âu"),
    ("Phần Lan", "fi-FI", "fi", "Châu Âu"),
    ("Iceland", "is-IS", "is", "Châu Âu"),
    # Trung và Đông Âu
    ("Nga", "ru-RU", "ru", "Châu Âu"),
    ("Ukraine", "uk-UA", "uk", "Châu Âu"),
    ("Ba Lan", "pl-PL", "pl", "Châu Âu"),
    ("Séc", "cs-CZ", "cs", "Châu Âu"),
    ("Hy Lạp", "el-GR", "el", "Châu Âu"),
    ("Romania", "ro-RO", "ro", "Châu Âu"),
    ("Hungary", "hu-HU", "hu", "Châu Âu"),
    ("Bulgaria", "bg-BG", "bg", "Châu Âu"),
    ("Croatia", "hr-HR", "hr", "Châu Âu"),
    ("Serbia", "sr-RS", "sr", "Châu Âu"),
    ("Slovakia", "sk-SK", "sk", "Châu Âu"),
    ("Slovenia", "sl-SI", "sl", "Châu Âu"),
    ("Litva", "lt-LT", "lt", "Châu Âu"),
    ("Latvia", "lv-LV", "lv", "Châu Âu"),
    ("Estonia", "et-EE", "et", "Châu Âu"),
    ("Thổ Nhĩ Kỳ", "tr-TR", "tr", "Châu Âu / Tây Á"),
    # Mỹ Latinh
    ("Mexico", "es-MX", "es", "Mỹ Latinh"),
    ("Brazil", "pt-BR", "pt", "Mỹ Latinh"),
    ("Argentina", "es-AR", "es", "Mỹ Latinh"),
    ("Colombia", "es-CO", "es", "Mỹ Latinh"),
    ("Chile", "es-CL", "es", "Mỹ Latinh"),
    # Trung Đông
    ("Israel", "he-IL", "he", "Trung Đông"),
    ("Ả Rập Xê Út", "ar-SA", "ar", "Trung Đông"),
    ("UAE", "ar-AE", "ar", "Trung Đông"),
    ("Ai Cập", "ar-EG", "ar", "Trung Đông / Châu Phi"),
    ("Iran", "fa-IR", "fa", "Trung Đông"),
    # Châu Phi
    ("Nam Phi", "en-ZA", "en", "Châu Phi"),
    ("Nigeria", "en-NG", "en", "Châu Phi"),
    ("Kenya", "sw-KE", "sw", "Châu Phi"),
    ("Tanzania", "sw-TZ", "sw", "Châu Phi"),
]


def catalog():
    return [
        {"country": country, "locale": locale, "text": TEXTS[text_key], "region": region}
        for country, locale, text_key, region in COUNTRIES
    ]
