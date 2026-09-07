"""Build a natural, standard international voice library for OmniVoice.

Reference previews come from Microsoft neural voices through ``edge-tts``.
They are normalized to a gentle level and converted into local OmniVoice
VoiceClonePrompt files.  After this one-time build, normal use is local/offline.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import edge_tts
import numpy as np
import soundfile as sf
import torch
from omnivoice import OmniVoice

from standard_voice_catalog import catalog


try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

PROJECT_DIR = Path(__file__).resolve().parent
VOICES_DIR = PROJECT_DIR / "voices"
STAGE_DIR = PROJECT_DIR / ".standard_voice_build"
SAMPLE_RATE = 24000
TARGET_RMS_DBFS = -22.0
PEAK_CEILING_DBFS = -7.0

# Vietnamese standard accent is explicitly Northern.  These licensed reference
# clips are already present in the project from the VieNeu-TTS preset pack.
VIETNAM_NORTH_OVERRIDES = {
    "Female": {
        "wav": "viet_tn_nu_bac_ngoc.wav",
        "text": "Trong phòng rất tù mù, nên có thể dễ dàng che dấu nó.",
        "speaker": "Ngọc",
    },
    "Male": {
        "wav": "viet_tn_nam_bac_tuyen.wav",
        "text": "Bạn cầm khúc cây, và ném vào bãi cỏ xanh tươi rậm rạp ở đằng xa.",
        "speaker": "Tuyên",
    },
}


def voice_id(locale: str, gender: str) -> str:
    suffix = "f" if gender == "Female" else "m"
    return f"std_{locale.lower().replace('-', '_')}_{suffix}"


def speaker_name(short_name: str, locale: str) -> str:
    name = short_name.removeprefix(locale + "-")
    for suffix in ("MultilingualNeural", "ExpressiveNeural", "Neural"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def choose_voice(voices: list[dict], locale: str, gender: str) -> dict:
    candidates = [v for v in voices if v.get("Locale") == locale and v.get("Gender") == gender]
    if not candidates:
        raise RuntimeError(f"Không có giọng {gender} cho locale {locale}")

    def rank(v):
        name = v["ShortName"]
        special = int("Multilingual" in name or "Expressive" in name)
        return special, name

    return sorted(candidates, key=rank)[0]


def normalize_reference(path: Path):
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


def convert_mp3(mp3: Path, wav: Path):
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(mp3), "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-c:a", "pcm_s16le", str(wav),
        ],
        check=True,
    )


def prepare_local_override(source: Path, target: Path, temp_wav: Path):
    """Lower the pitch and pace slightly to produce a calm middle-aged read."""
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(source), "-af", "asetrate=22800,aresample=24000",
            "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
            str(temp_wav),
        ],
        check=True,
    )
    seconds = normalize_reference(temp_wav)
    os.replace(temp_wav, target)
    return seconds


async def synthesize_one(spec: dict, force: bool, semaphore: asyncio.Semaphore):
    wav_path = VOICES_DIR / spec["wav"]
    if wav_path.exists() and not force:
        spec["seconds"] = round(sf.info(wav_path).duration, 2)
        return spec

    mp3_path = STAGE_DIR / f"{spec['id']}.mp3"
    temp_wav = STAGE_DIR / f"{spec['id']}.wav"
    async with semaphore:
        for attempt in range(1, 5):
            try:
                if spec.get("override_wav"):
                    seconds = prepare_local_override(
                        VOICES_DIR / spec["override_wav"], wav_path, temp_wav
                    )
                    spec["seconds"] = round(seconds, 2)
                    print(f"  ✓ {spec['name']} · {seconds:.1f}s", flush=True)
                    return spec

                pitch = "-6Hz" if spec["gender"] == "female" else "-3Hz"
                communicate = edge_tts.Communicate(
                    spec["text"], spec["provider_voice"],
                    rate="-10%", volume="-8%", pitch=pitch,
                )
                await communicate.save(str(mp3_path))
                convert_mp3(mp3_path, temp_wav)
                seconds = normalize_reference(temp_wav)
                os.replace(temp_wav, wav_path)
                if mp3_path.exists():
                    mp3_path.unlink()
                spec["seconds"] = round(seconds, 2)
                print(f"  ✓ {spec['name']} · {seconds:.1f}s", flush=True)
                return spec
            except Exception as exc:
                if attempt == 4:
                    raise RuntimeError(f"Lỗi tạo {spec['name']}: {exc}") from exc
                await asyncio.sleep(1.5 * attempt)


async def build_references(force: bool) -> list[dict]:
    available = await edge_tts.list_voices()
    specs = []
    for item in catalog():
        for gender in ("Female", "Male"):
            chosen = choose_voice(available, item["locale"], gender)
            vid = voice_id(item["locale"], gender)
            human_gender = "Nữ" if gender == "Female" else "Nam"
            speaker = speaker_name(chosen["ShortName"], item["locale"])
            vietnam_override = (
                VIETNAM_NORTH_OVERRIDES.get(gender)
                if item["locale"] == "vi-VN" else None
            )
            display_name = (
                f"Việt Nam – {human_gender} trung tuổi miền Bắc"
                if vietnam_override else f"{item['country']} – {human_gender} trung tuổi chuẩn"
            )
            provider = (
                "VieNeu-TTS Northern Vietnamese reference"
                if vietnam_override else "Microsoft neural voice via edge-tts"
            )
            provider_voice = (
                vietnam_override["speaker"] if vietnam_override else chosen["ShortName"]
            )
            source_url = (
                "https://github.com/pnnbao97/VieNeu-TTS"
                if vietnam_override else "https://github.com/rany2/edge-tts"
            )
            spec = {
                "id": vid,
                "name": display_name,
                "desc": (
                    f"{item['locale']} · {provider_voice} · trung tuổi · nhẹ nhàng · "
                    + ("giọng miền Bắc" if vietnam_override else f"chuẩn bản địa · {item['region']}")
                ),
                "country": item["country"],
                "region": item["region"],
                "locale": item["locale"],
                "gender": gender.lower(),
                "lang": item["locale"].split("-")[0].lower(),
                "wav": f"{vid}.wav",
                "pt": f"{vid}.pt",
                "text": vietnam_override["text"] if vietnam_override else item["text"],
                "provider": provider,
                "provider_voice": provider_voice,
                "source_url": source_url,
                "age_style": "middle-aged",
                "delivery_style": "gentle",
                "accent_style": "Northern Vietnamese" if vietnam_override else "standard locale",
            }
            if vietnam_override:
                spec["override_wav"] = vietnam_override["wav"]
                spec["license"] = "CC BY-NC 4.0"
                spec["commercial_use"] = False
            specs.append(spec)

    print(f"Tạo {len(specs)} mẫu chuẩn cho {len(catalog())} quốc gia/vùng…", flush=True)
    semaphore = asyncio.Semaphore(4)
    tasks = [synthesize_one(spec, force, semaphore) for spec in specs]
    return list(await asyncio.gather(*tasks))


def build_prompts(specs: list[dict], force: bool):
    pending = [s for s in specs if force or not (VOICES_DIR / s["pt"]).exists()]
    if not pending:
        print("Hồ sơ .pt đã đầy đủ, bỏ qua bước tạo prompt.", flush=True)
        return

    print(f"Đang tải OmniVoice để tạo {len(pending)} hồ sơ clone…", flush=True)
    model = OmniVoice.from_pretrained(
        "k2-fsa/OmniVoice", device_map="cuda:0", dtype=torch.float16
    )
    for index, spec in enumerate(pending, 1):
        print(f"[{index}/{len(pending)}] {spec['name']}…", flush=True)
        prompt = model.create_voice_clone_prompt(
            ref_audio=str(VOICES_DIR / spec["wav"]), ref_text=spec["text"]
        )
        prompt.save(str(VOICES_DIR / spec["pt"]))


def validate(specs: list[dict]):
    ids = [s["id"] for s in specs]
    if len(ids) != len(set(ids)):
        raise RuntimeError("ID giọng bị trùng")
    missing = []
    for spec in specs:
        for key in ("wav", "pt"):
            if not (VOICES_DIR / spec[key]).exists():
                missing.append(f"{spec['id']}:{key}")
    if missing:
        raise RuntimeError("Thiếu asset: " + ", ".join(missing))


def write_manifests(specs: list[dict]):
    payload = json.dumps(specs, ensure_ascii=False, indent=2) + "\n"
    (VOICES_DIR / "standard_voices.json").write_text(payload, encoding="utf-8")
    active_specs = list(specs)
    for extras_name in ("adult_trusted_voices.json", "user_cloned_voices.json"):
        extras_path = VOICES_DIR / extras_name
        if extras_path.exists():
            extras = json.loads(extras_path.read_text(encoding="utf-8"))
            active_ids = {item["id"] for item in active_specs}
            active_specs.extend(item for item in extras if item.get("id") not in active_ids)
    active_payload = json.dumps(active_specs, ensure_ascii=False, indent=2) + "\n"
    (VOICES_DIR / "voices.json").write_text(active_payload, encoding="utf-8")


def parse_args():
    parser = argparse.ArgumentParser(description="Tạo thư viện giọng quốc tế chuẩn, tự nhiên")
    parser.add_argument("--force", action="store_true", help="Tạo lại WAV và .pt đã có")
    return parser.parse_args()


def main():
    args = parse_args()
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    STAGE_DIR.mkdir(parents=True, exist_ok=True)
    specs = asyncio.run(build_references(args.force))
    build_prompts(specs, args.force)
    validate(specs)
    write_manifests(specs)
    countries = len({s["country"] for s in specs})
    print(f"DONE — {len(specs)} giọng chuẩn · {countries} quốc gia/vùng.", flush=True)


if __name__ == "__main__":
    main()
