"""The picks line names each skill used with the part of the request it was used for, and the
Stop hook keeps what that line said for the conversation (`last_picks`), on this computer only."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/skill-omakase"
SETTINGS = PLUGIN / "skills/skill-omakase-settings"
GAP = runpy.run_path(str(SETTINGS / "gap_log.py"))
ROUTER = runpy.run_path(str(SETTINGS / "router.py"))


class PicksLine(unittest.TestCase):
    def test_line_asks_for_a_short_reason_per_skill(self):
        line = ROUTER["PICKS_LINE"]()
        self.assertIn("pdf (tables from the invoice PDF)", ROUTER["PICKS_LINE"](False))
        self.assertNotIn("該当なし", ROUTER["PICKS_LINE"](False))
        self.assertIn("括弧で短く添える", line)
        self.assertIn("依頼に出てくる対象と作業で書き", line)
        self.assertNotIn("理由や説明は付けない。", line.replace("括弧の中のほかに理由や説明は付けない。", ""))

    def test_parse_reasons(self):
        P = GAP["picks"]
        self.assertEqual(P("本文\n\nSkill Omakase: pdf（請求書PDFの表の抜き出し）、xlsx（月別の集計表）"),
                         [{"skill": "pdf", "reason": "請求書PDFの表の抜き出し", "guide": False},
                          {"skill": "xlsx", "reason": "月別の集計表", "guide": False}])
        self.assertEqual(P("Skill Omakase: debugging（ガイド: 不具合の再現）"),
                         [{"skill": "debugging", "reason": "不具合の再現", "guide": True}])
        self.assertEqual(P("Done.\n`Skill Omakase: engineering:debug (reproduce the crash), xlsx (monthly sheet)`"),
                         [{"skill": "debug", "reason": "reproduce the crash", "guide": False},
                          {"skill": "xlsx", "reason": "monthly sheet", "guide": False}])
        self.assertEqual(P("**Skill Omakase: 該当なし**"), [])
        self.assertEqual(P("Skill Omakase: none"), [])
        # The line from before reasons were added still reads.
        self.assertEqual([p["skill"] for p in P("Skill Omakase: pdf、xlsx")], ["pdf", "xlsx"])
        self.assertIsNone(P("返答だけで、表示の行がない"))
        self.assertIsNone(P(None))


class StopKeepsPicks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home, self.project = base / "home", base / "project"
        (self.project / ".git").mkdir(parents=True)
        self.state = self.home / ".skill-omakase"
        self.state.mkdir(parents=True)
        (self.state / "settings.json").write_text(json.dumps(
            {"all_projects": False, "folderless": False, "projects": [str(self.project.resolve())]}), encoding="utf-8")
        skill = self.home / ".agents/skills/pdf/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: pdf\ndescription: Extract tables and text from PDF files.\n---\n", encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if k not in ("PLUGIN_ROOT", "SKILL_OMAKASE_HOST", "SKILL_OMAKASE_STATE_DIR")}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), CLAUDE_PLUGIN_ROOT=str(PLUGIN),
                        CLAUDE_CONFIG_DIR=str(self.home / ".claude"), CODEX_HOME=str(self.home / ".codex"))
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(SETTINGS / "router.py"), "index", "refresh"],
                       env=self.env, check=True, capture_output=True, timeout=60)

    def tearDown(self):
        self.tmp.cleanup()

    def stop(self, records, codex=False, **extra):
        path = self.home / "t.jsonl"
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
        e = dict(self.env)
        if codex:
            e["PLUGIN_ROOT"] = str(PLUGIN)
        event = {"hook_event_name": "Stop", "session_id": "s1", "transcript_path": str(path),
                 "cwd": str(self.project), "stop_hook_active": False, **extra}
        r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "hooks/run_hook.py"), "stop"],
                           input=json.dumps(event).encode(), capture_output=True, env=e, cwd=self.project, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        f = self.state / "sessions" / (hashlib.sha256(b"s1").hexdigest()[:24] + ".json")
        return json.loads(f.read_text(encoding="utf-8")).get("last_picks") if f.exists() else None

    REPLY = "表を抜き出しました。\n\nSkill Omakase: pdf（請求書PDFの表の抜き出し）"

    def test_claude_code_transcript(self):
        got = self.stop([{"type": "user", "message": {"content": "請求書PDFの表を抜き出して"}},
                         {"type": "assistant", "message": {"content": [{"type": "text", "text": self.REPLY}]}}])
        self.assertEqual(got["picks"], [{"skill": "pdf", "reason": "請求書PDFの表の抜き出し", "guide": False}])

    def test_codex_transcript_and_event_field(self):
        got = self.stop([{"type": "event_msg", "payload": {"type": "user_message", "message": "請求書PDFの表を抜き出して"}},
                         {"type": "event_msg", "payload": {"type": "agent_message", "message": self.REPLY}}], codex=True)
        self.assertEqual(got["picks"][0]["skill"], "pdf")
        got = self.stop([], codex=True, last_assistant_message="OK\nSkill Omakase: none")
        self.assertEqual(got["picks"], [])

    def test_not_kept_when_record_is_off(self):
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(SETTINGS / "router.py"), "record-gaps", "off"],
                       env=self.env, check=True, capture_output=True, timeout=30)
        self.assertIsNone(self.stop([], last_assistant_message=self.REPLY))


if __name__ == "__main__":
    unittest.main()
