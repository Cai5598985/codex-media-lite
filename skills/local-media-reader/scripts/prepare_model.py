"""One explicit download. Media reading runs offline."""

import argparse
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(
        description="Download a multilingual faster-whisper model from Hugging Face."
    )
    parser.add_argument(
        "name",
        nargs="?",
        default="small",
        choices=["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"],
    )
    parser.add_argument("--output", type=Path, help="Destination directory for the chosen model")
    args = parser.parse_args()
    from faster_whisper.utils import download_model

    out = (
        (args.output or Path.home() / ".cache" / "codex-media-lite" / args.name)
        .expanduser()
        .resolve()
    )
    if out.is_dir() and any(out.iterdir()):
        parser.error("Destination is not empty. Choose another directory or reuse it with --model.")
    out.mkdir(parents=True, exist_ok=True)
    download_model(args.name, output_dir=str(out))
    print("Model directory:", out)
    if args.name != "small" or args.output:
        print("Pass this path with --model or set LOCAL_MEDIA_MODEL.")


if __name__ == "__main__":
    main()
