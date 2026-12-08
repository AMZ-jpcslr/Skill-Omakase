"""Fixes from the 1.0.1-rc.2 review: skills linked into a skill folder are found and can be read,
a rating is pinned to the request that offered or used skills, a rating can be taken back from the
chat, ratings are told from requests by the shape of the prompt, and a broken Claude Code
settings.json is reported and repaired instead of silencing the plugin."""
import json
import os
import re
from pathlib import Path
import unittest

import test_review_fixes as fixture


class LinkedSkills(fixture.Base):
    def link(self, target, alias):
        try:
            os.symlink(target, alias, target_is_directory=Path(target).is_dir())
        except (OSError, NotImplementedError):
            self.skipTest("cannot make a link here")

    def outside_skill(self, name, description):
        md = Path(self.tmp.name) / "repo" / name / "SKILL.md"
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(f"---\nname: {name}\ndescription: {description}\n---\n", encoding="utf-8")
        return md

    def test_linked_folder_is_offered_and_its_read_rule_follows_the_link(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls *)"]}}), encoding="utf-8")
        md = self.outside_skill("contract-checker", "Review contracts for risky clauses.")
        self.link(md.parent, self.home / ".agents/skills/contract-checker")
        self.router("permissions", "on")
        allow = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]
        # The rule names the folder the link points at (spelled from this test's own home folder
        # differently than from the router's, so it is found by its end).
        rule = next((r for r in allow if r.startswith("Read(") and r.endswith("/repo/contract-checker/**)")), None)
        self.assertIsNotNone(rule, allow)
        self.assertEqual(self.router("permissions", "status")["permissions"], "on")
        ctx = self.prompt("Review this contract for risky clauses.")
        self.assertIn('"name": "contract-checker"', ctx)
        # A link added later gets its rule with the next prompt; a removed one loses it.
        md2 = self.outside_skill("poem-writer", "Write short poems.")
        self.link(md2.parent, self.home / ".agents/skills/poem-writer")
        self.prompt("Write a short poem about rain.")
        allow = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]
        rule2 = rule.replace("contract-checker", "poem-writer")
        self.assertIn(rule2, allow)
        os.unlink(self.home / ".agents/skills/poem-writer")
        self.prompt("Write a short poem about snow.")
        allow = json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]
        self.assertNotIn(rule2, allow)
        self.assertIn(rule, allow)
        self.router("permissions", "off")
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"], ["Bash(ls *)"])

    def test_no_rules_are_added_while_permissions_are_off(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"model": "x"}), encoding="utf-8")
        md = self.outside_skill("contract-checker", "Review contracts for risky clauses.")
        self.link(md.parent, self.home / ".agents/skills/contract-checker")
        self.prompt("Review this contract for risky clauses.")
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"model": "x"})

    def test_a_link_to_a_folder_without_skills_grants_nothing(self):
        private = Path(self.tmp.name) / "private"
        (private / "keys").mkdir(parents=True)
        (private / "keys" / "id").write_text("secret", encoding="utf-8")
        self.link(private, self.home / ".agents/skills/private")
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("{}", encoding="utf-8")
        self.router("permissions", "on")
        self.assertFalse(any("private" in r for r in json.loads(settings.read_text(encoding="utf-8"))["permissions"]["allow"]))


class Verdicts(fixture.Base):
    transcript = fixture.Records.transcript
    stop = fixture.Records.stop
    log = fixture.Records.log
    use = fixture.Records.use

    def work(self, query, skill):
        self.prompt(query)
        self.stop(self.transcript(query, self.use("Skill", {"skill": skill})))
        return self.log()[-1]["id"]

    def target(self, hint):
        m = re.search(r"--mark <good\|bad\|clear> --chat ([0-9a-f]+) --request ([0-9a-f]+)", hint)
        self.assertIsNotNone(m, hint[-400:])
        return m.group(2)

    def verdict_turn(self, words, value):
        """The user's words, then the agent runs the command the hook gave, as a real turn."""
        hint = self.prompt(words)
        cmd = next(l for l in hint.splitlines() if "--mark" in l)
        cmd = cmd[cmd.index('"'):].replace("<good|bad|clear>", value)
        self.stop(self.transcript(words, self.use("Bash", {"command": cmd})))
        self.last_hint = hint
        return self.target(hint)

    def test_a_correction_after_verdict_turns_goes_to_the_rated_request(self):
        first = self.work(fixture.QUERY, "invoice-reader")
        records = len(self.log())
        self.assertEqual(self.verdict_turn("さっきのスキル選びは外れでした", "bad"), first)
        # Words the hook reads as work ("取り消して") still rate the same request.
        self.assertEqual(self.verdict_turn("評価を取り消してください", "clear"), first)
        # Right after a verdict, a correction needs no word about skills.
        self.assertEqual(self.target(self.prompt("やっぱり合っていました")), first)
        # Verdict turns are neither work records nor no-fit requests.
        self.assertEqual(len([l for l in self.log() if "r" in l]), records)
        self.assertEqual(self.log("no-fit.jsonl"), [])
        # The next work request is the one a later verdict is for.
        second = self.work("Plan vegetarian dinners for a family.", "meal-planner")
        self.assertEqual(self.target(self.prompt("That skill was not right.")), second)

    def test_verdicts_in_any_wording_get_the_command_and_requests_are_still_routed(self):
        first = self.work(fixture.QUERY, "invoice-reader")
        for words in ("あのスキルはイマイチだった", "今のは違うスキルを使ってほしかった",
                      "Wrong skill, use the other one next time", "さっきの評価は取り消して",
                      "invoice-reader じゃないほうがよかった"):
            self.assertEqual(self.verdict_turn(words, "bad"), first, words)
            self.assertIn("clear", self.last_hint.split("【Skill Omakaseの評価】")[1])
        # A work request that mentions skills is routed, not taken for a verdict only.
        ctx = self.prompt("スキルの説明が間違っているので修正して")
        self.assertIn("find.py", ctx)

    def test_no_verdict_command_without_a_rated_request(self):
        hint = self.prompt("さっきのスキル選びは外れでした")
        self.assertIn("未保存", hint)
        self.assertNotIn("--mark", hint)

    def test_feedback_with_new_work_keeps_both_targets(self):
        first = self.work(fixture.QUERY, "invoice-reader")
        words = "The last skill was wrong. Plan vegetarian dinners for the family."
        hint = self.prompt(words)
        tag, target = re.search(r"--chat ([0-9a-f]+) --request ([0-9a-f]+)", hint).groups()
        self.assertEqual(target, first)
        self.router("usage", "mark", "bad", "--chat", tag, "--request", first)
        command = next(l for l in hint.splitlines() if "--mark " in l)
        command = command[command.index('"'):].replace("<good|bad|clear>", "bad")
        records = self.use("Bash", {"command": command})
        records += self.use("Skill", {"skill": "meal-planner"}, tid="meal")
        self.stop(self.transcript(words, records))
        second = self.target(self.prompt("The last skill choice was good."))
        self.assertNotEqual(first, second)
        self.router("usage", "mark", "good", "--chat", tag, "--request", second)
        hist = self.router("usage", "history", "--chat", tag)["requests"]
        self.assertEqual([(h["id"], h["used"], h["verdicts"]) for h in hist],
                         [(second, ["meal-planner"], [{"fb": "good"}]),
                          (first, ["invoice-reader"], [{"fb": "bad"}])])

    def test_text_only_work_and_rating_only_followup(self):
        first = self.work(fixture.QUERY, "invoice-reader")
        for words in ("Wrong skill. Please undo that.", "The last skill was slow and hard to use.",
                      "That skill was great and just what I needed.", "The last skill was wrong. Please mark it as bad."):
            self.assertEqual(self.verdict_turn(words, "bad"), first)
        self.assertEqual(len(self.log()), 1)
        self.assertEqual(self.verdict_turn("前のスキルは外れ。次は一週間の献立を考えて。", "bad"), first)
        entry = self.log()[-1]
        self.assertEqual(entry["u"], [])
        self.assertNotEqual(entry["id"], first)
        self.assertEqual(self.target(self.prompt("今のスキルは合っていました")), entry["id"])


class BrokenSettings(fixture.Base):
    def test_large_settings_roundtrip_and_full_recovery_copy(self):
        path = self.state / "settings.json"
        projects = [str(self.home / ("研究" * 100 + str(i))) for i in range(120)]
        settings = {"all_projects": False, "folderless": False, "projects": projects,
                    "record_gaps": False, "auto_keywords": False, "future_key": "unchanged"}
        raw = json.dumps(settings, ensure_ascii=False).encode("utf-8")
        self.assertGreater(len(raw), 65537)
        path.write_bytes(raw)
        self.assertEqual(self.router("status")["projects"], projects)
        changed = self.router("show-picks", "off")
        for key, value in settings.items():
            self.assertEqual(changed[key], value, key)
        self.assertFalse((self.state / "settings.json.broken").exists())
        broken = path.read_bytes()[:-4]
        path.write_bytes(broken)
        repaired = self.router("project", "on")
        self.assertFalse(repaired["record_gaps"])
        self.assertFalse(repaired["auto_keywords"])
        self.assertEqual((self.state / "settings.json.broken").read_bytes(), broken)

    def test_write_limit_leaves_previous_file_intact(self):
        import runpy
        from unittest.mock import patch
        router = runpy.run_path(str(fixture.ROUTER))
        path = self.state / "settings.json"
        original = path.read_bytes()
        settings = json.loads(original)
        settings["future_key"] = "x" * 500
        with patch.dict(router["write_config_bytes"].__globals__, SETTINGS_LIMIT=400):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                router["save_config"](path, settings)
        self.assertEqual(path.read_bytes(), original)

    def test_broken_settings_are_reported_once_and_repaired_by_a_command(self):
        settings = self.state / "settings.json"
        settings.write_text('{"projects": ["%s"], "show_picks": false,' % str(self.project).replace("\\", "\\\\"), encoding="utf-8")
        out = self.hook({"hook_event_name": "UserPromptSubmit", "prompt": fixture.QUERY})
        self.assertIn("settings.json.broken", out.get("systemMessage", ""))
        # Once a day, not on every prompt.
        self.assertEqual(self.hook({"hook_event_name": "UserPromptSubmit", "prompt": fixture.QUERY}), {})
        status = self.router("status")
        self.assertEqual(status["settings_error"], "not JSON")
        self.assertFalse(status["current_active"])
        on = self.router("project", "on")
        self.assertEqual(on["repaired"], "not JSON")
        self.assertTrue(on["current_active"])
        self.assertTrue((self.state / "settings.json.broken").is_file())
        self.assertIn("invoice-reader", self.prompt(fixture.QUERY))
        self.assertNotIn("settings_error", self.router("status"))

    def test_a_wrong_value_keeps_the_valid_settings(self):
        settings = self.state / "settings.json"
        settings.write_text(json.dumps({"all_projects": "yes", "folderless": False, "show_picks": False,
                                        "projects": [str(self.project), 3], "future_key": 1}), encoding="utf-8")
        off = self.router("off")
        self.assertIn("repaired", off)
        d = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(d["show_picks"], False)
        self.assertEqual(d["future_key"], 1)
        self.assertEqual(d["projects"], [])
        self.assertEqual(d["all_projects"], False)


if __name__ == "__main__":
    unittest.main()
