"""Release regressions exercised through the hook, CLI and session log formats."""
import json
import re
import subprocess
from pathlib import Path

import test_review_fixes as fixture


class RC2(fixture.Base):
    transcript = fixture.Records.transcript
    stop = fixture.Records.stop
    log = fixture.Records.log
    use = fixture.Records.use

    def work(self, query, skill):
        self.prompt(query)
        self.stop(self.transcript(query, self.use("Skill", {"skill": skill})))
        return self.log()[-1]["id"]

    def mark_args(self, message="さっきのスキル選びは外れでした"):
        hint = self.prompt(message)
        tag, request = re.search(r"--chat ([0-9a-f]+) --request ([0-9a-f]+)", hint).groups()
        return ["--chat", tag, "--request", request]

    def mark_process(self, args):
        return subprocess.run(fixture.PY + [str(fixture.ROUTER), "usage", "mark", *args],
                              env=self.env, cwd=self.project, capture_output=True, timeout=30)

    def test_truncated_transcript_never_marks_previous_request(self):
        previous = self.work(fixture.QUERY, "invoice-reader")
        meal = "Plan vegetarian dinners for a family."
        self.prompt(meal)
        self.stop(self.transcript(meal, [{"type": "assistant", "message": {"content": "x" * 3_200_000}}]))
        target = self.mark_args()
        self.assertNotEqual(target[-1], previous)
        failed = self.mark_process(["bad", *target])
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(json.loads(failed.stdout)["error"], "request_not_recorded")
        self.assertFalse(any("fb" in e for e in self.log()))

    def test_delayed_command_correction_undo_and_conversation_scope(self):
        first = self.work(fixture.QUERY, "invoice-reader")
        args = self.mark_args("The last skill choice was wrong.")
        self.work("Plan vegetarian dinners for a family.", "meal-planner")
        self.assertEqual(args[-1], first)
        for value in ("bad", "bad", "good"):
            self.assertEqual(self.router("usage", "mark", value, *args)["request"], first)
        self.assertEqual(self.router("usage")["verdicts"], {"good": 1})
        history = self.router("usage", "history", *args[:2])["requests"]
        self.assertIn("usage history --chat " + args[1], self.prompt("評価の履歴を見せて"))
        self.assertEqual([r["id"] for r in history][1], first)
        self.assertEqual(history[1]["verdicts"], [{"fb": "good"}])
        self.assertIsInstance(history[1]["time"], int)
        self.assertNotIn(fixture.QUERY, str(history))
        self.assertNotEqual(self.mark_process(["bad", "--chat", "1122334455", "--request", first]).returncode, 0)
        self.router("usage", "mark", "clear", *args)
        self.assertEqual(self.router("usage")["verdicts"], {})

    def test_old_search_launcher_cannot_break_issued_feedback_command(self):
        first = self.work(fixture.QUERY, "invoice-reader")
        args = self.mark_args("今のスキルは合っていませんでした")
        self.router("permissions", "on")
        env = self.router("environment")
        mark = Path(env["feedback_launcher"]["path"])
        self.assertTrue(mark.is_file())
        self.assertEqual(env["feedback_launcher"]["version"], env["current"]["version"])
        self.assertIn("--mark *", str(self.router("permissions", "status")["rules"]))
        Path(env["search_launcher"]["path"]).write_text("raise SystemExit(2)\n")
        saved = subprocess.run(fixture.PY + [str(mark), "--mark", "bad", *args], env=self.env,
                               cwd=self.project, capture_output=True, check=True)
        self.assertEqual(json.loads(saved.stdout)["request"], first)
        # A request about skills is routed like any other; the verdict command it also gets is
        # only for a verdict, which the agent tells from the request.
        ctx = self.prompt("スキル選びの仕組みを説明して")
        self.assertIn("find.py", ctx)
        self.assertIn("評価でなければ実行しない", ctx)

    def test_json_encoded_mark_is_not_a_search_on_either_host(self):
        import runpy
        gap = runpy.run_path(str(fixture.CORE / "gap_log.py"))
        search = '"python" "' + (self.state / "find.py").as_posix() + '" '
        for suffix, expected in [('"some query"', True), ("--mark bad --chat abc", False)]:
            cmd = search + suffix
            for call in ({"type":"tool_use", "name":"Bash", "input":{"command":cmd}},
                         {"type":"function_call", "name":"exec_command", "arguments":json.dumps({"cmd":cmd})}):
                self.assertEqual(gap["_searched"](call), expected)

    def test_profile_matches_native_offers_index_permissions_and_diagnostics(self):
        self.skill(".claude", "default-only", "Calibrate greenhouse irrigation valves.")
        other = self.skill("profile-b", "irrigation-b", "Calibrate greenhouse irrigation valves.")
        env_b = dict(self.env, CLAUDE_CONFIG_DIR=str(self.home / "profile-b"))
        self.router("index", "prepare")
        self.router("index", "prepare", env=env_b)
        query = "Calibrate greenhouse irrigation valves."
        self.assertNotIn("irrigation-b", str(self.router("index", "find", query)))
        hits = self.router("index", "find", query, env=env_b)["candidates"]
        self.assertEqual(hits[0]["name"], "irrigation-b")
        self.assertNotIn("default-only", str(hits))
        self.hook({"hook_event_name":"UserPromptSubmit", "prompt":query}, env=env_b)
        self.prompt(query, codex=True)
        report = self.router("environment", env=env_b)
        self.assertIn(str(other.parent.parent.resolve()), report["indexed_roots"])
        self.assertNotEqual(report["last_observed_hosts"]["claude-code"]["index"], report["last_observed_hosts"]["codex"]["index"])
        rules = self.router("permissions", "on", env=env_b)["rules"]
        self.assertIn("Read(~/profile-b/skills/**)", rules)
        self.assertNotIn("Read(~/.claude/skills/**)", rules)

    def test_alias_is_recorded_under_the_declared_name_in_both_reports(self):
        import runpy
        md = self.home / ".agents/skills/custom folder/SKILL.md"
        md.parent.mkdir()
        query = "Prune orchard fruit trees and train their branches."
        md.write_text("---\nname: orchard-pruner\ndescription: "+query+"\n---\n")
        self.prompt(query)
        calls = self.use("Read", {"file_path": str(md.resolve())})
        self.stop(self.transcript(query, calls))
        entry = self.log()[-1]
        self.assertIn("orchard-pruner", entry["o"])
        self.assertEqual(entry["u"], ["orchard-pruner"])
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        import os
        with patch.dict(os.environ, self.env):
            suggest = runpy.run_path(str(fixture.PLUGIN / "skills/skill-suggest/suggest.py"))
            sessions = self.home / ".claude/projects/test"
            sessions.mkdir(parents=True)
            now = datetime.now(timezone.utc)
            (sessions / "a.jsonl").write_text(json.dumps(dict(calls[0], timestamp=now.isoformat())))
            _, used = suggest["read_history"](now - timedelta(days=1), [1000000],
                                              [{"name":"orchard-pruner", "path":str(md.resolve())}])
            self.assertEqual(set(used), {"orchard-pruner"})

    def test_activation_warms_local_index_and_features(self):
        info = self.router("project", "on")["preparation"]
        self.assertEqual(info["indexed"], 3)
        self.assertGreaterEqual(info["seconds"], 0)
        self.assertTrue((self.state / "skill-features-v5.json").is_file())
        self.assertIsNone(self.router("index", "prepare")["walked"])
        self.assertFalse((self.state / "skill-keywords.json").exists())
