"""Bounded-memory, slide-aware video sampling. No audio or OCR dependency."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_W, _H = 192, 108


def _command(ffmpeg, src, start, stream_index):
    stream = f"0:{stream_index}" if stream_index is not None else "0:V:0"
    return [
        str(ffmpeg),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-ss",
        str(start),
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(src),
        "-map",
        stream,
        "-an",
        "-sn",
        "-dn",
    ]


def _read_exact(pipe, count):
    chunks = bytearray()
    while len(chunks) < count:
        part = pipe.read(count - len(chunks))
        if not part:
            break
        chunks.extend(part)
    return chunks


def _distance(a, b):
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean()) / 255


def extract_frames(
    src: Path,
    out: Path,
    ffmpeg: Path,
    start: float,
    duration: float,
    max_frames: int,
    interval: float | None = None,
    *,
    stream_index: int | None = None,
) -> list[dict]:
    """Return absolute-second timestamps and relative JPEG/contact-sheet paths.

    Automatic sampling examines at most 600 low-resolution candidates, distributed
    across the requested range. An explicit interval examines the whole range at
    that interval (potentially slower), while retaining only O(max_frames) images.
    Each temporal bucket keeps its strongest transition. Near-identical selected
    slides are removed; final JPEGs are decoded at up to 1600 pixels wide.
    Candidate gaps of 10 seconds or more use one fast seek at a time.
    The caller supplies a separate output directory for each video task.
    """
    src, out, ffmpeg = Path(src), Path(out), Path(ffmpeg)
    if not math.isfinite(start) or start < 0:
        raise ValueError("start must be a finite nonnegative number")
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("duration must be a finite positive number")
    if isinstance(max_frames, bool) or not isinstance(max_frames, int) or max_frames < 1:
        raise ValueError("max_frames must be a positive integer")
    if interval is not None and (not math.isfinite(interval) or interval <= 0):
        raise ValueError("interval must be a finite positive number")
    if stream_index is not None and (
        isinstance(stream_index, bool) or not isinstance(stream_index, int) or stream_index < 0
    ):
        raise ValueError("stream_index must be a nonnegative integer")
    out.mkdir(parents=True, exist_ok=True)
    budget = min(600, max(120, max_frames * 12))
    step = interval if interval is not None else max(0.5, duration / budget)
    scale = (
        f"scale={_W}:{_H}:force_original_aspect_ratio=decrease,"
        f"pad={_W}:{_H}:(ow-iw)/2:(oh-ih)/2,format=rgb24"
    )

    def samples():
        # Large gaps use sequential input-side seeks: decode only a GOP around
        # each candidate, rather than every frame of an hours-long source.
        if step >= 10:
            count = math.ceil(duration / step)
            if interval is None:
                count = min(count, budget)
            for index in range(count):
                offset = index * step
                cmd = _command(ffmpeg, src, start + offset, stream_index) + [
                    "-frames:v",
                    "1",
                    "-vf",
                    scale,
                    "-f",
                    "rawvideo",
                    "pipe:1",
                ]
                result = subprocess.run(cmd, capture_output=True, creationflags=_FLAGS, check=False)
                if result.returncode:
                    raise RuntimeError(
                        "FFmpeg could not sample video: "
                        + result.stderr.decode("utf-8", errors="replace")[-1500:]
                    )
                if len(result.stdout) != _W * _H * 3:
                    break  # Requested range extends beyond end of video.
                yield offset, result.stdout
            return
        filt = f"fps=1/{step:.12g}:start_time=0:round=up," + scale
        cmd = _command(ffmpeg, src, start, stream_index) + [
            "-t",
            str(duration),
            "-vf",
            filt,
            "-f",
            "rawvideo",
            "pipe:1",
        ]
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_FLAGS
        )
        try:
            index = 0
            while True:
                raw = _read_exact(proc.stdout, _W * _H * 3)
                if len(raw) != _W * _H * 3:
                    break
                offset = index * step
                index += 1
                if offset < duration:
                    yield offset, raw
            code = proc.wait()
            if code:
                raise RuntimeError(f"FFmpeg could not sample video (exit {code}): {src}")
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    slots = {}
    prev = None
    for offset, raw in samples():
        frame = np.frombuffer(raw, np.uint8).reshape((_H, _W, 3)).copy()
        change = 0.0 if prev is None else _distance(frame, prev)
        bucket = min(max_frames - 1, int(offset / duration * max_frames))
        old = slots.get(bucket)
        if old is None or change > old[0] + 0.001:
            slots[bucket] = (change, offset, frame)
        prev = frame
    candidates = sorted(slots.values(), key=lambda row: row[1])
    # Very short videos can produce no fps-filter output. Seek once to recover.
    if not candidates:
        candidates = [(0.0, 0.0, None)]
    chosen = []
    for candidate in candidates:
        if not chosen or candidate[2] is None or _distance(candidate[2], chosen[-1][2]) >= 0.008:
            chosen.append(candidate)
    results = []
    for _, offset, _ in chosen:
        name = f"frame_{len(results) + 1:04d}.jpg"
        (out / name).unlink(missing_ok=True)
        cmd = _command(ffmpeg, src, start + offset, stream_index) + [
            "-frames:v",
            "1",
            "-vf",
            "scale='min(1600,iw)':-2",
            "-q:v",
            "2",
            "-y",
            str(out / name),
        ]
        result = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=_FLAGS,
            check=False,
        )
        if result.returncode or not (out / name).is_file() or (out / name).stat().st_size == 0:
            raise RuntimeError(
                f"FFmpeg could not extract frame at {start + offset:.3f}s: "
                + result.stderr.decode("utf-8", errors="replace")[-1500:]
            )
        results.append({"time": float(start + offset), "file": name, "sheet": ""})
    for page_start in range(0, len(results), 12):
        page = results[page_start : page_start + 12]
        sheet_name = f"contact_{page_start // 12 + 1:03d}.jpg"
        canvas = Image.new("RGB", (1280, math.ceil(len(page) / 4) * 210), "#202020")
        draw = ImageDraw.Draw(canvas)
        for i, entry in enumerate(page):
            x, y = (i % 4) * 320, (i // 4) * 210
            with Image.open(out / entry["file"]) as im:
                im.thumbnail((312, 176))
                canvas.paste(im, (x + (320 - im.width) // 2, y))
            t = entry["time"]
            label = f"{int(t // 3600):02d}:{int(t // 60) % 60:02d}:{t % 60:06.3f}  ({t:.3f}s)"
            draw.text((x + 5, y + 182), label, fill="white")
            entry["sheet"] = sheet_name
        canvas.save(out / sheet_name, quality=90)
    return results
