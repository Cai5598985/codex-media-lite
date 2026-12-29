"""Bounded, paginated text preview of a read_media job (standard library only)."""

import argparse
import json
import sys
from pathlib import Path


def label(value):
    text = str(value)
    if len(text) > 1024:
        text = text[:1024] + " [truncated]"
    return text.replace("\n", " ").replace("\r", " ")


def content(job):
    """Read only the summary index. Stream transcript bodies without loading detail.json."""
    with (job / "index.json").open(encoding="utf-8-sig") as f:
        index = json.load(f)
    yield f"files_expected: {index.get('files_expected', '?')}\n"
    yield f"complete: {str(index.get('complete', False)).lower()}\n"
    for i, item in enumerate(index["files"], 1):
        folder = str(item["folder"])
        yield f"\nFile {i}\n"
        yield "Source: " + label(Path(item["source"]).name) + "\n"
        errors, warnings = item.get("errors", []), item.get("warnings", [])
        for key, fields in [
            ("Error", errors),
            ("Warning", warnings),
            ("Contact sheet", item.get("sheets", [])),
        ]:
            prefix = folder + "/" if key == "Contact sheet" else ""
            for message in fields:
                yield f"{key}: {label(prefix + str(message))}\n"
        yield f"Status: {'ERROR' if errors else 'OK'}; warnings={len(warnings)}\n"
        if not item.get("transcript"):
            yield "Transcript: unavailable\n"
            continue
        target = (job / folder / item["transcript"]).resolve()
        if not target.is_relative_to(job.resolve()):
            raise ValueError("Index path escapes job directory")
        try:
            with target.open(encoding="utf-8-sig") as text:
                yield "Transcript:\n"
                while line := text.readline(2048):
                    yield line
                yield "\n"
        except OSError:
            yield "Warning: transcript unavailable\n"


def preview(job, page=1, chars=5000):
    if not 800 <= chars <= 16000 or page < 1:
        raise ValueError("Use --page >= 1 and --chars 800..16000")
    # Reserve enough room for both the page heading and navigation footer.
    capacity = chars - 100
    start = (page - 1) * capacity
    end = start + capacity
    position = 0
    parts = []
    more = False
    for block in content(Path(job)):
        next_position = position + len(block)
        if next_position > start and position < end:
            parts.append(block[max(0, start - position) : end - position])
        if next_position > end:
            more = True
            break
        position = next_position
    body = "".join(parts)
    if not body and page > 1:
        body = "No content on this page.\n"
    footer = f"Continue: --page {page + 1}" if more else "End."
    result = f"Page {page}\n{body}\n{footer}\n"
    if len(result) > chars:
        raise ValueError("Page number is too large")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview a media job in bounded text pages.")
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("--page", type=int, default=1)
    parser.add_argument("--chars", type=int, default=5000, metavar="800..16000")
    args = parser.parse_args(argv)
    try:
        result = preview(args.job_dir, args.page, args.chars)
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        parser.exit(2, "Error: " + str(exc)[:300] + "\n")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.write(result)


if __name__ == "__main__":
    main()
