"""Install the skill into a new directory. Does not edit Codex config or existing skills."""

import argparse
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path


def main():
    codex_home = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex").expanduser()
    src = Path(__file__).resolve().parent / "skills/local-media-reader"
    parser = argparse.ArgumentParser(
        description="Install a new local-media-reader Codex skill and a private Python environment."
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=codex_home / "skills" / src.name,
        help="Exact skill directory (must not exist)",
    )
    parser.add_argument(
        "--download-model",
        action="store_true",
        help="Also fetch multilingual Whisper small (~484 MB) from Hugging Face.",
    )
    args = parser.parse_args()
    if sys.version_info[:2] < (3, 10):  # noqa: UP036 - check before creating the venv
        parser.error("Use Python 3.10 or newer.")
    dest = args.dest.expanduser().absolute()
    if dest.exists() or dest.is_symlink():
        parser.error(
            f"Already exists: {dest}. Existing skills are never overwritten. Choose a separate --dest."
        )
    for exe in ("ffmpeg", "ffprobe"):
        if not shutil.which(os.getenv("LOCAL_MEDIA_" + exe.upper()) or exe):
            parser.error(f"Missing {exe}. Install FFmpeg on PATH or set LOCAL_MEDIA_{exe.upper()}.")
    dest.mkdir(parents=True)
    env = dest / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    print("Creating environment in", env, flush=True)
    venv.EnvBuilder(with_pip=True).create(env)
    subprocess.run(
        [str(python), "-m", "pip", "install", "-r", str(src / "requirements.txt")], check=True
    )
    # An explicit list excludes caches, model weights, output and adjacent user files.
    for rel in (
        "requirements.txt",
        "agents/openai.yaml",
        "scripts/read_media.py",
        "scripts/prepare_model.py",
        "scripts/speech.py",
        "scripts/visuals.py",
        "scripts/preview.py",
        "SKILL.md",
    ):
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src / rel, dest / rel)
    print("Installed:", dest, flush=True)
    if args.download_model:
        subprocess.run(
            [str(python), "-I", "-X", "utf8", str(dest / "scripts/prepare_model.py")], check=True
        )
    print("Use $local-media-reader in a new Codex conversation.")


if __name__ == "__main__":
    main()
