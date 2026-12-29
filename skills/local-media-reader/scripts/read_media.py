"""Read user-selected local media into a new, timestamped job directory."""

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false")
FFMPEG = os.environ.get("LOCAL_MEDIA_FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("LOCAL_MEDIA_FFPROBE", "ffprobe")
DEFAULT_OUTPUT = Path(os.environ.get("LOCAL_MEDIA_OUTPUT", Path.home() / "codex-media-jobs"))
DEFAULT_MODEL = Path(
    os.environ.get("LOCAL_MEDIA_MODEL", Path.home() / ".cache/codex-media-lite/small")
)
MEDIA_SUFFIXES = (
    "mp4 mkv webm mov m4v avi wmv flv mpg mpeg ts m2ts mts 3gp 3g2 f4v asf vob "
    "mp3 wav wave flac ogg ogv oga opus m4a m4b aac amr wma aif aiff ac3 mka caf alac "
    "ape mp2 weba m4s mxf dv rm rmvb wv m4r"
)
EXTS = set(MEDIA_SUFFIXES.split())


def options():
    p = argparse.ArgumentParser(description="Read local speech and video frames, offline.")
    p.add_argument("inputs", nargs="+", type=Path, help="Local files or folders, non-recursive")
    p.add_argument("--mode", choices=("auto", "speech", "frames"), default="auto")
    p.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT, help="Parent of a fresh run directory"
    )
    p.add_argument(
        "--model", type=Path, default=DEFAULT_MODEL, help="Local CTranslate2 model directory"
    )
    p.add_argument("--verbose", action="store_true", help="Print per-file progress")
    p.add_argument("--language", help="ISO language code e.g. zh or en, default detect per chunk")
    p.add_argument("--terms", help="Optional short vocabulary hints")
    p.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    p.add_argument("--audio-track", type=int, help="Zero-based position among audio tracks")
    p.add_argument("--start", type=float, default=0, help="Start in seconds per file")
    p.add_argument("--duration", type=float, help="Length in seconds per file")
    p.add_argument("--chunk-seconds", type=int, default=480)
    p.add_argument(
        "--max-frames", type=int, default=36, help="Maximum retained images across the whole job"
    )
    p.add_argument("--interval", type=float, help="Candidate frame spacing in seconds")
    a = p.parse_args()
    if not 1 <= a.max_frames <= 600 or not 30 <= a.chunk_seconds <= 1200:
        p.error("--max-frames needs 1..600 and --chunk-seconds needs 30..1200")
    if (
        not math.isfinite(a.start)
        or a.start < 0
        or any(n is not None and (not math.isfinite(n) or n <= 0) for n in [a.duration, a.interval])
    ):
        p.error("Invalid time range or frame interval")
    if a.audio_track is not None and a.audio_track < 0:
        p.error("--audio-track is zero-based")
    if a.language == "auto":
        a.language = None
    return a


def sortkey(f):
    return [int(s) if s.isdigit() else s for s in re.split(r"(\d+)", f.name.casefold())]


def files_for(inputs):
    files = {}
    for inp in inputs:
        f = inp.expanduser().resolve(strict=True)
        if f.is_file():
            files[f] = None
        elif f.is_dir():
            found = sorted(
                (
                    p
                    for p in f.iterdir()
                    if p.is_file() and not p.is_symlink() and p.suffix.lower()[1:] in EXTS
                ),
                key=sortkey,
            )
            if not found:
                raise ValueError(f"No supported files at directory top level: {f}")
            files.update(dict.fromkeys(found))
        else:
            raise ValueError(f"Expected local file or directory: {f}")
    return list(files)


def probe(f):
    cmd = [
        str(FFPROBE),
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-show_entries",
        (
            "format=duration,start_time:stream=index,codec_type,codec_name,duration,start_time:"
            "stream_disposition=default,attached_pic:stream_tags=language,title"
        ),
        "-of",
        "json",
        "-i",
        str(f),
    ]
    p = subprocess.run(
        cmd,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    if p.returncode:
        raise RuntimeError(p.stderr.decode("utf-8", "replace")[-600:])
    meta = json.loads(p.stdout)
    streams = meta.get("streams", [])
    audios = [s for s in streams if s["codec_type"] == "audio"]
    videos = [
        s
        for s in streams
        if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    if not videos and not audios:
        raise ValueError("No playable audio or video track")
    length = float(
        meta.get("format", {}).get("duration")
        or max([float(s.get("duration", 0)) for s in streams] + [0])
    )
    return length, audios, videos


def preferred(tracks):
    return next((s for s in tracks if s.get("disposition", {}).get("default")), tracks[0])


def clock(seconds):
    h, rest = divmod(int(seconds), 3600)
    return f"{h:02}:{rest // 60:02}:{rest % 60:02}"


def put_json(path, obj):
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def read_one(src, out, args, get_engine, info, frame_limit):
    record = {"source": str(src), "folder": out.name, "errors": [], "warnings": [], "frames": []}
    out.mkdir()
    try:
        if isinstance(info, Exception):
            raise info
        length, audios, videos = info
        record.update(media_seconds=length, audio_tracks=audios, video_tracks=videos)
        if length <= 0 or not math.isfinite(length):
            if not args.duration:
                raise ValueError("Unknown duration. Specify --duration or remux a local copy.")
            length = args.start + args.duration
        duration = min(length - args.start, args.duration or length)
        if duration <= 0:
            raise ValueError("--start is outside the media file")
        record.update(start=args.start, duration=duration)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        record["errors"].append(f"probe: {exc}")
        return record

    if args.mode != "frames" and audios:
        try:
            from speech import speech_chunks

            track = preferred(audios) if args.audio_track is None else audios[args.audio_track]
            record.update(audio_stream=track["index"], chunks=[], segments=0)
            engine = get_engine()
            with (out / "transcript.txt").open("x", encoding="utf-8") as transcript:
                for chunk in speech_chunks(
                    src, FFMPEG, track["index"], args.start, duration, engine, args
                ):
                    if "warning" in chunk:
                        record["warnings"].append(chunk["warning"])
                    for seg in chunk["segments"]:
                        print(
                            f"[{clock(seg['start'])} - {clock(seg['end'])}] {seg['text']}",
                            file=transcript,
                        )
                    transcript.flush()
                    record["segments"] += len(chunk["segments"])
                    record["chunks"].append(chunk)
                    if args.verbose and duration > args.chunk_seconds:
                        print(
                            "  speech",
                            clock(chunk["end"]),
                            "/",
                            clock(args.start + duration),
                            flush=True,
                        )
            record.update(device=engine.device, transcript="transcript.txt")
            record["warnings"].extend(engine.warnings)
            engine.warnings.clear()
            if not record["segments"]:
                record["warnings"].append(
                    "No speech recognized. Check audio track, language or visual content."
                )
        except Exception as exc:  # noqa: BLE001 - isolate failures to each media track
            if (out / "transcript.txt").is_file():
                record["transcript"] = "transcript.txt"
            record["errors"].append(f"speech: {type(exc).__name__} {exc}")
    elif args.mode == "speech":
        record["errors"].append("No audio track. Try --mode frames.")
    if args.mode != "speech" and videos and not frame_limit:
        record["warnings"].append(
            "No frame slot for this file. Rerun this video alone to inspect its visuals."
        )
    elif args.mode != "speech" and videos:
        try:
            from visuals import extract_frames

            track = preferred(videos)
            record["video_stream"] = track["index"]
            stop = min(duration, float(track.get("duration") or length) - args.start)
            record["frames"] = extract_frames(
                src,
                out,
                FFMPEG,
                args.start,
                stop,
                frame_limit,
                args.interval,
                stream_index=track["index"],
            )
        except Exception as exc:  # noqa: BLE001 - isolate failures to each media track
            record["errors"].append(f"frames: {type(exc).__name__} {exc}")
    elif args.mode == "frames":
        record["errors"].append("No video track.")
    return record


def frame_limits(infos, budget):
    """Give each video an equal share. If slots are scarce, sample across the batch."""
    videos = [i for i, item in enumerate(infos) if not isinstance(item, Exception) and item[2]]
    counts = [0] * len(infos)
    if videos and budget < len(videos):
        for slot in range(budget):
            position = round(slot * (len(videos) - 1) / max(1, budget - 1))
            counts[videos[position]] += 1
    elif videos:
        base, extra = divmod(budget, len(videos))
        for n, i in enumerate(videos):
            counts[i] = base + int(n < extra)
    return counts


def main():
    args = options()
    files = files_for(args.inputs)
    for program in [FFMPEG, FFPROBE]:
        if not shutil.which(program):
            raise FileNotFoundError(f"{program} is missing. Install FFmpeg and ffprobe on PATH.")
    args.output = args.output.expanduser()
    args.output.mkdir(parents=True, exist_ok=True)
    job = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d_%H%M%S_"), dir=args.output.resolve()))
    print("Output:", job, flush=True)
    engine = None

    def get_engine():
        nonlocal engine
        if engine is None:
            from speech import LocalSpeech

            engine = LocalSpeech(args.model, args.device)
        return engine

    infos = []
    for src in files:
        try:
            infos.append(probe(src))
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            infos.append(exc)
    limits = frame_limits(infos, args.max_frames if args.mode != "speech" else 0)
    index = {"mode": args.mode, "files_expected": len(files), "complete": False, "files": []}
    for i, (src, info, limit) in enumerate(zip(files, infos, limits), 1):
        out = job / f"{i:04d}"
        if args.verbose:
            print(f"[{i}/{len(files)}] {src.name}", flush=True)
        r = read_one(src, out, args, get_engine, info, limit)
        put_json(out / "detail.json", r)
        item = {
            k: v
            for k, v in r.items()
            if k not in ("chunks", "frames", "audio_tracks", "video_tracks")
        }
        item.update(
            frames=len(r["frames"]),
            sheets=list(dict.fromkeys(f["sheet"] for f in r["frames"])),
            languages=sorted({c["language"] for c in r.get("chunks", []) if "language" in c}),
        )
        index["files"].append(item)
        if args.verbose:
            for note in item["errors"] + item["warnings"]:
                print(" ", note, flush=True)
        if i == 1 or i % 20 == 0:
            put_json(job / "index.json", index)
    items = index["files"]
    failed = sum(bool(i["errors"]) for i in items)
    index["complete"] = failed == 0
    put_json(job / "index.json", index)
    print(
        f"{len(items)} files | {failed} failed | {sum(len(i['warnings']) for i in items)} warnings | "
        f"{sum(i['frames'] for i in items)} frames | {sum(i.get('segments', 0) for i in items)} segments"
    )
    print("Index:", job / "index.json", flush=True)
    if failed:
        print(
            "First error:",
            next(i["errors"][0] for i in items if i["errors"])[:350],
            file=sys.stderr,
        )
    return 2 if failed else 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as exc:
        print(str(exc)[:350], file=sys.stderr)
        raise SystemExit(2)
