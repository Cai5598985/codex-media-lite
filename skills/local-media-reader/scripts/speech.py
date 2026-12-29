"""Local, bounded-memory speech transcription for read_media.py."""

import math
import os
import subprocess
import sys
from pathlib import Path

SR = 16000
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_audio(src, ffmpeg, stream, start, duration):
    import numpy as np

    cmd = [
        str(ffmpeg),
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-xerror",
        "-protocol_whitelist",
        "file,pipe",
        "-ss",
        f"{start:.6f}",
        "-i",
        str(src),
        "-t",
        f"{duration:.6f}",
        "-map",
        f"0:{stream}",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        str(SR),
        "-f",
        "s16le",
        "pipe:1",
    ]
    p = subprocess.run(cmd, capture_output=True, creationflags=FLAGS, check=False)
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[-500:] or "Audio decoding failed")
    return np.frombuffer(p.stdout, dtype="<i2").astype(np.float32) / 32768.0


class LocalSpeech:
    def __init__(self, model_path, device):
        self.model_path = Path(model_path).expanduser()
        self.preferred = device
        self.device = None
        self.model = self.batched = None
        self.warnings = []

    def load(self, device):
        import ctranslate2
        from faster_whisper import BatchedInferencePipeline, WhisperModel

        if not (self.model_path / "model.bin").is_file():
            raise FileNotFoundError(
                f"Missing model in {self.model_path}. Run scripts/prepare_model.py or set LOCAL_MEDIA_MODEL."
            )
        if device == "auto":
            try:
                device = "cuda" if ctranslate2.get_cuda_device_count() else "cpu"
            except (OSError, RuntimeError):
                device = "cpu"
        self.device = device
        self.model = WhisperModel(
            str(self.model_path),
            device=device,
            local_files_only=True,
            compute_type="float16" if device == "cuda" else "int8",
            cpu_threads=min(10, os.cpu_count() or 4),
        )
        self.batched = BatchedInferencePipeline(model=self.model)
        print(f"Whisper / {device}", file=sys.stderr, flush=True)

    def transcribe(self, samples, language, terms):
        try:
            if not self.model:
                self.load(self.preferred)
            return self.infer(samples, language, terms)
        except (RuntimeError, OSError, ValueError) as exc:
            if self.preferred != "auto" or self.device != "cuda":
                raise
            self.warnings.append("GPU unavailable, retrying on CPU. " + str(exc)[:250])
            print(self.warnings[-1], file=sys.stderr, flush=True)
            self.model = self.batched = None
            self.load("cpu")
            return self.infer(samples, language, terms)

    def infer(self, x, language, terms):
        options = {
            "language": language,
            "hotwords": terms,
            "vad_filter": True,
            "vad_parameters": {"min_silence_duration_ms": 380, "speech_pad_ms": 260},
            "beam_size": 4,
            "temperature": 0,
            "condition_on_previous_text": False,
            "word_timestamps": True,
        }
        if len(x) < SR * 29:
            segments, info = self.model.transcribe(x, **options)
        else:
            segments, info = self.batched.transcribe(
                x, batch_size=8 if self.device == "cuda" else 2, **options
            )
        return list(segments), info.language, float(info.language_probability)


def speech_chunks(src, ffmpeg, stream, start, duration, engine, args):
    """Context on both sides of each window, assign words by their media-time midpoint."""
    import numpy as np

    end = start + duration
    chunks = max(1, math.ceil((duration - 1.0) / args.chunk_seconds))
    for i in range(chunks):
        left = start + args.chunk_seconds * i
        right = end if i + 1 == chunks else left + args.chunk_seconds
        a, b = max(start, left - 3), min(end, right + 3)
        x = run_audio(src, ffmpeg, stream, a, b - a)
        decoded = len(x) / SR
        result = {"start": round(left, 3), "end": round(right, 3), "segments": []}
        if decoded < b - a - 1.0:
            result["warning"] = (
                f"Decoded {decoded:.2f}s of {b - a:.2f}s at {a:.2f}s, check audio track length."
            )
        if not len(x) or np.max(np.abs(x)) < 0.0002:
            yield result
            continue
        segments, lang, prob = engine.transcribe(x, args.language, args.terms)
        if segments:
            result.update(language=lang, probability=round(prob, 3))
        for seg in segments:
            # Whisper word offsets are relative to the input chunk, including its padding.
            words = seg.words or [seg]
            words = [w for w in words if left <= a + (w.start + w.end) / 2 < right]
            if not words:
                continue
            for group in group_words(words):
                text = "".join(w.word for w in group).strip() if seg.words else seg.text.strip()
                if not text:
                    continue
                first = max(left, a + group[0].start)
                last = min(right, a + group[-1].end)
                if last <= first:
                    last = min(right, first + 0.1)
                result["segments"].append(
                    {
                        "start": round(float(first), 3),
                        "end": round(float(last), 3),
                        "text": text,
                        "avg_logprob": round(float(seg.avg_logprob), 3),
                    }
                )
        yield result


def group_words(words):
    # Keep sentence boundaries and pauses useful even when batched ASR joins many sentences.
    block = []
    for word in words:
        if block and word.start - block[-1].end > 1.25:
            yield block
            block = []
        block.append(word)
        elapsed = word.end - block[0].start
        token = getattr(word, "word", "").strip()
        if (
            (elapsed >= 2 and token.endswith((".", "。", "!", "！", "?", "？")))
            or (elapsed >= 6 and token.endswith((",", "，", "、", "…", "：")))
            or elapsed >= 14
        ):
            yield block
            block = []
    if block:
        yield block
