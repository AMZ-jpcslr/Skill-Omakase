"""The rest of the Codex 1.0.0 report: a SKILL.md edited in place is indexed on the next prompt, a
skill whose folder differs from its name is listed at its real path, a limit after the request does
not stop routing, `usage mark` applies to the conversation the user wrote in, the same words sent
again are a new turn, Codex's history and session logs are both read, used_when_offered counts only
requests something was offered for, and a settings key from a newer version does not stop routing."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
import unittest
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_review_fixes as trf  # noqa: E402
CORE, PLUGIN, QUERY = trf.CORE, trf.PLUGIN, trf.QUERY


class IndexAndListing(trf.Base):
    def test_description_edited_in_place_is_indexed_on_the_next_prompt(self):
        md = self.skill(".agents", "specimen-sorter", "Sort and label museum specimens.")
        self.router("index", "refresh")
        self.assertNotIn("specimen-sorter", self.prompt("Arrange music scores for a string orchestra."))
        folder_time = os.stat(md.parent).st_mtime_ns
        time.sleep(0.05)
        # Written in place: the folder's own time does not move.
        with open(md, "r+", encoding="utf-8") as f:
            f.seek(0)
            f.write("---\nname: specimen-sorter\ndescription: Arrange music scores for a string orchestra.\n---\n")
            f.truncate()
        os.utime(md.parent, ns=(folder_time, folder_time))
        self.assertIn("specimen-sorter", self.prompt("Arrange music scores for a string orchestra."))

    def test_folder_named_otherwise_is_listed_at_its_real_path(self):
        md = self.home / ".agents/skills/pdf-staging/SKILL.md"
        md.parent.mkdir(parents=True)
        md.write_text("---\nname: pdf-reader\ndescription: Read scanned PDF statements and pull out the totals.\n---\n", encoding="utf-8")
        self.router("index", "refresh")
        txt = self.prompt("Read scanned PDF statements and pull out the totals.", codex=True)
        start = txt.index("[{")
        groups = json.JSONDecoder().raw_decode(txt[start:])[0]
        paths = [Path(g["dir"]) / r["name"] / "SKILL.md" for g in groups for r in g["skills"]]
        self.assertIn(md.resolve().as_posix(), [p.as_posix() for p in paths])
        row = next(r for g in groups for r in g["skills"] if r["name"] == "pdf-staging")
        self.assertEqual(row.get("skill"), "pdf-reader")


class LimitAfterRequest(unittest.TestCase):
    def test_a_limit_after_the_request_keeps_the_request(self):
        O = runpy.run_path(str(CORE / "open_routing.py"))
        for text, want in [
            ("READMEを修正して、既存のリンクは変更しないでください。", "readmeを修正して"),
            ("請求書PDFから表を抜き出して、元のファイルは触らないで", "請求書pdfから表を抜き出して"),
            ("スライドを作って、色はそのままで", "スライドを作って"),
            ("Fix the README, don't change the links.", "fix the readme"),
        ]:
            self.assertEqual(O["work_clauses"](text), [want], text)
        # A request after the comma stays; a limit alone is no request.
        self.assertEqual(O["work_clauses"]("変更を見て、コミットメッセージを書いて"), ["変更を見て、コミットメッセージを書いて"])
        self.assertEqual(O["work_clauses"]("既存のリンクは変更しないでください"), [])


class UsageRecord(trf.Base):
    transcript, stop, log, use = trf.Records.transcript, trf.Records.stop, trf.Records.log, trf.Records.use

    def read(self, session, text):
        md = (self.home / ".agents/skills/invoice-reader/SKILL.md").as_posix()
        self.prompt(text, session=session)
        self.stop(self.transcript(text, self.use("Read", {"file_path": md})), session=session)

    def test_mark_applies_to_the_conversation_the_user_wrote_in(self):
        self.router("index", "refresh")
        self.read("A", QUERY + " For contract A.")
        self.read("B", QUERY + " For letter B.")
        a, b = self.log()[-2]["id"], self.log()[-1]["id"]
        # The user writes in A ("the last pick was wrong"), then the agent runs the command.
        hint = self.prompt("さっきのスキル選びは外れでした", session="A")
        tag = hint.split("--chat ")[1].split()[0]
        self.prompt("ありがとう", session="B")
        self.router("usage", "mark", "bad", "--chat", tag)
        marks = [l for l in self.log() if "fb" in l]
        self.assertEqual([m["ref"] for m in marks], [a])
        self.assertNotIn(b, [m["ref"] for m in marks])
        self.assertNotIn("A", json.dumps(self.log()[0]["c"]))  # a one-way tag, not the id

    def test_the_feedback_hint_gives_a_command_that_saves_the_verdict(self):
        self.router("index", "refresh")
        self.read("A", QUERY + " For contract A.")
        self.read("B", QUERY + " For letter B.")
        a = self.log()[-2]["id"]
        hint = self.prompt("さっきのスキル選びは外れでした", session="A")
        line = next(l for l in hint.splitlines() if "--mark" in l)
        cmd = line[line.index('"'):].replace("<good|bad|clear>", "bad")
        r = subprocess.run(cmd, shell=True, env=self.env, cwd=self.project, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        self.assertEqual([m["ref"] for m in self.log() if "fb" in m], [a])
        # The dedicated allow rule covers the mark command on this version.
        rules = self.router("permissions", "status")["rules"]
        bash = next(x for x in rules if x.startswith("Bash(") and "mark.py" in x)
        self.assertTrue(cmd.startswith(bash[len("Bash("):-len("*)")]), (bash, cmd))
        # Saving a verdict is not a search of the skills.
        G = runpy.run_path(str(CORE / "gap_log.py"))
        self.assertFalse(G["SEARCHED"].search(cmd))

    def test_the_same_words_sent_again_are_a_new_turn(self):
        self.router("index", "refresh")
        self.read("s1", QUERY)
        self.read("s1", QUERY)
        self.assertEqual(len([l for l in self.log() if "r" in l]), 2)

    def test_used_when_offered_counts_only_requests_with_an_offer(self):
        U = runpy.run_path(str(CORE / "usage_log.py"))
        e = lambda o, u, r: {"d": "2026-12-01", "h": "codex", "id": r + str(len(o)), "o": o, "u": u, "n": [], "r": r, "w": []}
        s = U["summarize"]([e([], ["letter-edit"], "found_elsewhere")], [])
        self.assertIsNone(s["used_when_offered"])
        s = U["summarize"]([e(["a"], ["a"], "hit"), e(["b"], [], "passed_over"), e([], ["c"], "found_elsewhere")], [])
        self.assertEqual(s["used_when_offered"], 0.5)


class CodexHistory(unittest.TestCase):
    def test_history_and_session_logs_are_both_read(self):
        import tempfile
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory() as tmp:
            codex = Path(tmp) / ".codex"
            now = datetime.now(timezone.utc)
            (codex / "sessions/2026/12/03").mkdir(parents=True)
            (codex / "history.jsonl").write_text(json.dumps({"session_id": "h", "ts": int(now.timestamp()), "text": "請求書の表を抜き出して"}, ensure_ascii=False) + "\n", encoding="utf-8")
            lines = [json.dumps({"timestamp": (now - timedelta(minutes=i)).isoformat(), "type": "event_msg",
                                 "payload": {"type": "user_message", "message": f"献立を考えて {i}"}}, ensure_ascii=False) for i in range(25)]
            (codex / "sessions/2026/12/03/rollout-x.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
            old = dict(os.environ)
            os.environ.update(CODEX_HOME=str(codex), CLAUDE_CONFIG_DIR=str(Path(tmp) / ".claude"), HOME=tmp, USERPROFILE=tmp)
            try:
                S = runpy.run_path(str(PLUGIN / "skills/skill-suggest/suggest.py"))
                got = S["read_history"](now - timedelta(days=1), [10_000_000])[0]
            finally:
                os.environ.clear()
                os.environ.update(old)
            self.assertEqual(len([g for g in got if g[0] == "codex"]), 26)


class NewerSettings(trf.Base):
    def test_a_key_from_a_newer_version_does_not_stop_routing(self):
        self.router("index", "refresh")
        f = self.state / "settings.json"
        d = json.loads(f.read_text(encoding="utf-8"))
        d["setting_from_a_newer_version"] = {"x": 1}
        f.write_text(json.dumps(d), encoding="utf-8")
        self.assertIn("invoice-reader", self.prompt(QUERY))
        self.router("off")
        self.assertEqual(json.loads(f.read_text(encoding="utf-8"))["setting_from_a_newer_version"], {"x": 1})


if __name__ == "__main__":
    unittest.main()
