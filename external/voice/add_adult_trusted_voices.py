"""Add vetted adult, gentle and trustworthy local voices to the main library."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import soundfile as sf


PROJECT_DIR = Path(__file__).resolve().parent
VOICES_DIR = PROJECT_DIR / "voices"
ACTIVE_MANIFEST = VOICES_DIR / "voices.json"
EXTRA_MANIFEST = VOICES_DIR / "adult_trusted_voices.json"
SAMPLE_RATE = 24000
TARGET_RMS_DBFS = -22.0
PEAK_CEILING_DBFS = -7.0

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def voice_specs() -> list[dict]:
    common = {
        "age_style": "adult/middle-aged",
        "delivery_style": "gentle, trustworthy",
        "commercial_use": True,
        "local_only": True,
    }
    specs = [
        {
            "id": "extra_en_gb_emma",
            "name": "Emma – Nữ Anh trưởng thành, uy tín",
            "desc": "en-GB · nữ trưởng thành · ấm · rõ ràng · nhẹ nhàng · local",
            "country": "Vương quốc Anh", "region": "Châu Âu", "locale": "en-GB",
            "gender": "female", "lang": "en", "wav": "extra_en_bf_emma.wav",
            "pt": "extra_en_bf_emma.pt",
            "text": "Good evening. I have reviewed the details carefully, and I will explain the next steps in a clear and reassuring way.",
            "provider": "Kokoro-82M local", "provider_voice": "bf_emma",
            "source_url": "https://huggingface.co/hexgrad/Kokoro-82M",
            "license": "Apache-2.0", "accent_style": "British English",
        },
        {
            "id": "extra_en_gb_george",
            "name": "George – Nam Anh trung tuổi, điềm đạm",
            "desc": "en-GB · nam trung tuổi · trầm vừa · chuyên nghiệp · nhẹ nhàng · local",
            "country": "Vương quốc Anh", "region": "Châu Âu", "locale": "en-GB",
            "gender": "male", "lang": "en", "wav": "extra_en_bm_george.wav",
            "pt": "extra_en_bm_george.pt",
            "text": "Good evening. I have reviewed the details carefully, and I will explain the next steps in a calm, reliable, and professional manner.",
            "provider": "Kokoro-82M local", "provider_voice": "bm_george",
            "source_url": "https://huggingface.co/hexgrad/Kokoro-82M",
            "license": "Apache-2.0", "accent_style": "British English",
        },
        {
            "id": "extra_en_us_nova",
            "name": "Nova – Nữ Mỹ trưởng thành, chuyên nghiệp",
            "desc": "en-US · nữ trưởng thành · êm · tự nhiên · đáng tin cậy · local",
            "country": "Hoa Kỳ", "region": "Bắc Mỹ", "locale": "en-US",
            "gender": "female", "lang": "en", "wav": "extra_en_af_nova.wav",
            "pt": "extra_en_af_nova.pt",
            "text": "Thank you for your patience. Everything has been checked carefully, and I will guide you through each step with confidence.",
            "provider": "Kokoro-82M local", "provider_voice": "af_nova",
            "source_url": "https://huggingface.co/hexgrad/Kokoro-82M",
            "license": "Apache-2.0", "accent_style": "American English",
        },
        {
            "id": "han_nu_tram",
            "name": "Hàn Quốc – Nữ trưởng thành trầm ấm",
            "desc": "ko-KR · nữ trưởng thành · trầm ấm · điềm tĩnh · uy tín · local",
            "country": "Hàn Quốc", "region": "Đông Á", "locale": "ko-KR",
            "gender": "female", "lang": "ko", "wav": "han_nu_tram.wav",
            "pt": "han_nu_tram.pt", "text": "늦었어요, 이제 좀 쉬어요. 너무 걱정하지 말아요, 다 잘 될 거예요.",
            "provider": "OmniVoice local voice design", "provider_voice": "female, low pitch, korean accent",
            "source_url": "https://huggingface.co/k2-fsa/OmniVoice", "license": "Apache-2.0",
            "accent_style": "standard Korean",
        },
        {
            "id": "han_nam_tram",
            "name": "Hàn Quốc – Nam trung tuổi trầm",
            "desc": "ko-KR · nam trung tuổi · trầm · chững chạc · nhẹ nhàng · local",
            "country": "Hàn Quốc", "region": "Đông Á", "locale": "ko-KR",
            "gender": "male", "lang": "ko", "wav": "han_nam_tram.wav",
            "pt": "han_nam_tram.pt", "text": "늦었어요, 이제 좀 쉬어요. 너무 걱정하지 말아요, 다 잘 될 거예요.",
            "provider": "OmniVoice local voice design", "provider_voice": "male, low pitch, korean accent",
            "source_url": "https://huggingface.co/k2-fsa/OmniVoice", "license": "Apache-2.0",
            "accent_style": "standard Korean",
        },
        {
            "id": "han_nam_trung",
            "name": "Hàn Quốc – Nam trưởng thành trung tính",
            "desc": "ko-KR · nam trưởng thành · trung tính · rõ ràng · đáng tin cậy · local",
            "country": "Hàn Quốc", "region": "Đông Á", "locale": "ko-KR",
            "gender": "male", "lang": "ko", "wav": "han_nam_trung.wav",
            "pt": "han_nam_trung.pt", "text": "늦었어요, 이제 좀 쉬어요. 너무 걱정하지 말아요, 다 잘 될 거예요.",
            "provider": "OmniVoice local voice design", "provider_voice": "male, moderate pitch, korean accent",
            "source_url": "https://huggingface.co/k2-fsa/OmniVoice", "license": "Apache-2.0",
            "accent_style": "standard Korean",
        },
        {
            "id": "nhat_nam_tram",
            "name": "Nhật Bản – Nam trung tuổi trầm",
            "desc": "ja-JP · nam trung tuổi · trầm · điềm đạm · uy tín · local",
            "country": "Nhật Bản", "region": "Đông Á", "locale": "ja-JP",
            "gender": "male", "lang": "ja", "wav": "nhat_nam_tram.wav",
            "pt": "nhat_nam_tram.pt", "text": "もう遅いから、少し休んでね。あまり心配しないで、きっと大丈夫だから。",
            "provider": "OmniVoice local voice design", "provider_voice": "male, low pitch, japanese accent",
            "source_url": "https://huggingface.co/k2-fsa/OmniVoice", "license": "Apache-2.0",
            "accent_style": "standard Japanese",
        },
        {
            "id": "nhat_nam_trung",
            "name": "Nhật Bản – Nam trưởng thành trung tính",
            "desc": "ja-JP · nam trưởng thành · trung tính · rõ ràng · chuyên nghiệp · local",
            "country": "Nhật Bản", "region": "Đông Á", "locale": "ja-JP",
            "gender": "male", "lang": "ja", "wav": "nhat_nam_trung.wav",
            "pt": "nhat_nam_trung.pt", "text": "もう遅いから、少し休んでね。あまり心配しないで、きっと大丈夫だから。",
            "provider": "OmniVoice local voice design", "provider_voice": "male, moderate pitch, japanese accent",
            "source_url": "https://huggingface.co/k2-fsa/OmniVoice", "license": "Apache-2.0",
            "accent_style": "standard Japanese",
        },
        {
            "id": "viet_tn_nu_bac_ly",
            "name": "Việt Nam – Nữ trung tuổi miền Bắc (Lý)",
            "desc": "vi-VN · nữ trung tuổi · miền Bắc · ấm · tự nhiên · nhẹ nhàng · local",
            "country": "Việt Nam", "region": "Đông Nam Á", "locale": "vi-VN",
            "gender": "female", "lang": "vi", "wav": "viet_tn_nu_bac_ly.wav",
            "pt": "viet_tn_nu_bac_ly.pt", "text": "Chúng ta có thể áp dụng logic tương tự với người khác.",
            "provider": "VieNeu-TTS Northern Vietnamese reference", "provider_voice": "Lý",
            "source_url": "https://github.com/pnnbao97/VieNeu-TTS", "license": "CC BY-NC 4.0",
            "commercial_use": False, "accent_style": "Northern Vietnamese",
        },
        {
            "id": "viet_nu_trung",
            "name": "Việt Nam – Nữ trung tuổi phổ thông",
            "desc": "vi-VN · nữ trung tuổi · giọng phổ thông · êm · uy tín · local",
            "country": "Việt Nam", "region": "Đông Nam Á", "locale": "vi-VN",
            "gender": "female", "lang": "vi", "wav": "viet_nu_trung.wav",
            "pt": "viet_nu_trung.pt", "text": "Khuya rồi, nghỉ ngơi chút đi nhé. Đừng lo lắng nhiều, mọi chuyện rồi sẽ ổn thôi.",
            "provider": "OmniVoice local voice design", "provider_voice": "female, middle-aged, moderate pitch",
            "source_url": "https://huggingface.co/k2-fsa/OmniVoice", "license": "Apache-2.0",
            "accent_style": "standard Vietnamese",
        },
        {
            "id": "viet_nam_trung",
            "name": "Việt Nam – Nam trung tuổi trầm ấm",
            "desc": "vi-VN · nam trung tuổi · trầm ấm · chững chạc · nhẹ nhàng · local",
            "country": "Việt Nam", "region": "Đông Nam Á", "locale": "vi-VN",
            "gender": "male", "lang": "vi", "wav": "viet_nam_trung.wav",
            "pt": "viet_nam_trung.pt", "text": "Khuya rồi, nghỉ ngơi chút đi nhé. Đừng lo lắng nhiều, mọi chuyện rồi sẽ ổn thôi.",
            "provider": "OmniVoice local voice design", "provider_voice": "male, middle-aged, very low pitch",
            "source_url": "https://huggingface.co/k2-fsa/OmniVoice", "license": "Apache-2.0",
            "accent_style": "standard Vietnamese",
        },
    ]
    return [{**common, **spec} for spec in specs]


def normalize_reference(path: Path) -> float:
    audio, sr = sf.read(path, dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    if sr != SAMPLE_RATE:
        raise RuntimeError(f"Sai sample rate {sr} ở {path.name}")
    audio = np.nan_to_num(audio, nan=0.0, posinf=0.0, neginf=0.0)
    audio -= float(np.mean(audio))
    rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    target_rms = 10.0 ** (TARGET_RMS_DBFS / 20.0)
    peak_ceiling = 10.0 ** (PEAK_CEILING_DBFS / 20.0)
    gain = min(target_rms / max(rms, 1e-9), peak_ceiling / max(peak, 1e-9))
    audio = (audio * gain).astype(np.float32)
    fade_n = min(int(sr * 0.02), len(audio) // 2)
    if fade_n:
        fade = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        audio[:fade_n] *= fade
        audio[-fade_n:] *= fade[::-1]
    sf.write(path, audio, sr, subtype="PCM_16")
    return len(audio) / sr


def build_missing_prompts(specs: list[dict]):
    pending = [spec for spec in specs if not (VOICES_DIR / spec["pt"]).exists()]
    if not pending:
        print("Các hồ sơ .pt đã đầy đủ.", flush=True)
        return
    import torch
    from omnivoice import OmniVoice

    print(f"Tạo {len(pending)} hồ sơ .pt mới…", flush=True)
    model = OmniVoice.from_pretrained(
        "k2-fsa/OmniVoice", device_map="cuda:0", dtype=torch.float16
    )
    for index, spec in enumerate(pending, 1):
        print(f"  [{index}/{len(pending)}] {spec['name']}", flush=True)
        prompt = model.create_voice_clone_prompt(
            ref_audio=str(VOICES_DIR / spec["wav"]), ref_text=spec["text"]
        )
        prompt.save(str(VOICES_DIR / spec["pt"]))


def validate(specs: list[dict]):
    forbidden = ("child", "kid", "teen", "young", "trẻ", "bé", "thiếu nhi")
    ids = [spec["id"] for spec in specs]
    if len(ids) != len(set(ids)):
        raise RuntimeError("ID giọng bổ sung bị trùng")
    for spec in specs:
        label = f"{spec['name']} {spec['desc']} {spec.get('age_style', '')}".lower()
        if any(word in label for word in forbidden):
            raise RuntimeError(f"Phát hiện nhãn không phải người lớn: {spec['id']}")
        for key in ("wav", "pt"):
            if not (VOICES_DIR / spec[key]).exists():
                raise RuntimeError(f"Thiếu {key}: {spec['id']}")


def write_manifests(specs: list[dict]):
    EXTRA_MANIFEST.write_text(
        json.dumps(specs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    active = json.loads(ACTIVE_MANIFEST.read_text(encoding="utf-8"))
    extra_ids = {spec["id"] for spec in specs}
    active = [voice for voice in active if voice.get("id") not in extra_ids]
    active.extend(specs)
    ACTIVE_MANIFEST.write_text(
        json.dumps(active, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main():
    parser = argparse.ArgumentParser(description="Thêm giọng local người lớn, nhẹ nhàng, uy tín")
    parser.add_argument("--build-prompts", action="store_true", help="Tạo các .pt còn thiếu")
    args = parser.parse_args()

    specs = voice_specs()
    for spec in specs:
        wav = VOICES_DIR / spec["wav"]
        if not wav.exists():
            raise RuntimeError(f"Thiếu WAV: {wav.name}")
        spec["seconds"] = round(normalize_reference(wav), 2)
    if args.build_prompts:
        build_missing_prompts(specs)
    validate(specs)
    write_manifests(specs)
    print(f"DONE — thêm {len(specs)} giọng người lớn local; không có giọng trẻ em.", flush=True)


if __name__ == "__main__":
    main()
