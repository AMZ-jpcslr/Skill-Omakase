"""Offline routing regression tests; synthetic metadata, no user files required."""
import runpy
import unittest
from pathlib import Path
import os
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "plugins/skill-omakase/skills/skill-omakase-settings"
INDEX = runpy.run_path(str(CORE / "local_index.py"))
ENGINE = INDEX["OPEN"]
ROWS = [
    {"name": "synthetic-motion", "path": "synthetic-motion/SKILL.md",
     "description": "Best practices for video creation in React. Render title animations and motion graphics."},
    {"name": "synthetic-video-reader", "path": "synthetic-video-reader/SKILL.md",
     "description": "Extract key frames from MP4 videos, run OCR and generate timestamped reports."},
]

class VideoRouting(unittest.TestCase):
    def test_no_weak_fallback(self):
        for prompt in ("動画を作ってください。", "MP4から文字をOCRで抽出してください。"):
            with self.subTest(prompt=prompt):
                wrong = ROWS[1:] if "作って" in prompt else ROWS[:1]
                self.assertEqual(INDEX["rank"](prompt, wrong, []), [])

    def test_audio_role_without_candidate(self):
        prompt = "添付のMP4から音声を抜き出して保存してください。"
        self.assertEqual(ENGINE["video_operation"](ENGINE["normalize"](prompt)), "video-extract-audio")
        self.assertEqual(INDEX["rank"](prompt, ROWS, []), [])

if __name__ == "__main__":
    unittest.main()
