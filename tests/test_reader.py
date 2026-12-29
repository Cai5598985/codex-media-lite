"""Workflow invariants without requiring speech model downloads."""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/local-media-reader/scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


reader = load("read_media")
speech = load("speech")


class ReaderTests(unittest.TestCase):
    def test_frame_budget_and_coverage(self):
        video = (60, [], [{}])
        audio = (30, [{}], [])
        self.assertEqual(reader.frame_limits([audio, video, ValueError(), video], 5), [0, 3, 0, 2])
        self.assertEqual(reader.frame_limits([video] * 5, 3), [1, 0, 1, 0, 1])
        for count in (1, 5, 36, 185):
            for budget in (0, 1, 7, 36):
                slots = reader.frame_limits([video] * count, budget)
                self.assertEqual(sum(slots), budget)
                self.assertLessEqual(max(slots) - min(slots), 1)

    def test_overlap_uses_each_word_once_with_absolute_times(self):
        def w(a, b, word):
            return SimpleNamespace(start=a, end=b, word=word)

        def result(words):
            return [SimpleNamespace(words=words, avg_logprob=-0.2)], "en", 0.99

        replies = [
            result([w(29, 29.8, "left"), w(30, 31, "right")]),
            result([w(2, 2.8, "left"), w(3, 4, "right")]),
        ]
        args = SimpleNamespace(chunk_seconds=30, language=None, terms=None)

        def pcm(src, ffmpeg, stream, start, duration):
            return np.ones(round(duration * speech.SR), np.float32)

        with patch.object(speech, "run_audio", pcm):
            engine = SimpleNamespace(transcribe=lambda *a: replies.pop(0))
            chunks = list(speech.speech_chunks(None, None, 0, 60, 60, engine, args))
        segments = [s for c in chunks for s in c["segments"]]
        self.assertEqual([(s["text"], s["start"]) for s in segments], [("left", 89), ("right", 90)])

    def test_folder_order_and_selection(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            (d / "another").mkdir()
            for file in ["第10集.mp4", "第2集.mp4", "other.txt", "another/clip.m4a"]:
                (d / file).touch()
            selected = reader.files_for([d, d / "第2集.mp4"])
            self.assertEqual([p.name for p in selected], ["第2集.mp4", "第10集.mp4"])

    @unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "FFmpeg required")
    def test_failure_keeps_next_result_and_silence_is_not_invented(self):
        with tempfile.TemporaryDirectory() as root:
            d = Path(root)
            (d / "01.mp4").write_bytes(b"invalid")
            silent = d / "02.wav"
            with wave.open(str(silent), "wb") as out:
                out.setparams((1, 2, 16000, 0, "NONE", ""))
                out.writeframes(b"\0" * 32000)
            before = silent.read_bytes()
            run = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-X",
                    "utf8",
                    str(SCRIPTS / "read_media.py"),
                    str(d),
                    "--output",
                    str(d / "results"),
                    "--model",
                    str(d / "no-weights"),
                ],
                capture_output=True,
                check=False,
            )
            self.assertEqual(run.returncode, 2, run.stderr)
            job = next((d / "results").iterdir())
            index = json.loads((job / "index.json").read_text(encoding="utf-8"))
            self.assertFalse(index["complete"])
            bad, good = index["files"]
            self.assertTrue(bad["errors"])
            self.assertFalse(good["errors"])
            self.assertTrue(good["warnings"])
            self.assertEqual((job / good["folder"] / good["transcript"]).read_bytes(), b"")
            self.assertEqual(silent.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
