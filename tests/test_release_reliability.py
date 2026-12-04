"""End-to-end regressions for the release following 1.0.0."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import runpy
from unittest.mock import patch

import test_review_fixes as fixture
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME


class Permissions(fixture.Base):
    def test_old_profile_record_is_never_applied_to_another_file(self):
        rule = "Read(~/.agents/skills/**)"
        first = self.home / ".claude/settings.json"
        second = self.home / "profile-b/settings.json"
        for f in (first, second):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"permissions": {"allow": [rule]}}), encoding="utf-8")
        legacy = {"enabled": True, "settings": str(first), "rules": [rule]}
        (self.state / "permissions.json").write_text(json.dumps(legacy), encoding="utf-8")
        env_b = dict(self.env, CLAUDE_CONFIG_DIR=str(second.parent))
        self.assertEqual(self.router("permissions", "off", env=env_b)["removed"], [])
        self.router("permissions", "on", env=env_b)
        self.router("permissions", "off", env=env_b)
        self.assertEqual(json.loads(second.read_text())["permissions"]["allow"], [rule])
        self.assertEqual(self.router("permissions", "off")["removed"], [rule])

    def test_root_change_removes_only_owned_grants_across_profiles(self):
        root = self.home / "extra"
        root.mkdir()
        env_b = dict(self.env, CLAUDE_CONFIG_DIR=str(self.home / "profile-b"))
        b = Path(env_b["CLAUDE_CONFIG_DIR"]) / "settings.json"
        b.parent.mkdir()
        rule = "Read(~/extra/**)"
        b.write_text(json.dumps({"permissions": {"allow": [rule]}}), encoding="utf-8")
        self.router("permissions", "on")
        add = self.router("index", "add-root", str(root))
        self.assertIn(rule, add["permissions"]["missing"])
        self.router("permissions", "on")
        self.router("permissions", "on", env=env_b)
        self.router("index", "remove-root", str(root), env=env_b)
        self.assertNotIn(rule, json.loads((self.home / ".claude/settings.json").read_text())["permissions"]["allow"])
        self.assertIn(rule, json.loads(b.read_text())["permissions"]["allow"])

    def test_removing_root_cleans_an_owned_legacy_absolute_rule(self):
        root = (self.home / "extra").resolve()
        root.mkdir()
        self.router("index", "add-root", str(root))
        absolute = root.as_posix()
        if os.name == "nt":
            absolute = "/" + root.drive[0].lower() + absolute[2:]
        rule = f"Read(/{absolute}/**)"
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(exist_ok=True)
        user_rule = "Read(~/extra/**)"
        settings.write_text(json.dumps({"permissions": {"allow": [rule, user_rule]}}))
        legacy = {"enabled": True, "settings": str(settings), "rules": [rule]}
        (self.state / "permissions.json").write_text(json.dumps(legacy))
        self.router("index", "remove-root", str(root))
        self.assertEqual(json.loads(settings.read_text())["permissions"]["allow"], [user_rule])


class Index(fixture.Base):
    def test_old_version_keeps_its_cache_and_keywords(self):
        legacy = self.state / "skill-index.json"
        sweep = self.state / "skill-auto.json"
        legacy.write_text('{"version":3,"records":[]}', encoding="utf-8")
        sweep.write_text('{"format":3,"swept":42}', encoding="utf-8")
        self.assertEqual(self.router("index", "find", fixture.QUERY)["candidates"][0]["name"], "invoice-reader")
        self.assertIn("invoice-reader", self.prompt(fixture.QUERY))
        self.assertEqual(json.loads(legacy.read_text()), {"version": 3, "records": []})
        self.assertEqual(json.loads(sweep.read_text()), {"format": 3, "swept": 42})

    def test_truncated_index_recovers_by_refresh_and_by_prompt(self):
        self.prompt(fixture.QUERY)
        current = self.state / "skill-index-v5.json"
        for recover in ("refresh", "prompt"):
            current.write_text('{"records":', encoding="utf-8")
            if recover == "refresh":
                self.assertEqual(self.router("index", "refresh")["indexed"], 3)
            self.assertIn("invoice-reader", self.prompt(fixture.QUERY))

    def test_nested_edit_is_visible_on_the_next_prompt(self):
        md = self.home / ".agents/skills/group/stage/SKILL.md"
        md.parent.mkdir(parents=True)
        md.write_text("---\nname: sorter\ndescription: Sort museum specimens.\n---\n")
        self.prompt("Sort museum specimens.")
        md.write_text("---\nname: sorter\ndescription: Arrange music scores for a string orchestra.\n---\n")
        self.assertIn('"skill": "sorter"', self.prompt("Arrange music scores for a string orchestra."))

    def test_yaml_policy_has_the_same_meaning_in_different_styles(self):
        md = self.skill(".agents", "extra-reader", fixture.QUERY)
        policy = md.parent / "agents/openai.yaml"
        policy.parent.mkdir()
        for content, expected in [
            ("policy:\n  allow_implicit_invocation: false", False),
            ('policy: {"allow_implicit_invocation": false}', False),
            ("policy: {allow_implicit_invocation: true}", True),
            ('interface: {display_name: "allow_implicit_invocation: false"}', True),
        ]:
            with self.subTest(content=content):
                policy.write_text(content)
                self.router("index", "refresh")
                rows = self.router("index", "find", fixture.QUERY)["candidates"]
                self.assertEqual("extra-reader" in {r["name"] for r in rows}, expected)

    def test_policy_edit_takes_effect_on_next_prompt(self):
        for folder in ("extra-reader", "group/extra-reader"):
            with self.subTest(folder=folder):
                md = self.home / ".agents" / "skills" / folder / "SKILL.md"
                md.parent.mkdir(parents=True)
                md.write_text("---\nname: extra-reader\ndescription: Read invoices.\n---\n")
                policy = md.parent / "agents/openai.yaml"
                policy.parent.mkdir(exist_ok=True)
                policy.write_text("policy: {allow_implicit_invocation: true}")
                self.prompt(fixture.QUERY)
                policy.write_text("policy: {allow_implicit_invocation: false}")
                self.prompt(fixture.QUERY)
                index = json.loads((self.state / "skill-index-v5.json").read_text(encoding="utf-8"))
                row = next(r for r in index["records"] if Path(r["path"]) == md.resolve())
                self.assertTrue(row["manual"])


class History(fixture.Base):
    def test_budget_exhaustion_keeps_observed_reads_and_suppresses_unused_claims(self):
        self.router("index", "refresh")
        now = datetime.now(timezone.utc)
        codex = self.home / ".codex"
        (codex / "sessions").mkdir(parents=True)
        history = "".join(json.dumps({"ts": int(now.timestamp()), "text": f"{fixture.QUERY} Batch {i}."})+"\n" for i in range(22))
        (codex / "history.jsonl").write_text(history)
        read = json.dumps({"timestamp": now.isoformat(), "type": "function_call", "name": "shell",
                           "arguments": {"cmd": "cat /skills/meal-planner/SKILL.md"}})
        (codex / "sessions/chat.jsonl").write_text(read+"\n"+json.dumps({"data": "x"*4096})+"\n")
        with patch.dict(os.environ, self.env):
            mod = runpy.run_path(str(fixture.PLUGIN / "skills/skill-suggest/suggest.py"))
            budget = [len(history.encode()) + len(read.encode()) + 256]
            prompts, used = mod["read_history"](now.replace(hour=0, minute=0, second=0, microsecond=0), budget)
            self.assertEqual(len(prompts), 22)
            self.assertIn("meal-planner", used)
            with patch.dict(mod["analyse"].__globals__, MAX_LOG_BYTES=3000):
                report = mod["analyse"](include_public=False)
            self.assertTrue(report["history_incomplete"])
            self.assertFalse(any(s["kind"] in ("unused", "claude_list_budget") for s in report["settings"]))
