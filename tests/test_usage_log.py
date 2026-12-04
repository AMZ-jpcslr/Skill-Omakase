"""Usage record: the routing hook notes what it offered for a request, the Stop hook writes,
on this computer only, which of those skills were used; `router.py usage` shows, exports and
forgets it; skill-suggest turns it into settings suggestions."""
from datetime import date, timedelta
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/skill-omakase"
ROUTER = PLUGIN / "skills/skill-omakase-settings/router.py"
REQUEST = "Review this vendor contract and flag the risky clauses"
JA_REQUEST = "この契約書のリスクのある条項をレビューして"
PY = [sys.executable, "-I", "-B", "-X", "utf8"]


class UsageRecord(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home, self.project = base / "home", base / "project"
        (self.project / ".git").mkdir(parents=True)
        self.state = self.home / ".skill-omakase"
        self.state.mkdir(parents=True)
        (self.state / "settings.json").write_text(json.dumps(
            {"all_projects": False, "folderless": False, "projects": [str(self.project.resolve())]}), encoding="utf-8")
        for name, desc in (("contract-review", "Review contracts and flag risky clauses (契約書 条項 リスク レビュー)."),
                           ("apology-letters", "Formal apology letter templates for customers.")):
            skill = self.home / f".agents/skills/{name}/SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"---\nname: {name}\ndescription: {desc}\n---\n", encoding="utf-8")
        self.env = {k: v for k, v in os.environ.items() if k not in ("PLUGIN_ROOT", "SKILL_OMAKASE_HOST", "SKILL_OMAKASE_STATE_DIR")}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), CLAUDE_PLUGIN_ROOT=str(PLUGIN),
                        CLAUDE_CONFIG_DIR=str(self.home / ".claude"), CODEX_HOME=str(self.home / ".codex"),
                        SKILL_OMAKASE_NO_AUTO_KEYWORDS="1")
        self.run_router("index", "refresh")
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def run_router(self, *args):
        r = subprocess.run(PY + [str(ROUTER), *args], env=self.env, check=True, capture_output=True, timeout=60, cwd=self.project)
        return json.loads(r.stdout) if r.stdout.strip().startswith(b"{") else r.stdout

    def hook(self, event, *args, codex=False):
        e = dict(self.env)
        if codex:
            e["PLUGIN_ROOT"] = str(PLUGIN)
        r = subprocess.run(PY + [str(PLUGIN / "hooks/run_hook.py"), *args], input=json.dumps(event).encode(),
                           capture_output=True, env=e, cwd=self.project, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        return json.loads(r.stdout)

    def prompt(self, text, session="s1", codex=False):
        return self.hook({"hook_event_name": "UserPromptSubmit", "session_id": session, "prompt": text,
                          "cwd": str(self.project)}, codex=codex)

    def transcript(self, prompt, tools=(), codex=False):
        self.n += 1
        if codex:
            recs = [{"type": "event_msg", "payload": {"type": "user_message", "message": prompt}}]
            recs += [{"type": "response_item", "payload": {"type": "function_call", "name": "shell",
                      "arguments": json.dumps({"command": ["cat", p]})}} for p in tools]
        else:
            recs = [{"type": "user", "message": {"role": "user", "content": prompt}}]
            for name, inp in tools:
                recs.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}})
        path = self.home / f"t{self.n}.jsonl"
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
        return path

    def stop(self, path, session="s1", codex=False):
        return self.hook({"hook_event_name": "Stop", "session_id": session, "transcript_path": str(path),
                          "cwd": str(self.project), "stop_hook_active": False}, "stop", codex=codex)

    def log(self):
        p = self.state / "usage.jsonl"
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def turn(self, text, tools=(), session="s1", codex=False):
        self.prompt(text, session, codex)
        self.stop(self.transcript(text, tools, codex), session, codex)
        return self.log()[-1] if self.log() else None

    def test_offered_and_used_skill_is_a_hit_and_no_request_text_is_kept(self):
        e = self.turn(REQUEST, [("Read", {"file_path": str(self.home / ".agents/skills/contract-review/SKILL.md")})])
        self.assertIn("contract-review", e["o"])
        self.assertEqual(e["u"], ["contract-review"])
        self.assertEqual(e["r"], "hit")
        self.assertEqual(e["h"], "claude-code")
        self.assertTrue({"vendor", "contract"} <= set(e["w"]), e)
        raw = (self.state / "usage.jsonl").read_text(encoding="utf-8")
        self.assertNotIn(REQUEST, raw)
        self.assertNotIn("flag the", raw)
        # A turn can end more than once; it is recorded once.
        self.stop(self.transcript(REQUEST, [("Skill", {"skill": "contract-review"})]))
        self.assertEqual(len(self.log()), 1)

    def test_outcomes(self):
        e = self.turn(REQUEST, [("Skill", {"skill": "plugin:legal-redline"})], session="a")
        self.assertEqual((e["r"], e["u"]), ("found_elsewhere", ["legal-redline"]))
        e = self.turn(REQUEST + "。", [("Bash", {"command": "ls"})], session="b")
        self.assertEqual(e["r"], "passed_over")
        e = self.turn("Summarize the quantum chemistry calculation logs", session="c")
        self.assertEqual((e["r"], e["o"]), ("no_candidates", []))
        # Japanese request, English-only descriptions: the hook asks the agent to run its search.
        search = {"command": f'"python3" "{ROUTER.as_posix()}" index find "review contract clauses"'}
        e = self.turn(JA_REQUEST, [("Bash", search), ("Skill", {"skill": "contract-review"})], session="d")
        self.assertEqual((e["r"], e["o"]), ("found_by_search", []))
        self.assertTrue({"契約書", "条項"} <= set(e["w"]), e)
        e = self.turn(JA_REQUEST + "。", [("Bash", search)], session="e")
        self.assertEqual(e["r"], "passed_over")

    def test_codex(self):
        e = self.turn(REQUEST, [str(self.home / ".agents/skills/contract-review/SKILL.md")], codex=True)
        self.assertEqual((e["h"], e["r"]), ("codex", "hit"))

    def test_only_requests_the_router_saw(self):
        # The routing hook did not see this request (another one was routed last).
        self.prompt("Review another contract's clauses")
        self.stop(self.transcript(REQUEST, [("Bash", {"command": "ls"})]))
        self.assertEqual(self.log(), [])
        # Turns about Skill Omakase itself are not recorded.
        self.turn("おすすめのスキルを教えて", [("Skill", {"skill": "skill-omakase:skill-suggest"})], session="x")
        self.assertEqual(self.log(), [])

    def test_summary_mark_export_and_forget(self):
        self.turn(REQUEST, [("Skill", {"skill": "contract-review"})])
        self.env["CLAUDE_CODE_SESSION_ID"] = "s1"
        out = self.run_router("usage", "mark", "bad")
        self.assertEqual(out["marked"], "bad")
        s = self.run_router("usage")
        self.assertEqual(s["requests"], 1)
        self.assertEqual(s["outcomes"]["hit"], 1)
        self.assertEqual(s["offered_when_used"], 1.0)
        row = next(r for r in s["skills"] if r["skill"] == "contract-review")
        self.assertEqual((row["used_when_offered"], row["marked_bad"]), (1, 1))
        x = self.run_router("usage", "export")
        doc = json.loads(Path(x["file"]).read_text(encoding="utf-8"))
        self.assertFalse(doc["includes_words"])
        self.assertNotIn("w", doc["requests"][0])
        self.assertEqual(doc["requests"][0]["verdict"], [{"fb": "bad"}])
        self.assertNotIn("vendor", json.dumps(doc, ensure_ascii=False))
        x = self.run_router("usage", "export", "--words", "--out", str(self.home / "share.json"))
        self.assertIn("vendor", (self.home / "share.json").read_text(encoding="utf-8"))
        # record off stops and removes both local records.
        self.run_router("record", "off")
        self.assertFalse((self.state / "usage.jsonl").exists())
        self.turn(REQUEST + "。", [("Skill", {"skill": "contract-review"})], session="z")
        self.assertEqual(self.log(), [])

    def test_stop_hook_stays_fast(self):
        self.prompt(REQUEST)
        t = self.transcript(REQUEST, [("Skill", {"skill": "contract-review"})])
        start = time.monotonic()
        self.stop(t)
        self.assertLess(time.monotonic() - start, 3.0)


class UsageSuggestions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = {"SKILL_OMAKASE_STATE_DIR": str(self.home / "state"), "CLAUDE_CONFIG_DIR": str(self.home / ".claude"),
                    "CODEX_HOME": str(self.home / ".codex")}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        (self.home / "state").mkdir()

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_report_turns_the_record_into_settings(self):
        today = date.today()
        rows = []
        for i in range(3):
            rows.append({"d": (today - timedelta(days=i + 1)).isoformat(), "h": "codex", "id": f"a{i}",
                         "o": ["apology-letters"], "u": ["contract-review"], "n": [], "r": "found_elsewhere",
                         "w": ["契約書", "条項", f"x{i}"]})
        for i in range(5):
            rows.append({"d": today.isoformat(), "h": "claude-code", "id": f"b{i}", "o": ["meeting-bot"], "u": [],
                         "n": [], "r": "passed_over", "w": ["会議"]})
        rows.append({"d": today.isoformat(), "fb": "bad", "ref": "b4", "s": "meeting-bot"})
        (self.home / "state/usage.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        out = runpy.run_path(str(PLUGIN / "skills/skill-suggest/suggest.py"))["analyse"](include_public=False)
        kinds = {(s["kind"], s.get("skill")): s for s in out["settings"]}
        miss = kinds[("used_but_not_offered", "contract-review")]
        self.assertEqual(miss["days"], 3)
        self.assertEqual(set(miss["add_to_description"]), {"契約書", "条項"})
        self.assertEqual(kinds[("offered_but_not_used", "meeting-bot")]["offered"], 5)
        self.assertEqual(kinds[("marked_wrong", "meeting-bot")]["times"], 1)
        self.assertEqual(out["usage"]["outcomes"]["passed_over"], 5)
        self.assertNotIn("apology-letters", [s.get("skill") for s in out["settings"] if s["kind"] == "offered_but_not_used"])

    def test_recurring_no_fit_work_suggests_a_skill_of_ones_own(self):
        today = date.today()
        with (self.home / "state/no-fit.jsonl").open("w", encoding="utf-8") as f:
            for d in (1, 2, 3):
                f.write(json.dumps({"d": (today - timedelta(days=d)).isoformat(), "h": "codex",
                                    "w": ["terraform", "drift", "レポート"]}, ensure_ascii=False) + "\n")
        out = runpy.run_path(str(PLUGIN / "skills/skill-suggest/suggest.py"))["analyse"](include_public=False)
        top = out["no_fit"]["themes"][0]
        self.assertEqual(top["make_own"]["name_hint"], "terraform-drift")
        self.assertTrue(top["make_own"]["folder"].endswith(".agents/skills"))


if __name__ == "__main__":
    unittest.main()
