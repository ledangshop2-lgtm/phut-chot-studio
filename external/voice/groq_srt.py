"""Groq Whisper SRT helpers adapted from D:/WORK/YOUTUBE/.../phude.py.

The source tool's workflow is preserved: compress to mono 16 kHz OGG below
the upload limit, request word timestamps, group every N words into a cue,
smooth timestamps, and write UTF-8-BOM SRT.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from urllib import error, request

GROQ_TRANSCRIPTIONS_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
MAX_AUDIO_BYTES = 24_500_000
SUPPORTED_MODELS = {"whisper-large-v3", "whisper-large-v3-turbo"}


class GroqApiError(RuntimeError):
    def __init__(self, status_code, detail):
        super().__init__(f"Groq API lỗi {status_code}: {detail[:1200]}")
        self.status_code = status_code
        self.detail = detail


class ApiKeyRotator:
    def __init__(self, api_keys):
        self.api_keys = list(api_keys)
        if not self.api_keys:
            raise ValueError("Cần ít nhất một Groq API key")
        self.index = 0
        self.lock = threading.Lock()

    def next_key(self):
        with self.lock:
            key = self.api_keys[self.index % len(self.api_keys)]
            self.index += 1
            return key

    def count(self):
        return len(self.api_keys)


class RateLimitedKeyPool:
    """Hand out Groq keys while enforcing a hard cap of N requests per minute
    per key. `acquire()` blocks (across threads) until a key has a free slot in
    its rolling window, reserves the slot, and returns the key. Free groups of
    SRT workers can therefore run concurrently without any single key exceeding
    the Groq rate limit."""

    def __init__(self, api_keys, max_per_minute=20, window_seconds=60.0):
        # Preserve order, drop blanks/duplicates.
        self.api_keys = list(dict.fromkeys(str(k).strip() for k in api_keys if str(k).strip()))
        if not self.api_keys:
            raise ValueError("Cần ít nhất một Groq API key")
        self.max_per_minute = max(1, int(max_per_minute))
        self.window = float(window_seconds)
        self._history = {key: deque() for key in self.api_keys}
        self._lock = threading.Lock()

    def count(self):
        return len(self.api_keys)

    def _purge(self, key, now):
        history = self._history[key]
        cutoff = now - self.window
        while history and history[0] <= cutoff:
            history.popleft()

    def acquire(self, exclude=()):
        """Block until a non-excluded key has spare quota, reserve it, return it.
        Returns None only when every key is excluded (e.g. all hit HTTP 429)."""
        exclude = set(exclude)
        while True:
            with self._lock:
                now = time.monotonic()
                best_key = None
                best_load = None
                soonest_free = None
                any_available = False
                for key in self.api_keys:
                    if key in exclude:
                        continue
                    any_available = True
                    self._purge(key, now)
                    load = len(self._history[key])
                    if load < self.max_per_minute:
                        if best_load is None or load < best_load:
                            best_key, best_load = key, load
                    else:
                        free_at = self._history[key][0] + self.window
                        if soonest_free is None or free_at < soonest_free:
                            soonest_free = free_at
                if not any_available:
                    return None
                if best_key is not None:
                    self._history[best_key].append(now)
                    return best_key
                wait = max(0.05, (soonest_free or now) - time.monotonic())
            # Sleep outside the lock so other threads keep draining their quota.
            time.sleep(min(wait, 1.0))


def parse_api_keys(text):
    keys = []
    seen = set()
    for item in re.split(r"[\s,;]+", str(text or "").strip()):
        key = item.strip()
        if key and key not in seen:
            keys.append(key)
            seen.add(key)
    return keys


def mask_key(api_key):
    if len(api_key) <= 10:
        return "***"
    return f"{api_key[:6]}...{api_key[-4:]}"


def run_command(args, timeout=None):
    startupinfo = None
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    proc = subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        startupinfo=startupinfo,
        timeout=timeout,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(detail[-2000:] or f"Lệnh lỗi: {' '.join(map(str, args))}")
    return proc.stdout.strip()


def _ffmpeg_tool(name):
    found = shutil.which(name)
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        base = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        if base.is_dir():
            matches = sorted(base.glob(f"Gyan.FFmpeg*/*/bin/{name}.exe"))
            if matches:
                return str(matches[-1])
    raise RuntimeError(f"Không tìm thấy {name} trong PATH")


def get_duration_seconds(media_path):
    output = run_command([
        _ffmpeg_tool("ffprobe"),
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ])
    return max(float(output), 0.1)


def extract_audio_under_limit(media_path, output_dir, log):
    media_path = Path(media_path)
    output_dir = Path(output_dir)
    duration = get_duration_seconds(media_path)
    audio_path = output_dir / f"{safe_stem(media_path.stem)}.ogg"
    target_kbps = int((MAX_AUDIO_BYTES * 8 / duration / 1000) * 0.88)
    bitrate = max(8, min(64, target_kbps))
    attempts = sorted(set([bitrate, 48, 32, 24, 16, 12, 8]), reverse=True)
    last_size = 0
    for kbps in attempts:
        if audio_path.exists():
            audio_path.unlink()
        log(f"Nén audio {kbps} kbps…")
        run_command([
            _ffmpeg_tool("ffmpeg"), "-y", "-nostdin", "-hide_banner",
            "-loglevel", "error", "-i", str(media_path),
            "-ac", "1", "-ar", "16000", "-c:a", "libopus",
            "-b:a", f"{kbps}k", "-vbr", "off", str(audio_path),
        ])
        last_size = audio_path.stat().st_size
        if last_size <= MAX_AUDIO_BYTES:
            return audio_path
    raise RuntimeError(
        f"Audio vẫn {last_size / (1024 * 1024):.2f} MB sau khi nén, vượt giới hạn."
    )


def post_groq_transcription(audio_path, api_key, model_id):
    if model_id not in SUPPORTED_MODELS:
        raise ValueError(f"Model Groq không hỗ trợ: {model_id}")
    audio_path = Path(audio_path)
    boundary = "----OmniVoiceGroqSubtitleBoundary"
    fields = {
        "model": model_id,
        "response_format": "verbose_json",
        "timestamp_granularities[]": "word",
        "temperature": "0",
    }
    body = bytearray()
    for name, value in fields.items():
        body.extend(f"--{boundary}\r\n".encode())
        body.extend(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        body.extend(str(value).encode("utf-8"))
        body.extend(b"\r\n")
    body.extend(f"--{boundary}\r\n".encode())
    body.extend(
        f'Content-Disposition: form-data; name="file"; filename="{audio_path.name}"\r\n'.encode()
    )
    body.extend(b"Content-Type: audio/ogg\r\n\r\n")
    body.extend(audio_path.read_bytes())
    body.extend(b"\r\n")
    body.extend(f"--{boundary}--\r\n".encode())
    req = request.Request(
        GROQ_TRANSCRIPTIONS_URL,
        data=bytes(body),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Accept": "application/json",
            "User-Agent": "omnivoice-batch-srt/1.0",
        },
    )
    try:
        with request.urlopen(req, timeout=1800) as response:
            payload = response.read().decode("utf-8", errors="replace")
            return json.loads(payload)
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise GroqApiError(exc.code, detail) from exc
    except error.URLError as exc:
        raise RuntimeError(f"Không kết nối được Groq API: {exc}") from exc


def transcribe_with_groq(audio_path, api_pool, model_id, log):
    """Transcribe one file. Rate-limited key acquisition guarantees we never
    exceed the per-key request budget; a 429 still rotates to another key."""
    last_error = None
    tried = set()
    for _ in range(api_pool.count()):
        api_key = api_pool.acquire(exclude=tried)
        if api_key is None:
            break
        log(f"Dùng API {mask_key(api_key)}")
        try:
            return post_groq_transcription(audio_path, api_key, model_id)
        except GroqApiError as exc:
            last_error = exc
            if exc.status_code == 429:
                tried.add(api_key)
                log("API bị 429, chuyển sang API khác…")
                continue
            raise
    raise last_error or RuntimeError("Không gọi được Groq API")


def safe_stem(text):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(text)).strip(" ._")
    return cleaned or "voice"


def normalize_word(raw_word):
    return re.sub(r"\s+", " ", str(raw_word or "")).strip()


def join_words(words):
    text = " ".join(words)
    text = re.sub(r"\s+([,.!?;:%)\]\}])", r"\1", text)
    text = re.sub(r"([(\[\{])\s+", r"\1", text)
    return text.strip()


def smooth_cues(cues):
    fixed = []
    previous_end = 0.0
    for start, end, text in cues:
        start = max(float(start), previous_end)
        end = max(float(end), start + 0.001)
        fixed.append((start, end, text))
        previous_end = end
    return fixed


def seconds_to_srt_time(seconds):
    total_ms = max(0, int(round(float(seconds) * 1000)))
    ms = total_ms % 1000
    total_seconds = total_ms // 1000
    sec = total_seconds % 60
    total_minutes = total_seconds // 60
    minute = total_minutes % 60
    hour = total_minutes // 60
    return f"{hour:02d}:{minute:02d}:{sec:02d},{ms:03d}"


def write_srt(cues, srt_path):
    lines = []
    for index, (start, end, text) in enumerate(cues, 1):
        lines.extend([
            str(index),
            f"{seconds_to_srt_time(start)} --> {seconds_to_srt_time(end)}",
            text,
            "",
        ])
    Path(srt_path).write_text("\n".join(lines), encoding="utf-8-sig")


def build_word_srt(result, words_per_cue, srt_path):
    words_per_cue = max(1, int(words_per_cue))
    word_items = result.get("words") or []
    cues = []
    if word_items:
        chunk = []
        chunk_start = None
        chunk_end = None
        for item in word_items:
            word = normalize_word(item.get("word") or item.get("text"))
            if not word:
                continue
            start = float(item.get("start", chunk_end if chunk_end is not None else 0.0))
            end = float(item.get("end", start))
            chunk.append(word)
            if chunk_start is None:
                chunk_start = start
            chunk_end = end
            if len(chunk) >= words_per_cue:
                cues.append((chunk_start, chunk_end, join_words(chunk)))
                chunk = []
                chunk_start = None
                chunk_end = None
        if chunk:
            cues.append((chunk_start, chunk_end, join_words(chunk)))
    else:
        # Same proportional segment fallback as phude.py.
        for segment in result.get("segments") or []:
            text = re.sub(r"\s+", " ", str(segment.get("text", "")).strip())
            all_words = text.split()
            if not all_words:
                continue
            start = float(segment.get("start", 0.0))
            end = float(segment.get("end", start))
            total = len(all_words)
            for offset in range(0, total, words_per_cue):
                batch = all_words[offset:offset + words_per_cue]
                cue_start = start + (end - start) * (offset / total)
                cue_end = start + (end - start) * (min(offset + len(batch), total) / total)
                cues.append((cue_start, cue_end, " ".join(batch)))
    if not cues:
        text = re.sub(r"\s+", " ", str(result.get("text", "")).strip())
        all_words = text.split()
        for offset in range(0, len(all_words), words_per_cue):
            batch = all_words[offset:offset + words_per_cue]
            cues.append((offset * 2.0, (offset + len(batch)) * 2.0, " ".join(batch)))
    if not cues:
        raise RuntimeError("Groq không trả về nội dung phụ đề")
    cues = smooth_cues(cues)
    write_srt(cues, srt_path)
    return len(cues)


def process_audio_to_srt(
    audio_path,
    srt_path,
    api_pool,
    model_id="whisper-large-v3-turbo",
    words_per_cue=1,
    log=lambda _message: None,
):
    audio_path = Path(audio_path)
    srt_path = Path(srt_path)
    srt_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="omnivoice_srt_") as temp_name:
        temp_dir = Path(temp_name)
        log(f"[{audio_path.name}] Tách và nén audio…")
        compressed = extract_audio_under_limit(audio_path, temp_dir, log)
        size_mb = compressed.stat().st_size / (1024 * 1024)
        log(f"[{audio_path.name}] Audio {size_mb:.2f} MB, gửi Groq…")
        result = transcribe_with_groq(compressed, api_pool, model_id, log)
        cue_count = build_word_srt(result, words_per_cue, srt_path)
    return {"srt_path": str(srt_path), "cue_count": cue_count}
