"""Create a local OmniVoice clone from a user-provided recording segment."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf


PROJECT_DIR = Path(__file__).resolve().parent
VOICES_DIR = PROJECT_DIR / "voices"
ACTIVE_MANIFEST = VOICES_DIR / "voices.json"
USER_MANIFEST = VOICES_DIR / "user_cloned_voices.json"
SAMPLE_RATE = 24000
TARGET_RMS_DBFS = -22.0
PEAK_CEILING_DBFS = -7.0

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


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


def create_prompt(wav: Path, text: str, pt: Path):
    import torch
    from omnivoice import OmniVoice

    model = OmniVoice.from_pretrained(
        "k2-fsa/OmniVoice", device_map="cuda:0", dtype=torch.float16
    )
    prompt = model.create_voice_clone_prompt(ref_audio=str(wav), ref_text=text)
    prompt.save(str(pt))


def upsert_manifest(path: Path, entry: dict):
    items = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    items = [item for item in items if item.get("id") != entry["id"]]
    items.append(entry)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_args():
    parser = argparse.ArgumentParser(description="Tạo clone local từ đoạn audio do người dùng cung cấp")
    parser.add_argument("--source", required=True)
    parser.add_argument("--id", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--text", required=True)
    parser.add_argument("--start", type=float, required=True)
    parser.add_argument("--end", type=float, required=True)
    parser.add_argument("--locale", default="vi-VN")
    parser.add_argument("--gender", choices=("female", "male", "unknown"), default="unknown")
    parser.add_argument("--country", default="Việt Nam")
    parser.add_argument("--region", default="Đông Nam Á")
    parser.add_argument("--style", default="narrative, compelling")
    return parser.parse_args()


def main():
    args = parse_args()
    source = Path(args.source).resolve()
    if not source.exists():
        raise FileNotFoundError(source)
    if args.end <= args.start or args.end - args.start > 15.0:
        raise ValueError("Đoạn clone phải dài hơn 0 và không quá 15 giây")

    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    wav = VOICES_DIR / f"{args.id}.wav"
    pt = VOICES_DIR / f"{args.id}.pt"
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{args.start:.3f}", "-i", str(source),
            "-t", f"{args.end - args.start:.3f}",
            "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(wav),
        ],
        check=True,
    )
    seconds = normalize_reference(wav)
    if not 3.0 <= seconds <= 15.0:
        raise RuntimeError(f"Độ dài mẫu không phù hợp: {seconds:.2f}s")

    print(f"Tạo hồ sơ .pt từ {seconds:.2f}s audio…", flush=True)
    create_prompt(wav, args.text, pt)

    entry = {
        "id": args.id,
        "name": args.name,
        "desc": f"{args.locale} · chỉ {args.locale} · {args.gender} trưởng thành · {args.style} · nhẹ nhàng",
        "country": args.country,
        "region": args.region,
        "locale": args.locale,
        "gender": args.gender,
        "lang": args.locale.split("-")[0].lower(),
        "supported_languages": [args.locale],
        "language_lock": args.locale.split("-")[0].lower(),
        "voice_type": f"adult_{args.gender}",
        "wav": wav.name,
        "pt": pt.name,
        "text": args.text,
        "provider": "User-provided recording → local OmniVoice clone",
        "provider_voice": args.name,
        "source_file": source.name,
        "source_segment": {"start": args.start, "end": args.end},
        "age_style": "adult",
        "delivery_style": args.style,
        "accent_style": "Vietnamese as provided",
        "local_only": True,
        "commercial_use": None,
        "usage_rights": "User-provided source; user is responsible for voice and commercial-use permission.",
        "seconds": round(seconds, 2),
    }
    upsert_manifest(USER_MANIFEST, entry)
    upsert_manifest(ACTIVE_MANIFEST, entry)
    print(f"DONE — {args.name} · {args.id} · WAV + PT local.", flush=True)


if __name__ == "__main__":
    main()
