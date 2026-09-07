"""Headless batch TTS + SRT for external callers (e.g. the PHUT CHOT pipeline).

Reads a JSON spec, loads OmniVoice once, and for each item: resolves a voice
(auto = ngôn ngữ do caller/Gemini xác nhận -> favourite/library voice, or a fixed voice
id), synthesises speech, encodes an MP3, then transcribes it to an SRT with Groq
Whisper. It reuses the app's own engine/groq_srt/gemini_language/manifest so
behaviour matches the desktop "Nhân bản giọng hàng loạt + SRT" feature.

Language detection is never guessed locally. A caller may supply ``_lang`` for
each item (PHÚT CHÓT obtains it through its GPT browser node); otherwise auto
items go through one batched Gemini request for compatibility with VOICE itself.

Usage:
    python voice_cli.py <spec.json>
    python voice_cli.py --self-check <spec.json>   # validate + resolve, no GPU

Progress is streamed to stdout as lines prefixed with "@@PROGRESS " (JSON); the
final line is "@@RESULT " (JSON). All human/log text goes to stderr so stdout
stays machine-readable.

Spec (all params optional except items):
{
  "model": "k2-fsa/OmniVoice", "device": "cuda:0", "dtype": "float16",
  "dry_run": false, "gemini_key": "", "settings_path": "",
  "params": {"num_step":32,"guidance_scale":2.0,"speed":1.0,
             "output_gain":0.5,"normalize_text":false,"duration":null},
  "srt": {"enabled":true,"groq_keys":"","model_id":"whisper-large-v3-turbo",
          "words_per_cue":1,"max_workers":4},
  "items": [{"id":"000001","text":"...","voice":"auto",
             "out_mp3":"...\\voice.mp3","out_srt":"...\\voice.srt"}]
}
"""
from __future__ import annotations

import json
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
VOICES_DIR = APP_DIR / "voices"
ACTIVE_MANIFEST = VOICES_DIR / "voices.json"
FAVORITES_FILE = APP_DIR / "favorites.json"
SETTINGS_FILE = APP_DIR / "settings.ini"

_LANG_ALIAS = {"fil": "tl", "nb": "no", "cmn": "zh"}
GEMINI_MIN_CONFIDENCE = 0.85  # dưới mức này thì bắt buộc chỉ định 'voice'


def emit(kind: str, payload: dict) -> None:
    """Machine-readable line on stdout; flushed so callers stream it live."""
    sys.stdout.write(f"@@{kind} " + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def note(message: str) -> None:
    sys.stderr.write(message + "\n")
    sys.stderr.flush()


# -- voice library + selection (mirrors app.py) ----------------------------
def load_voices() -> list[dict]:
    if not ACTIVE_MANIFEST.is_file():
        return []
    data = json.loads(ACTIVE_MANIFEST.read_text(encoding="utf-8"))
    return data if isinstance(data, list) else list(data.get("voices", []))


def load_favorites() -> list[str]:
    if not FAVORITES_FILE.is_file():
        return []
    try:
        data = json.loads(FAVORITES_FILE.read_text(encoding="utf-8"))
        return [str(x) for x in data] if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def voice_language(voice: dict) -> str:
    lang = str(voice.get("lang") or "").lower().strip()
    if not lang:
        lang = str(voice.get("locale") or "").split("-")[0].lower()
    return _LANG_ALIAS.get(lang, lang)


def voice_locale(voice: dict) -> str:
    return str(voice.get("locale") or "").strip().replace("_", "-").lower()


def default_voice_for_language(voices, favorites, language, locale=""):
    """Ưu tiên yêu thích đúng locale → yêu thích cùng ngôn ngữ → thư viện."""
    language = str(language or "").lower()
    locale = str(locale or "").strip().replace("_", "-").lower()
    by_id = {v.get("id"): v for v in voices}
    fav_voices = [by_id[f] for f in favorites if by_id.get(f)]

    def pick(pool, exact_locale):
        for voice in pool:
            if voice_language(voice) != language:
                continue
            if exact_locale and voice_locale(voice) != locale:
                continue
            return voice
        return None

    for pool, is_fav in ((fav_voices, True), (voices, False)):
        if locale:
            found = pick(pool, True)
            if found:
                return found, is_fav
        found = pick(pool, False)
        if found:
            return found, is_fav
    return None, False


def is_auto_voice(item) -> bool:
    requested = str(item.get("voice") or "auto").strip()
    return not requested or requested.lower() == "auto"


def gemini_key_from_settings() -> str:
    try:
        from PySide6.QtCore import QSettings
        settings = QSettings(str(SETTINGS_FILE), QSettings.Format.IniFormat)
        stored = (
            settings.value("batch_tts/gemini_api_key", "")
            or settings.value("batch/gemini_api_key", "")
        )
        if not stored:
            return ""
        from secure_store import unprotect_secret
        return unprotect_secret(str(stored))
    except Exception as exc:  # noqa: BLE001
        note(f"(không đọc được Gemini key từ settings VOICE: {exc})")
        return ""


def prefill_languages(items, api_key: str = "") -> None:
    """Xác nhận ngôn ngữ của mọi mục 'auto' bằng MỘT request Gemini.

    Kết quả gắn vào từng item dưới khoá ``_lang`` (hoặc ``_lang_error``); không
    có suy đoán cục bộ nào — thiếu key hoặc lỗi API thì mục đó phải chỉ định
    'voice' cụ thể.
    """
    pending = [
        (index, item) for index, item in enumerate(items or [], 1)
        if (is_auto_voice(item) and str(item.get("text") or "").strip()
            and not item.get("_lang") and not item.get("_lang_error"))
    ]
    if not pending:
        return
    key = str(api_key or "").strip() or gemini_key_from_settings()
    if not key:
        for _, item in pending:
            item["_lang_error"] = (
                "Thiếu Gemini API key để nhận diện ngôn ngữ "
                "(đặt 'gemini_key' trong spec hoặc key trong Cài đặt của app)."
            )
        return
    from gemini_language import analyze_languages

    note(f"Gemini đang xác nhận ngôn ngữ cho {len(pending)} mục…")
    try:
        results = analyze_languages(
            key, [{"row_id": index, "text": item["text"]} for index, item in pending]
        )
    except Exception as exc:  # noqa: BLE001
        for _, item in pending:
            item["_lang_error"] = f"Gemini nhận diện ngôn ngữ thất bại: {exc}"
        note(f"⚠ {exc}")
        return
    by_id = {int(r["row_id"]): r for r in results}
    for index, item in pending:
        result = by_id.get(index)
        if not result:
            item["_lang_error"] = "Gemini không trả kết quả cho mục này"
        elif result["mixed"]:
            item["_lang_error"] = "Gemini: văn bản gồm nhiều ngôn ngữ — hãy chỉ định 'voice'"
        elif float(result["confidence"]) < GEMINI_MIN_CONFIDENCE:
            item["_lang_error"] = (
                f"Gemini không chắc ngôn ngữ ({result['name']} "
                f"{float(result['confidence']):.0%}) — hãy chỉ định 'voice'"
            )
        else:
            item["_lang"] = result


def resolve_voice(item, voices, favorites):
    """Return (voice, detected_lang, is_favorite). Raises on no match."""
    by_id = {v.get("id"): v for v in voices}
    requested = str(item.get("voice") or "auto").strip()
    if not is_auto_voice(item):
        voice = by_id.get(requested)
        if not voice:
            raise ValueError(f"Không tìm thấy giọng id='{requested}' trong thư viện")
        return voice, voice_language(voice), False
    # auto: ngôn ngữ do caller hoặc Gemini xác nhận ở prefill_languages()
    detected = item.get("_lang")
    if not detected:
        raise ValueError(
            item.get("_lang_error")
            or "Chưa nhận diện được ngôn ngữ để tự chọn giọng (đặt 'voice' cụ thể)."
        )
    source = str(detected.get("source") or "Gemini")
    if bool(detected.get("mixed")):
        raise ValueError(
            f"{source}: văn bản gồm nhiều ngôn ngữ — hãy chỉ định 'voice'")
    try:
        confidence = float(detected.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    if confidence < GEMINI_MIN_CONFIDENCE:
        raise ValueError(
            f"{source} không chắc ngôn ngữ ({detected.get('name') or '?'} "
            f"{confidence:.0%}) — hãy chỉ định 'voice'")
    lang = _LANG_ALIAS.get(detected["lang"], detected["lang"])
    voice, is_fav = default_voice_for_language(
        voices, favorites, lang, detected.get("locale", "")
    )
    if not voice:
        raise ValueError(f"Không có giọng nào cho ngôn ngữ '{detected['name']}' — chọn giọng tay.")
    return voice, lang, is_fav


def build_params(base, text, voice):
    params = {**base, "mode": "clone", "text": text}
    pt_name = voice.get("pt")
    pt_path = VOICES_DIR / (pt_name or "")
    if pt_name and pt_path.is_file():
        params["prompt_path"] = str(pt_path)
    else:
        wav_path = VOICES_DIR / voice.get("wav", "")
        if not wav_path.is_file():
            raise ValueError(f"Giọng '{voice.get('id')}' thiếu file .pt/.wav")
        params["ref_audio"] = str(wav_path)
        params["ref_text"] = voice.get("text", "")
    return params


# -- Groq key discovery -----------------------------------------------------
def groq_keys_from_settings() -> str:
    try:
        from PySide6.QtCore import QSettings
        settings = QSettings(str(SETTINGS_FILE), QSettings.Format.IniFormat)
        stored = settings.value("batch_tts/groq_api_keys", "")
        if not stored:
            return ""
        from secure_store import unprotect_secret
        return unprotect_secret(str(stored))
    except Exception as exc:  # noqa: BLE001
        note(f"(không đọc được Groq key từ settings VOICE: {exc})")
        return ""


# -- dry run (no GPU): write placeholder files so callers can test routing --
def dry_run(spec, voices, favorites):
    results = []
    ok = fail = 0
    for index, item in enumerate(spec.get("items") or [], 1):
        entry = {"id": item.get("id") or f"{index:06d}"}
        try:
            voice, lang, is_fav = resolve_voice(item, voices, favorites)
            out_mp3 = Path(item["out_mp3"]); out_srt = Path(item["out_srt"])
            out_mp3.parent.mkdir(parents=True, exist_ok=True)
            out_srt.parent.mkdir(parents=True, exist_ok=True)
            out_mp3.write_bytes(b"DRYRUN_MP3\n")
            out_srt.write_text("1\n00:00:00,000 --> 00:00:01,000\n(dry run)\n",
                               encoding="utf-8-sig")
            entry.update({"ok": True, "voice_id": voice.get("id"),
                          "voice_name": voice.get("name") or voice.get("id"),
                          "lang": lang, "favorite": is_fav,
                          "mp3": str(out_mp3), "srt": str(out_srt)})
            ok += 1
        except Exception as exc:  # noqa: BLE001
            entry.update({"ok": False, "error": str(exc)})
            fail += 1
        emit("PROGRESS", {"stage": "dry", "index": index, **entry})
        results.append(entry)
    return {"ok": ok, "failed": fail, "items": results, "dry_run": True}


# -- real run ---------------------------------------------------------------
def run(spec, voices, favorites):
    from PySide6.QtCore import QCoreApplication
    _app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    from engine import Engine

    engine = Engine()
    load_error = {}
    engine.failed.connect(lambda msg: load_error.setdefault("msg", msg))
    engine.status.connect(lambda msg: note("· " + msg))
    engine.log.connect(lambda msg: note("  " + msg))

    model = spec.get("model") or "k2-fsa/OmniVoice"
    device = spec.get("device") or "cuda:0"
    dtype = spec.get("dtype") or "float16"
    note(f"Đang tải model {model} ({device}, {dtype})…")
    engine.load(model, device, dtype)
    if engine.model is None:
        raise RuntimeError(load_error.get("msg") or "Không tải được model OmniVoice")

    base = dict(spec.get("params") or {})
    # normalize_text/duration only forwarded when truthy (engine tolerates absence)
    if not base.get("duration"):
        base.pop("duration", None)

    items = spec.get("items") or []
    results = []
    ok = fail = 0
    for index, item in enumerate(items, 1):
        entry = {"id": item.get("id") or f"{index:06d}"}
        try:
            text = str(item.get("text") or "").strip()
            if not text:
                raise ValueError("Mục không có văn bản")
            voice, lang, is_fav = resolve_voice(item, voices, favorites)
            params = build_params(base, text, voice)
            out_mp3 = Path(item["out_mp3"])
            out_mp3.parent.mkdir(parents=True, exist_ok=True)

            def on_chunk(info, idx=index, vid=voice.get("id")):
                emit("PROGRESS", {"stage": "tts", "index": idx, "voice_id": vid,
                                  "current": info.get("current", 0),
                                  "total": info.get("total", 1),
                                  "message": info.get("message", "")})

            result = engine._synthesize(params, progress_callback=on_chunk,
                                        label_prefix=f"[{index}/{len(items)}] ")
            engine._export_mp3_file(str(out_mp3), result["audio"], result["sr"])
            entry.update({"ok": True, "voice_id": voice.get("id"),
                          "voice_name": voice.get("name") or voice.get("id"),
                          "lang": lang, "favorite": is_fav,
                          "mp3": str(out_mp3), "out_srt": item.get("out_srt"),
                          "seconds": round(result["seconds"], 3),
                          "text": text})
            ok += 1
            emit("PROGRESS", {"stage": "tts_done", "index": index,
                              "voice_id": voice.get("id"),
                              "seconds": round(result["seconds"], 3)})
        except Exception as exc:  # noqa: BLE001
            entry.update({"ok": False, "error": str(exc)})
            fail += 1
            emit("PROGRESS", {"stage": "error", "index": index, "error": str(exc)})
        results.append(entry)

    # SRT stage (multi-threaded, one flaky item does not stop the rest)
    srt_cfg = spec.get("srt") or {}
    made = [r for r in results if r.get("ok") and r.get("out_srt")]
    if srt_cfg.get("enabled", True) and made:
        _run_srt(made, srt_cfg)
    for r in results:
        r.pop("out_srt", None)

    return {"ok": ok, "failed": fail, "items": results, "dry_run": False}


def _run_srt(made, srt_cfg):
    from groq_srt import parse_api_keys, process_audio_to_srt, RateLimitedKeyPool
    keys_text = str(srt_cfg.get("groq_keys") or "").strip() or groq_keys_from_settings()
    keys = parse_api_keys(keys_text)
    if not keys:
        note("⚠ Không có Groq API key → bỏ qua tạo SRT.")
        for r in made:
            r["srt_error"] = "Thiếu Groq API key"
        return
    pool = RateLimitedKeyPool(keys)
    model_id = srt_cfg.get("model_id") or "whisper-large-v3-turbo"
    words = max(1, int(srt_cfg.get("words_per_cue", 1)))
    workers = max(1, int(srt_cfg.get("max_workers", 4)))

    def one(entry):
        try:
            emit("PROGRESS", {"stage": "srt", "index": entry.get("id"),
                              "message": "Đang tạo SRT"})
            out = process_audio_to_srt(entry["mp3"], entry["out_srt"], pool,
                                       model_id=model_id, words_per_cue=words,
                                       log=lambda m: note("  srt: " + m))
            entry["srt"] = out["srt_path"]
            entry["cues"] = out["cue_count"]
            emit("PROGRESS", {"stage": "srt_done", "index": entry.get("id"),
                              "cues": out["cue_count"]})
        except Exception as exc:  # noqa: BLE001
            entry["srt_error"] = str(exc)
            emit("PROGRESS", {"stage": "srt_error", "index": entry.get("id"),
                              "error": str(exc)})

    with ThreadPoolExecutor(max_workers=workers) as pool_ex:
        list(pool_ex.map(one, made))


def main() -> int:
    args = [a for a in sys.argv[1:]]
    self_check = "--self-check" in args
    args = [a for a in args if not a.startswith("--")]
    if not args:
        note("Thiếu đường dẫn spec.json"); return 2
    spec = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    # Người gọi có quyền chỉ tới một settings.ini khác (Cài đặt → Khoá API →
    # "settings.ini của VOICE"). Nhận đường dẫn thay vì nhận khoá trần: spec
    # được ghi ra thư mục kết quả, và thư mục kết quả bị đem đi copy/nén.
    override = str(spec.get("settings_path") or "").strip()
    if override:
        global SETTINGS_FILE
        SETTINGS_FILE = Path(override)
    voices = load_voices()
    favorites = load_favorites()
    try:
        prefill_languages(spec.get("items") or [], str(spec.get("gemini_key") or ""))
        if self_check:
            resolved = []
            for index, item in enumerate(spec.get("items") or [], 1):
                try:
                    voice, lang, is_fav = resolve_voice(item, voices, favorites)
                    resolved.append({"id": item.get("id") or index, "ok": True,
                                     "voice_id": voice.get("id"), "lang": lang,
                                     "favorite": is_fav})
                except Exception as exc:  # noqa: BLE001
                    resolved.append({"id": item.get("id") or index, "ok": False,
                                     "error": str(exc)})
            emit("RESULT", {"self_check": True, "voices": len(voices),
                            "favorites": favorites, "items": resolved})
            return 0
        if spec.get("dry_run"):
            emit("RESULT", dry_run(spec, voices, favorites))
            return 0
        emit("RESULT", run(spec, voices, favorites))
        return 0
    except Exception as exc:  # noqa: BLE001
        note(traceback.format_exc())
        emit("RESULT", {"ok": 0, "failed": len(spec.get("items") or []),
                        "fatal": str(exc), "items": []})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
