"""Synthetic, silent media only. FFmpeg is discovered on PATH."""

import importlib.util
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

SCRIPT = (
    Path(__file__).resolve().parents[1] / "skills" / "local-media-reader" / "scripts" / "visuals.py"
)
spec = importlib.util.spec_from_file_location("media_visuals", SCRIPT)
visuals = importlib.util.module_from_spec(spec)
spec.loader.exec_module(visuals)
FFMPEG = shutil.which("ffmpeg")


@unittest.skipUnless(FFMPEG, "ffmpeg is not on PATH")
class VideoTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="media-visuals-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "English_中文"
        self.root.mkdir()
        self.src = self.root / "silent_无声.mp4"
        subprocess.run(
            [
                FFMPEG,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=red:s=320x180:r=10:d=1",
                "-f",
                "lavfi",
                "-i",
                "color=blue:s=320x180:r=10:d=1",
                "-filter_complex",
                "[0:v][1:v]concat=n=2:v=1:a=0[v]",
                "-map",
                "[v]",
                "-c:v",
                "mpeg4",
                str(self.src),
            ],
            check=True,
            creationflags=visuals._FLAGS,
        )

    def extract(self, start=0, duration=2, **kwargs):
        out = self.root / "frames"
        result = visuals.extract_frames(self.src, out, Path(FFMPEG), start, duration, 4, **kwargs)
        self.assertTrue(1 <= len(result) <= 4)
        for row in result:
            self.assertTrue(start <= row["time"] < start + duration)
            for key in ("file", "sheet"):
                self.assertFalse(Path(row[key]).is_absolute())
                self.assertTrue((out / row[key]).is_file())
        return result

    def test_changes_and_dense_seek(self):
        self.assertEqual(len(self.extract()), 2)
        self.assertEqual(len(self.extract(start=0.5, duration=1, interval=0.1, stream_index=0)), 2)

    def test_short_static(self):
        self.assertEqual(len(self.extract(start=0.01, duration=0.02)), 1)

    def test_sparse_seeks_and_eof(self):
        # An exaggerated requested duration triggers sparse seeking, then EOF.
        with patch.object(visuals.subprocess, "Popen", wraps=subprocess.Popen) as popen:
            self.assertEqual(len(self.extract(duration=1200)), 1)
        commands = [call.args[0] for call in popen.call_args_list]
        self.assertTrue(all("-frames:v" in command for command in commands))

    def test_out_of_range_does_not_reuse_old_frame(self):
        self.extract()
        with self.assertRaises(RuntimeError):
            self.extract(start=20, duration=1)


class SamplingTests(unittest.TestCase):
    def test_long_default_budget_and_sequential_seek(self):
        # Model a day-long source without creating or decoding a large file.
        raw = np.zeros((108, 192, 3), dtype=np.uint8).tobytes()
        commands = []

        def run(command, **kwargs):
            commands.append(command)
            if "rawvideo" in command:
                return subprocess.CompletedProcess(command, 0, stdout=raw, stderr=b"")
            raise RuntimeError("stop before final rendering")

        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(visuals.subprocess, "run", side_effect=run),
            self.assertRaisesRegex(RuntimeError, "stop before final"),
        ):
            visuals.extract_frames(
                Path("synthetic.mp4"), Path(folder), Path("ffmpeg"), 0, 86400, 50
            )
        samples = [c for c in commands if "rawvideo" in c]
        self.assertEqual(len(samples), 600)
        self.assertTrue(all(c.index("-ss") < c.index("-i") for c in samples))
        self.assertTrue(all("-frames:v" in c for c in samples))

    def test_invalid_arguments(self):
        for options in ({"duration": 0}, {"start": -1}, {"interval": 0}, {"max_frames": 0}):
            args = {
                "src": Path("none"),
                "out": Path("none"),
                "ffmpeg": Path("ffmpeg"),
                "start": 0,
                "duration": 1,
                "max_frames": 2,
            }
            args.update(options)
            with self.assertRaises(ValueError):
                visuals.extract_frames(**args)


if __name__ == "__main__":
    unittest.main()
