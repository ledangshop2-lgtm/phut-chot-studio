"""OmniVoice inference engine wrapper.

Runs model loading + synthesis inside a worker thread (moveToThread) so the Qt
UI never freezes. Imports of torch / omnivoice are lazy so the app can start
even before the heavy deps finish installing.
"""
from __future__ import annotations

import time
import traceback
import os
import random
import re
import subprocess
import tempfile
import json
import shutil
from pathlib import Path

import numpy as np
from PySide6.QtCore import QObject, Signal, Slot

from long_text import (
    MAX_CHARS_PER_CHUNK,
    MAX_GAP_SECONDS,
    MIN_GAP_SECONDS,
    split_text_for_tts,
)

SAMPLE_RATE = 24000  # OmniVoice outputs 24 kHz mono
DEFAULT_OUTPUT_GAIN = 0.50  # UI default; maps to the gentle -22 dBFS target
PROJECT_DIR = Path(__file__).resolve().parent
VOICES_DIR = PROJECT_DIR / "voices"
ACTIVE_VOICE_MANIFEST = VOICES_DIR / "voices.json"
USER_VOICE_MANIFEST = VOICES_DIR / "user_cloned_voices.json"


def _vi_number(value) -> str:
    return f"{int(value):,}".replace(",", ".")


def _to_mono_float32(audio, sr_default: int = SAMPLE_RATE):
    """Best-effort normalize whatever generate() returns into (float32[N], sr).

    OmniVoice.generate returns list[np.ndarray] (one per input text); we send a
    single text so we take element 0. Also tolerates (audio, sr) tuples.
    """
    sr = sr_default
    # (audio, sr) tuple/list
    if isinstance(audio, (tuple, list)):
        if len(audio) == 2 and isinstance(audio[1], (int, float)) and audio[1] > 1000:
            audio, sr = audio[0], int(audio[1])
        elif len(audio) >= 1:
            audio = audio[0]          # list[np.ndarray] -> first clip
    # torch tensor -> numpy
    try:
        import torch
        if isinstance(audio, torch.Tensor):
            audio = audio.detach().to("cpu", dtype=torch.float32).numpy()
    except Exception:
        pass
    arr = np.asarray(audio, dtype=np.float32)
    arr = np.squeeze(arr)
    if arr.ndim > 1:                    # (C, N) or (N, C) -> mono
        arr = arr.mean(axis=0) if arr.shape[0] < arr.shape[-1] else arr.mean(axis=1)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    peak = float(np.max(np.abs(arr))) if arr.size else 0.0
    if peak > 1.0:                      # guard against clipping if not normalized
        arr = arr / peak
    return arr.astype(np.float32), sr


def _match_output_level(audio, output_level=DEFAULT_OUTPUT_GAIN, sr=SAMPLE_RATE):
    """Match model output to a predictable, gentle RMS/peak target.

    At the UI default (50%), speech is matched to -22 dBFS RMS with a -7 dBFS
    peak ceiling.  The slider moves that target up/down perceptually, rather
    than blindly multiplying voices that may arrive at very different levels.
    """
    arr = np.asarray(audio, dtype=np.float32).copy()
    if not arr.size:
        return arr

    level = min(1.0, max(0.10, float(output_level)))
    relative_db = 20.0 * np.log10(level / DEFAULT_OUTPUT_GAIN)
    target_dbfs = -22.0 + relative_db
    peak_dbfs = min(-1.0, -7.0 + relative_db)
    target_rms = 10.0 ** (target_dbfs / 20.0)
    peak_ceiling = 10.0 ** (peak_dbfs / 20.0)

    arr -= float(np.mean(arr))
    rms = float(np.sqrt(np.mean(np.square(arr, dtype=np.float64))))
    peak = float(np.max(np.abs(arr)))
    gain = min(4.0,
               target_rms / max(rms, 1e-9),
               peak_ceiling / max(peak, 1e-9))
    arr *= gain

    fade_n = min(int(sr * 0.02), len(arr) // 2)
    if fade_n:
        fade = np.linspace(0.0, 1.0, fade_n, dtype=np.float32)
        arr[:fade_n] *= fade
        arr[-fade_n:] *= fade[::-1]
    return arr.astype(np.float32)


class Engine(QObject):
    status    = Signal(str)             # transient status line
    log       = Signal(str)            # verbose log line
    loaded    = Signal(dict)           # {device, dtype, model}
    generated = Signal(dict)           # {audio, sr, seconds, gen_time, rtf}
    generationProgress = Signal(dict)  # current/total + sentence/character range
    batchTTSProgress = Signal(dict)    # per narration row/chunk state
    batchTTSFinished = Signal(dict)    # synthesized MP3 items for SRT stage
    prompted  = Signal(str)            # saved voice-prompt path
    batchProgress = Signal(dict)       # per-row state/message
    batchFinished = Signal(dict)       # {success, failed}
    failed    = Signal(str)
    busy      = Signal(bool)

    def __init__(self):
        super().__init__()
        self.model = None
        self.device = None
        self.dtype_str = None

    # -- model load ---------------------------------------------------------
    @Slot(str, str, str)
    def load(self, model_id: str, device: str, dtype_str: str):
        self.busy.emit(True)
        try:
            import torch
            from omnivoice import OmniVoice

            if device.startswith("cuda") and not torch.cuda.is_available():
                self.status.emit("Không thấy CUDA — chuyển sang CPU.")
                device = "cpu"
            if device == "cpu":
                dtype_str = "float32"          # fp16 on CPU is unsupported/slow
            dtype = torch.float16 if dtype_str == "float16" else torch.float32

            self.status.emit(f"Đang tải model «{model_id}» ({device}, {dtype_str})…")
            self.log.emit("Lần đầu sẽ tải trọng số từ HuggingFace (vài GB), vui lòng đợi…")
            self.model = OmniVoice.from_pretrained(
                model_id, device_map=device, dtype=dtype
            )
            self.device = device
            self.dtype_str = dtype_str
            info = {"device": device, "dtype": dtype_str, "model": model_id}
            if device.startswith("cuda"):
                try:
                    info["gpu"] = torch.cuda.get_device_name(0)
                except Exception:
                    pass
            self.loaded.emit(info)
            self.status.emit("Model đã sẵn sàng.")
        except Exception as e:
            self.failed.emit(f"Lỗi tải model:\n{e}\n\n{traceback.format_exc()}")
        finally:
            self.busy.emit(False)

    # -- synthesis ----------------------------------------------------------
    @Slot(dict)
    def generate(self, p: dict):
        self.busy.emit(True)
        try:
            result = self._synthesize(p)
            self.generated.emit(result)
            self.status.emit(
                f"Xong {result['chunk_count']} đoạn • {result['seconds']:.1f}s audio "
                f"trong {result['gen_time']:.1f}s (RTF {result['rtf']:.3f})"
            )
        except Exception as e:
            self.failed.emit(f"Lỗi tổng hợp:\n{e}\n\n{traceback.format_exc()}")
        finally:
            self.busy.emit(False)

    def _synthesize(self, p: dict, progress_callback=None, label_prefix=""):
        if self.model is None:
            raise RuntimeError("Model chưa được tải. Hãy bấm «Tải model».")
        text = (p.get("text") or "").strip()
        if not text:
            raise ValueError("Chưa nhập văn bản cần đọc.")
        chunks = split_text_for_tts(text, MAX_CHARS_PER_CHUNK)
        if not chunks:
            raise ValueError("Chưa nhập văn bản cần đọc.")
        emit_progress = progress_callback or self.generationProgress.emit

        from omnivoice import OmniVoiceGenerationConfig
        gen_cfg = OmniVoiceGenerationConfig(
            num_step=int(p.get("num_step", 32)),
            guidance_scale=float(p.get("guidance_scale", 2.0)),
        )
        base_kwargs = {"generation_config": gen_cfg}
        if p.get("speed"):
            base_kwargs["speed"] = float(p["speed"])
        if p.get("duration") and len(chunks) == 1:
            base_kwargs["duration"] = float(p["duration"])
        elif p.get("duration") and len(chunks) > 1:
            self.log.emit(
                f"{label_prefix}⚠ Nhiều đoạn → bỏ cố định thời lượng để tránh ép giọng."
            )
        if p.get("normalize_text"):
            base_kwargs["normalize_text"] = True

        mode = p.get("mode", "auto")
        if mode == "clone":
            if p.get("prompt_path"):
                from omnivoice import VoiceClonePrompt
                base_kwargs["voice_clone_prompt"] = VoiceClonePrompt.load(p["prompt_path"])
            else:
                if not p.get("ref_audio"):
                    raise ValueError("Chế độ Nhân bản cần chọn file audio mẫu.")
                base_kwargs["ref_audio"] = p["ref_audio"]
                base_kwargs["ref_text"] = p.get("ref_text", "")
        elif mode == "design":
            if not p.get("instruct"):
                raise ValueError("Chế độ Thiết kế giọng cần nhập mô tả giọng.")
            base_kwargs["instruct"] = p["instruct"]

        output_gain = min(1.0, max(0.10, float(p.get("output_gain", DEFAULT_OUTPUT_GAIN))))
        total = len(chunks)
        generated_parts: list[np.ndarray] = []
        gap_seconds: list[float] = []
        sr = SAMPLE_RATE
        gen_time = 0.0
        if total > 1:
            self.log.emit(
                f"{label_prefix}→ {_vi_number(len(text))} ký tự → {total} đoạn, "
                f"tối đa {_vi_number(MAX_CHARS_PER_CHUNK)} ký tự/đoạn."
            )

        for index, chunk in enumerate(chunks, 1):
            sentence_start = int(chunk["sentence_start"])
            sentence_end = int(chunk["sentence_end"])
            sentence_label = (
                f"câu {sentence_start}"
                if sentence_start == sentence_end
                else f"câu {sentence_start}–{sentence_end}"
            )
            message = (
                f"{label_prefix}Đang sinh đoạn {index}/{total} • {sentence_label} • "
                f"{_vi_number(chunk['chars'])} ký tự"
            )
            self.status.emit(message)
            self.log.emit("→ " + message)
            emit_progress({
                "current": index - 1, "total": total, "message": message, **chunk,
            })
            kwargs = dict(base_kwargs)
            kwargs["text"] = chunk["text"]
            started = time.perf_counter()
            audio = self._call_generate(kwargs)
            gen_time += time.perf_counter() - started
            for optional in ("normalize_text", "duration", "speed"):
                if optional in base_kwargs and optional not in kwargs:
                    base_kwargs.pop(optional, None)
            arr, chunk_sr = _to_mono_float32(audio)
            if not arr.size:
                raise RuntimeError(f"Model trả về audio rỗng ở đoạn {index}/{total}")
            if generated_parts and chunk_sr != sr:
                old_x = np.linspace(0.0, 1.0, len(arr), endpoint=False)
                new_len = max(1, int(round(len(arr) * sr / chunk_sr)))
                new_x = np.linspace(0.0, 1.0, new_len, endpoint=False)
                arr = np.interp(new_x, old_x, arr).astype(np.float32)
            elif not generated_parts:
                sr = chunk_sr
            arr = _match_output_level(arr, output_gain, sr)
            generated_parts.append(arr)
            emit_progress({
                "current": index, "total": total,
                "message": f"{label_prefix}Xong đoạn {index}/{total}", **chunk,
            })
            if index < total:
                gap = random.uniform(MIN_GAP_SECONDS, MAX_GAP_SECONDS)
                gap_seconds.append(gap)
                generated_parts.append(np.zeros(int(round(sr * gap)), dtype=np.float32))

        arr = np.concatenate(generated_parts).astype(np.float32, copy=False)
        seconds = len(arr) / sr if sr else 0.0
        return {
            "audio": arr,
            "sr": sr,
            "seconds": seconds,
            "gen_time": gen_time,
            "rtf": gen_time / seconds if seconds else 0.0,
            "output_gain": output_gain,
            "chunk_count": total,
            "chunks": chunks,
            "gap_seconds": gap_seconds,
        }

    def _call_generate(self, kwargs: dict):
        """Call model.generate, gracefully degrading when optional deps/params
        are missing (e.g. text normalization needs WeTextProcessing)."""
        try:
            return self.model.generate(**kwargs)
        except ImportError:
            if kwargs.get("normalize_text"):
                kwargs.pop("normalize_text", None)
                self.log.emit("⚠ Thiếu WeTextProcessing → bỏ qua chuẩn hoá văn bản.")
                return self._call_generate(kwargs)
            raise
        except TypeError as e:
            msg = str(e)
            for opt in ("normalize_text", "duration", "speed"):
                if opt in msg and opt in kwargs:
                    kwargs.pop(opt, None)
                    self.log.emit(f"(bỏ tham số không hỗ trợ: {opt})")
                    return self._call_generate(kwargs)
            raise

    @staticmethod
    def _export_mp3_file(filename, audio, sr):
        import soundfile as sf

        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError("Không tìm thấy ffmpeg để mã hóa MP3")
        filename = Path(filename)
        filename.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="omnivoice_batch_") as temp_name:
            wav_path = Path(temp_name) / "voice.wav"
            sf.write(str(wav_path), audio, sr, subtype="PCM_16")
            run_kwargs = {}
            if os.name == "nt":
                run_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            result = subprocess.run(
                [
                    ffmpeg, "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-i", str(wav_path), "-ac", "1", "-ar", str(sr),
                    "-codec:a", "libmp3lame", "-b:a", "192k", str(filename),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                **run_kwargs,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or "ffmpeg không tạo được MP3")

    @Slot(dict)
    def synthesize_batch(self, request_data: dict):
        """Generate each narration row sequentially and save one MP3 per folder."""
        self.busy.emit(True)
        completed = []
        failures = []
        jobs = list(request_data.get("jobs") or [])
        try:
            output_value = str(request_data.get("output_root") or "").strip()
            if not output_value:
                raise ValueError("Thiếu thư mục xuất batch")
            output_root = Path(output_value).resolve()
            output_root.mkdir(parents=True, exist_ok=True)
            total_jobs = len(jobs)
            for position, job in enumerate(jobs, 1):
                row_key = job.get("row_key")
                label = f"Mục {position}/{total_jobs}"
                self.batchTTSProgress.emit({
                    "row_key": row_key,
                    "state": "tts_running",
                    "message": f"Đang sinh voice {position}/{total_jobs}",
                    "log": f"→ {label}: {job.get('source_name') or 'văn bản nhập tay'}",
                })
                try:
                    output_dir = Path(job["output_dir"]).resolve()
                    if output_dir == output_root or output_root not in output_dir.parents:
                        raise ValueError("Thư mục mục con nằm ngoài thư mục xuất")
                    output_dir.mkdir(parents=True, exist_ok=True)
                    text = str(job.get("params", {}).get("text") or "").strip()
                    (output_dir / "text.txt").write_text(text, encoding="utf-8-sig")

                    def report_chunk(info, rk=row_key):
                        self.batchTTSProgress.emit({
                            "row_key": rk,
                            "state": "tts_running",
                            "message": info.get("message", "Đang sinh voice"),
                            "chunk_current": info.get("current", 0),
                            "chunk_total": info.get("total", 1),
                        })

                    result = self._synthesize(
                        dict(job.get("params") or {}),
                        progress_callback=report_chunk,
                        label_prefix=f"{label} • ",
                    )
                    mp3_path = output_dir / "voice.mp3"
                    self.status.emit(f"{label} • đang mã hóa MP3…")
                    self._export_mp3_file(mp3_path, result["audio"], result["sr"])
                    metadata = {
                        "index": job.get("folder_index", position),
                        "source_name": job.get("source_name", ""),
                        "source_path": job.get("source_path", ""),
                        "voice_id": job.get("voice_id", ""),
                        "voice_name": job.get("voice_name", ""),
                        "detected_language": job.get("detected_lang", ""),
                        "characters": len(text),
                        "audio_seconds": round(result["seconds"], 3),
                        "chunk_count": result["chunk_count"],
                        "gap_seconds": [round(value, 3) for value in result["gap_seconds"]],
                        "generation": {
                            key: job.get("params", {}).get(key)
                            for key in (
                                "num_step", "guidance_scale", "speed", "output_gain",
                                "normalize_text", "duration",
                            )
                            if key in job.get("params", {})
                        },
                    }
                    (output_dir / "metadata.json").write_text(
                        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    item = {
                        "row_key": row_key,
                        "folder_index": job.get("folder_index", position),
                        "output_dir": str(output_dir),
                        "mp3_path": str(mp3_path),
                        "srt_path": str(output_dir / "voice.srt"),
                        "voice_id": job.get("voice_id", ""),
                        "voice_name": job.get("voice_name", ""),
                        "seconds": result["seconds"],
                        "chunk_count": result["chunk_count"],
                    }
                    completed.append(item)
                    self.batchTTSProgress.emit({
                        "row_key": row_key,
                        "state": "tts_done",
                        "message": f"Đã lưu voice.mp3 • {result['seconds']:.1f}s",
                        "log": f"✓ {label}: {mp3_path}",
                        "mp3_path": str(mp3_path),
                    })
                except Exception as exc:
                    failures.append({"row_key": row_key, "error": str(exc)})
                    try:
                        output_dir = Path(job["output_dir"])
                        output_dir.mkdir(parents=True, exist_ok=True)
                        (output_dir / "error.txt").write_text(str(exc), encoding="utf-8")
                    except Exception:
                        pass
                    self.batchTTSProgress.emit({
                        "row_key": row_key,
                        "state": "error",
                        "message": str(exc),
                        "log": f"✗ {label}: {exc}",
                    })
            self.status.emit(
                f"Sinh voice hàng loạt xong: {len(completed)}/{len(jobs)} thành công."
            )
        except Exception as exc:
            self.log.emit(f"✗ Lỗi sinh voice hàng loạt: {exc}")
            known = {item.get("row_key") for item in failures}
            for job in jobs:
                if job.get("row_key") not in known and not any(
                    item.get("row_key") == job.get("row_key") for item in completed
                ):
                    failures.append({"row_key": job.get("row_key"), "error": str(exc)})
        finally:
            self.batchTTSFinished.emit({
                "success": len(completed),
                "failed": len(failures),
                "items": completed,
                "failures": failures,
            })
            self.busy.emit(False)

    # -- batch voice cloning -----------------------------------------------
    @Slot(list)
    def clone_batch(self, jobs: list):
        """Clone one row at a time so GPU work and manifest writes stay ordered."""
        self.busy.emit(True)
        success = 0; failed = 0
        try:
            from import_user_voice_clone import normalize_reference, upsert_manifest

            if self.model is None:
                for job in jobs:
                    failed += 1
                    self.batchProgress.emit({
                        "row_key": job.get("row_key"), "state": "error",
                        "message": "Model chưa tải", "log": "✗ Batch clone: model chưa tải",
                    })
                return

            VOICES_DIR.mkdir(parents=True, exist_ok=True)
            voices_root = VOICES_DIR.resolve()
            total = len(jobs)
            for position, job in enumerate(jobs, 1):
                row_key = job.get("row_key")
                voice_id = str(job.get("id") or "")
                wav = None; pt = None; registered = False
                self.batchProgress.emit({
                    "row_key": row_key, "state": "running",
                    "message": f"Đang clone {position}/{total}",
                    "log": f"→ Clone hàng {position}/{total}: {job.get('name', voice_id)}",
                })
                try:
                    if not re.fullmatch(r"[a-z0-9_]{1,80}", voice_id):
                        raise ValueError("ID giọng không hợp lệ")
                    source = Path(job["source"]).resolve()
                    if not source.exists():
                        raise FileNotFoundError(source)
                    ref_text = str(job.get("text") or "").strip()
                    if not ref_text:
                        raise ValueError("Thiếu văn bản trong file")

                    wav = (VOICES_DIR / f"{voice_id}.wav").resolve()
                    pt = (VOICES_DIR / f"{voice_id}.pt").resolve()
                    if wav.parent != voices_root or pt.parent != voices_root:
                        raise ValueError("Đường dẫn đầu ra không an toàn")
                    run_kwargs = {}
                    if os.name == "nt":
                        run_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
                    subprocess.run(
                        [
                            "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                            "-i", str(source), "-ac", "1", "-ar", str(SAMPLE_RATE),
                            "-c:a", "pcm_s16le", str(wav),
                        ],
                        check=True, **run_kwargs,
                    )
                    seconds = normalize_reference(wav)
                    if not 3.0 <= seconds <= 60.0:
                        raise ValueError(
                            f"Audio dài {seconds:.1f}s; cần một đoạn sạch từ 3 đến 60 giây"
                        )

                    prompt = self.model.create_voice_clone_prompt(
                        ref_audio=str(wav), ref_text=ref_text
                    )
                    prompt.save(str(pt))
                    locale = str(job.get("locale") or "und")
                    lang = str(job.get("lang") or locale.split("-")[0]).lower()
                    name = str(job.get("name") or voice_id)
                    entry = {
                        "id": voice_id,
                        "name": name,
                        "desc": f"{locale} · clone local · chỉ {locale}",
                        "country": job.get("country", locale),
                        "region": job.get("region", ""),
                        "locale": locale,
                        "lang": lang,
                        "supported_languages": [locale],
                        "language_lock": lang,
                        "voice_type": "cloned_from_audio",
                        "wav": wav.name,
                        "pt": pt.name,
                        "text": ref_text,
                        "provider": "User-provided recording → local OmniVoice clone",
                        "provider_voice": name,
                        "source_file": source.name,
                        "source_segment": {"start": 0.0, "end": round(seconds, 2)},
                        "accent_style": f"{locale} as provided",
                        "local_only": True,
                        "commercial_use": None,
                        "usage_rights": "User-provided source; user is responsible for voice and commercial-use permission.",
                        "seconds": round(seconds, 2),
                    }
                    upsert_manifest(USER_VOICE_MANIFEST, entry)
                    registered = True
                    upsert_manifest(ACTIVE_VOICE_MANIFEST, entry)
                    success += 1
                    self.batchProgress.emit({
                        "row_key": row_key, "state": "done",
                        "message": f"Xong · {seconds:.1f}s",
                        "log": f"✓ Đã clone {name} ({voice_id})",
                    })
                except Exception as exc:
                    failed += 1
                    if not registered:
                        for output in (wav, pt):
                            try:
                                if output and output.exists() and output.parent == voices_root:
                                    output.unlink()
                            except Exception:
                                pass
                    self.batchProgress.emit({
                        "row_key": row_key, "state": "error",
                        "message": str(exc),
                        "log": f"✗ Hàng {position}: {exc}",
                    })
            self.status.emit(f"Clone hàng loạt xong: {success}/{total} thành công.")
        except Exception as exc:
            remaining = max(0, len(jobs) - success - failed)
            failed += remaining
            self.log.emit(f"✗ Lỗi batch clone: {exc}")
        finally:
            self.batchFinished.emit({"success": success, "failed": failed})
            self.busy.emit(False)

    # -- save a reusable voice prompt --------------------------------------
    @Slot(str, str, str)
    def make_voice_prompt(self, ref_audio: str, ref_text: str, out_path: str):
        self.busy.emit(True)
        try:
            if self.model is None:
                raise RuntimeError("Model chưa được tải.")
            self.status.emit("Đang tạo hồ sơ giọng (voice prompt)…")
            prompt = self.model.create_voice_clone_prompt(
                ref_audio=ref_audio, ref_text=ref_text
            )
            prompt.save(out_path)
            self.prompted.emit(out_path)
            self.status.emit("Đã lưu hồ sơ giọng.")
        except Exception as e:
            self.failed.emit(f"Lỗi tạo voice prompt:\n{e}\n\n{traceback.format_exc()}")
        finally:
            self.busy.emit(False)
