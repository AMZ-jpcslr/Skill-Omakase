"""Fixes from the 1.0.0 review: the opt-out holds for the turn's to-do list, manual-only skills are
never offered, the search command runs in the agent's shell and can be allowed in Claude Code,
records are removed when turned off or past their keep period, a refused or existence-only read is
not a use, and conversations working at the same time neither lose records nor make keywords twice."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/skill-omakase"
CORE = PLUGIN / "skills/skill-omakase-settings"
ROUTER = CORE / "router.py"
PY = [sys.executable, "-I", "-B", "-X", "utf8"]
QUERY = "Extract tables from invoice PDFs."


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home, self.project = base / "home", base / "project"
        (self.project / ".git").mkdir(parents=True)
        self.state = self.home / ".skill-omakase"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("SKILL_OMAKASE_", "SKILL_ROUTER_", "CLAUDE_", "CODEX_"))
                    and k != "PLUGIN_ROOT"}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), CLAUDE_PLUGIN_ROOT=str(PLUGIN),
                        CLAUDE_CONFIG_DIR=str(self.home / ".claude"), CODEX_HOME=str(self.home / ".codex"),
                        SKILL_OMAKASE_NO_AUTO_KEYWORDS="1")
        self.skill(".agents", "invoice-reader", QUERY)
        self.skill(".agents", "meal-planner", "Plan a vegetarian menu.")
        self.skill(".agents", "weather-map", "Render weather radar plots.")
        self.router("project", "on")

    def tearDown(self):
        self.tmp.cleanup()

    def skill(self, root, name, description, extra=""):
        md = self.home / root / "skills" / name / "SKILL.md"
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(f"---\nname: {name}\ndescription: {description}\n{extra}---\n", encoding="utf-8")
        return md

    def router(self, *args, env=None):
        r = subprocess.run(PY + [str(ROUTER), *args], env=env or self.env, cwd=self.project,
                           capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        out = r.stdout.decode()
        return json.loads(out) if out.strip().startswith("{") else out

    def hook(self, event, *args, codex=False, env=None):
        e = dict(env or self.env)
        if codex:
            e["PLUGIN_ROOT"] = str(PLUGIN)
        event = dict({"cwd": str(self.project), "session_id": "s1"}, **event)
        r = subprocess.run(PY + [str(PLUGIN / "hooks/run_hook.py"), *args], input=json.dumps(event).encode(),
                           env=e, cwd=self.project, capture_output=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        return json.loads(r.stdout)

    def context(self, out):
        return out.get("hookSpecificOutput", {}).get("additionalContext", "")

    def prompt(self, text, codex=False, session="s1"):
        return self.context(self.hook({"hook_event_name": "UserPromptSubmit", "prompt": text, "session_id": session}, codex=codex))


class OptOutAndManualSkills(Base):
    def test_opt_out_holds_for_the_to_do_list_of_the_same_turn(self):
        self.router("index", "refresh")
        self.assertFalse(self.prompt("請求書PDFの表を抽出して。\n今回はスキルを使わないで。"))
        todo = {"hook_event_name": "PostToolUse", "tool_name": "TaskCreate", "tool_input": {"subject": QUERY}}
        self.assertFalse(self.context(self.hook(todo)))
        # The next request without the opt-out offers candidates again, to-do list included.
        self.assertTrue(self.prompt("Plan a vegetarian menu for the week."))
        self.assertIn("invoice-reader", self.context(self.hook(todo)))

    def test_claude_manual_only_skill_is_not_offered(self):
        self.skill(".claude", "manual-invoice", QUERY, "disable-model-invocation: true\n")
        for codex in (False, True):
            self.assertNotIn("manual-invoice", self.prompt(QUERY, codex=codex))

    def test_codex_manual_only_skill_is_not_offered(self):
        md = self.skill(".agents", "manual-invoice", QUERY)
        (md.parent / "agents").mkdir()
        (md.parent / "agents/openai.yaml").write_text(
            "interface:\n  display_name: x\npolicy:\n  # manual\n  allow_implicit_invocation: false\n", encoding="utf-8")
        for codex in (True, False):
            self.assertNotIn("manual-invoice", self.prompt(QUERY, codex=codex))
        found = self.router("index", "find", QUERY)
        self.assertNotIn("manual-invoice", json.dumps(found))
        # Turning it back on is picked up on the next prompt.
        time.sleep(0.05)
        (md.parent / "agents/openai.yaml").write_text("policy:\n  allow_implicit_invocation: true\n", encoding="utf-8")
        self.router("index", "refresh")
        self.assertIn("manual-invoice", self.prompt(QUERY, codex=True))


class UpgradeKeepsKeywords(Base):
    def test_keywords_made_before_the_index_format_change_are_kept(self):
        self.router("index", "refresh")
        idx = self.state / "skill-index-v5.json"
        rows = json.loads(idx.read_text(encoding="utf-8"))["records"]
        recs = {r["path"]: {"stamp": r["stamp"], "keywords": ["請求書"], "requests": ["請求書を読んで"], "asked": "8+kind",
                            "kind": "task"} for r in rows}
        (self.state / "skill-keywords.json").write_text(json.dumps({"version": 1, "records": recs}), encoding="utf-8")
        # An index written by 1.0.0 (format 3): the next refresh reads every row again, and the
        # keywords stay tied to the same SKILL.md stamps, so nothing has to be made again.
        old = json.loads(idx.read_text(encoding="utf-8"))
        old["version"] = 3
        for r in old["records"]:
            r.pop("mstamp", None)
        idx.write_text(json.dumps(old), encoding="utf-8")
        self.router("index", "refresh")
        # Loaded in this process: with the test's HOME, so it reads the test's index, not the user's.
        with unittest.mock.patch.dict(os.environ, self.env, clear=True):
            L = runpy.run_path(str(CORE / "local_index.py"))
            self.assertEqual(L["untranslated"](), 0)


class SearchCommand(Base):
    def command(self, codex=False):
        text = self.prompt("請求書を照合してください。", codex=codex)
        m = re.search(r'(?:& )?"[^"\n]+" "[^"\n]+find\.py" "<task>"', text)
        self.assertIsNotNone(m, text[:600])
        return m[0]

    def test_command_is_stable_and_runs(self):
        cmd = self.command()
        self.assertFalse(cmd.startswith("&"))
        self.assertIn(self.state.as_posix() + "/find.py", cmd)
        parts = re.findall(r'"([^"]+)"', cmd)
        r = subprocess.run([parts[0], parts[1], QUERY], env=self.env, cwd=self.project, capture_output=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["candidates"][0]["name"], "invoice-reader")

    def test_codex_on_windows_gets_the_powershell_call_operator(self):
        F = runpy.run_path(str(CORE / "find_command.py"))
        self.assertEqual(F["powershell"]("codex"), os.name == "nt")
        self.assertFalse(F["powershell"]("claude-code"))

    @unittest.skipUnless(os.name == "nt", "PowerShell on Windows")
    def test_generated_command_runs_in_powershell(self):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("no PowerShell")
        cmd = self.command(codex=True)
        self.assertTrue(cmd.startswith("& "))
        r = subprocess.run([shell, "-NoProfile", "-Command", cmd.replace("<task>", QUERY)],
                           env=self.env, cwd=self.project, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace")[:400])
        self.assertTrue(json.loads(r.stdout)["candidates"])

    def test_permissions_on_and_off_keep_the_users_rules(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"model": "x", "permissions": {"allow": ["Bash(ls *)"], "deny": ["Read(./.env)"]}}), encoding="utf-8")
        self.assertEqual(self.router("permissions", "status")["permissions"], "off")
        on = self.router("permissions", "on")
        d = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(d["model"], "x")
        self.assertEqual(d["permissions"]["deny"], ["Read(./.env)"])
        allow = d["permissions"]["allow"]
        self.assertEqual(allow[0], "Bash(ls *)")
        self.assertIn("Read(~/.agents/skills/**)", allow)
        bash = [r for r in allow if r.startswith('Bash("')]
        self.assertEqual(len(bash), 2)
        self.assertIn('mark.py" --mark *)', bash[1])
        self.assertIn('find.py" *)', bash[0])
        self.assertEqual(self.router("permissions", "status")["permissions"], "on")
        # The hook's command is the one the rule allows.
        cmd = self.command()
        self.assertTrue(bash[0].startswith("Bash(" + cmd.rsplit(" ", 1)[0] + " "), (bash[0], cmd))
        self.router("permissions", "off")
        d = json.loads(settings.read_text(encoding="utf-8"))
        self.assertEqual(d["permissions"]["allow"], ["Bash(ls *)"])
        self.assertEqual(sorted(on["added"]), sorted(set(allow) - {"Bash(ls *)"}))

    def test_permissions_off_leaves_no_empty_list(self):
        settings = self.home / ".claude/settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"model": "x"}), encoding="utf-8")
        self.router("permissions", "on")
        self.router("permissions", "off")
        self.assertEqual(json.loads(settings.read_text(encoding="utf-8")), {"model": "x"})

    def test_a_folder_outside_home_gets_an_absolute_rule(self):
        F = runpy.run_path(str(CORE / "find_command.py"))
        self.assertEqual(F["_path_rule"](Path.home() / ".agents/skills"), "Read(~/.agents/skills/**)")
        if os.name == "nt":
            self.assertEqual(F["_path_rule"](Path("D:/Skills/x")), "Read(//d/Skills/x/**)")
        else:
            self.assertEqual(F["_path_rule"](Path("/opt/skills")), "Read(//opt/skills/**)")


class Records(Base):
    def transcript(self, prompt, records):
        path = self.home / f"t{time.time_ns()}.jsonl"
        recs = [{"type": "user", "message": {"role": "user", "content": prompt}}, *records]
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs), encoding="utf-8")
        return path

    def stop(self, path, session="s1", env=None):
        return self.hook({"hook_event_name": "Stop", "session_id": session, "transcript_path": str(path),
                          "stop_hook_active": False}, "stop", env=env)

    def log(self, name="usage.jsonl"):
        p = self.state / name
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []

    def use(self, tool, inp, result_error=False, tid="t1"):
        out = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": tool, "input": inp}]}}]
        out.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                    "is_error": result_error, "content": "denied" if result_error else "ok"}]}})
        return out

    def test_refused_read_and_existence_check_are_not_uses(self):
        self.router("index", "refresh")
        md = (self.home / ".agents/skills/invoice-reader/SKILL.md").as_posix()
        cases = [
            (self.use("Read", {"file_path": md}, result_error=True), "passed_over"),
            (self.use("Bash", {"command": f"test -f {md} && echo yes"}), "passed_over"),
            (self.use("Bash", {"command": f"ls {md}"}), "passed_over"),
            (self.use("Glob", {"pattern": "**/SKILL.md", "path": md}), "passed_over"),
            (self.use("Read", {"file_path": md}), "hit"),
            (self.use("Bash", {"command": f"test -f {md} && cat {md}"}), "hit"),
        ]
        for i, (recs, want) in enumerate(cases):
            text = QUERY + f" Case {i}."
            self.prompt(text)
            self.stop(self.transcript(text, recs))
            self.assertEqual(self.log()[-1]["r"], want, (i, recs))

    def test_record_off_removes_the_notes_of_what_was_used(self):
        self.router("index", "refresh")
        self.prompt(QUERY)
        reply = {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done.\n\nSkill Omakase: invoice-reader（請求書の表の抜き出し）"}]}}
        self.hook({"hook_event_name": "Stop", "session_id": "s1", "stop_hook_active": False,
                   "transcript_path": str(self.transcript(QUERY, [reply])),
                   "last_assistant_message": "Done.\n\nSkill Omakase: invoice-reader（請求書の表の抜き出し）"}, "stop")
        notes = list((self.state / "sessions").glob("*.json"))
        self.assertTrue(any("last_picks" in n.read_text(encoding="utf-8") for n in notes))
        self.router("record", "off")
        for n in (self.state / "sessions").glob("*.json"):
            self.assertNotIn("請求書", n.read_text(encoding="utf-8"))
            self.assertNotIn("last_picks", n.read_text(encoding="utf-8"))
        self.assertFalse((self.state / "usage.jsonl").exists())

    def test_lines_past_the_keep_period_are_removed_even_in_a_small_file(self):
        self.router("index", "refresh")
        old = (date.today() - timedelta(days=181)).isoformat()
        (self.state / "usage.jsonl").write_text(json.dumps(
            {"d": old, "h": "codex", "id": "old1", "o": [], "u": [], "n": [], "r": "no_candidates", "w": ["古い語"]},
            ensure_ascii=False) + "\n", encoding="utf-8")
        (self.state / "no-fit.jsonl").write_text(json.dumps({"d": old, "h": "codex", "w": ["古い語"]}, ensure_ascii=False) + "\n",
                                                  encoding="utf-8")
        # Any end of turn in an active folder removes them, whether or not it adds a line.
        self.stop(self.transcript("ありがとう", []))
        for name in ("usage.jsonl", "no-fit.jsonl"):
            self.assertNotIn("古い語", (self.state / name).read_text(encoding="utf-8"), name)

    def test_conversations_ending_together_each_get_their_line(self):
        self.router("index", "refresh")
        n = 12
        paths = []
        for i in range(n):
            text = QUERY + f" Batch {i}."
            self.prompt(text, session=f"c{i}")
            paths.append(self.transcript(text, self.use("Read", {"file_path": (self.home / ".agents/skills/invoice-reader/SKILL.md").as_posix()}, tid=f"x{i}")))
        with ThreadPoolExecutor(n) as pool:
            list(pool.map(lambda i: self.stop(paths[i], session=f"c{i}"), range(n)))
        self.assertEqual(len(self.log()), n)
        # A turn that ends twice is still one line.
        self.stop(paths[0], session="c0")
        self.assertEqual(len(self.log()), n)


class KeywordsOnce(Base):
    def test_two_first_prompts_at_once_make_keywords_once(self):
        for i in range(8):
            self.skill(".agents", f"extra-{i}", f"Extra skill number {i} for testing.")
        count = self.home / "calls.txt"
        fake = self.home / "fake_kw.py"
        fake.write_text("import json,re,sys,time\n"
                        f"open({str(count)!r},'a').write('x')\n"
                        "ids=[int(x) for x in re.findall(r'\"id\": (\\d+)',sys.stdin.read())]\n"
                        "time.sleep(1.0)\n"
                        "print(json.dumps({'skills':[{'id':i,'keywords':['請求書'],'requests':['請求書を読んで']} for i in ids]}))\n",
                        encoding="utf-8")
        env = dict(self.env, SKILL_OMAKASE_KEYWORD_CMD=f'"{sys.executable}" -I "{fake}"')
        env.pop("SKILL_OMAKASE_NO_AUTO_KEYWORDS")
        self.router("index", "refresh", env=env)
        # Two keyword jobs started at the same moment, as two first prompts would start them.
        jobs = [subprocess.Popen(PY + [str(CORE / "auto_index.py"), "keywords", json.dumps([1.0, "x"])],
                                 env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(2)]
        for j in jobs:
            j.wait(timeout=120)
        self.assertEqual(count.read_text(), "x", "keywords were written by two runs")
        self.assertFalse((self.state / "skill-auto-keywords.lock").exists())


if __name__ == "__main__":
    unittest.main()
