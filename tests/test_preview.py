import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "skills/local-media-reader/scripts/preview.py"
SPEC = importlib.util.spec_from_file_location("media_preview", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.job = Path(self.temp.name)

    def make_job(self, transcript, extra=None):
        folder = self.job / "0001"
        folder.mkdir(exist_ok=True)
        (folder / "transcript.txt").write_text(transcript, encoding="utf-8")
        item = {
            "source": "lecture.mp4",
            "folder": "0001",
            "transcript": "transcript.txt",
            "errors": [],
            "warnings": ["Check diagram"],
            "sheets": ["contact_001.jpg"],
        }
        item.update(extra or {})
        (self.job / "index.json").write_text(
            json.dumps({"files_expected": 1, "files": [item], "complete": True}), encoding="utf-8"
        )

    def test_short_page(self):
        self.make_job("[00:00:01] hello 世界\n")
        result = MODULE.preview(self.job)
        self.assertIn("Transcript:\n[00:00:01] hello 世界", result)
        for text in (
            "hello 世界",
            "Contact sheet: 0001/contact_001.jpg",
            "warnings=1",
            "complete: true",
            "End.",
        ):
            self.assertIn(text, result)

    def test_pages_retain_all_transcript(self):
        source = "".join(f"[00:00:{n:02}] item {n:04} 中文\n" for n in range(200))
        self.make_job(source)
        bodies = []
        for page in range(1, 100):
            result = MODULE.preview(self.job, page, 800)
            self.assertLessEqual(len(result), 800)
            bodies.append(result.split("\n", 1)[1].rsplit("\n", 2)[0])
            if result.endswith("End.\n"):
                break
        else:
            self.fail("Pagination never ended")
        self.assertIn(source, "".join(bodies))

    def test_large_line_and_unknown_field(self):
        self.make_job("x" * 100000, {"ignored": "q" * 1000000})
        result = MODULE.preview(self.job, chars=800)
        self.assertLessEqual(len(result), 800)
        self.assertIn("Continue: --page 2", result)
        self.assertNotIn("qqqq", result)

    def test_escaped_unicode_and_truncated_warning(self):
        self.make_job("hello", {"warnings": ["diagram \U0001f600", "w" * 100000]})
        result = MODULE.preview(self.job)
        self.assertIn("\U0001f600", result)
        self.assertIn("[truncated]", result)

    def test_file_order_and_errors(self):
        self.make_job("first\n", {"errors": ["Decode failed"]})
        index = json.loads((self.job / "index.json").read_text())
        index["files"].append(
            {"source": "second.wav", "folder": "0002", "errors": [], "warnings": [], "sheets": []}
        )
        (self.job / "index.json").write_text(json.dumps(index), encoding="utf-8")
        result = MODULE.preview(self.job)
        self.assertLess(result.index("first"), result.index("second.wav"))
        self.assertIn("Status: ERROR", result)
        self.assertIn("Transcript: unavailable", result)

    def test_path_escape(self):
        self.make_job("test", {"folder": ".."})
        with self.assertRaises(ValueError):
            MODULE.preview(self.job)

    def test_limits_and_cli(self):
        self.make_job("short")
        for page, chars in [(0, 800), (1, 799), (1, 16001)]:
            with self.assertRaises(ValueError):
                MODULE.preview(self.job, page, chars)
        run = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.job), "--chars", "800"],
            capture_output=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertLessEqual(len(run.stdout), 800)
        self.assertIn("End.", run.stdout)


if __name__ == "__main__":
    unittest.main()
