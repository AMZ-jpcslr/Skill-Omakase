"""The index follows skill folders on its own: only changed folders are walked, no model call in the hook."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/skill-omakase"
CORE = PLUGIN / "skills/skill-omakase-settings"
BLANK = {"all_projects": False, "folderless": False, "projects": []}
FAKE = ("import json,sys,re,time\n"
        "ids=[int(x) for x in re.findall(r'\"id\": (\\d+)',sys.stdin.read())]\n"
        "time.sleep(float(sys.argv[1]) if len(sys.argv)>1 else 0)\n"
        "print(json.dumps({'skills':[{'id':i,'keywords':['お詫び'],'requests':['お詫びメールを書いて'],'kind':'writing'} for i in ids]}))\n")


def write_skill(base, name, description):
    p = base / name / "SKILL.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\nname: {name}\ndescription: {description}\n---\nbody\n", encoding="utf-8")
    return p


class AutoIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.skills = self.home / ".agents/skills"
        self.skills.mkdir(parents=True)
        self.state = self.home / ".skill-omakase"
        self.saved = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "SKILL_OMAKASE_STATE_DIR")}
        os.environ.update(HOME=str(self.home), USERPROFILE=str(self.home), SKILL_OMAKASE_STATE_DIR=str(self.state))
        for i in range(30):
            write_skill(self.skills, f"filler-{i:02d}", f"Work with tool {i}: setup and reporting.")
        self.L = runpy.run_path(str(CORE / "local_index.py"))
        self.A = runpy.run_path(str(CORE / "auto_index.py"))

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def names(self):
        return sorted(r["name"] for r in self.L["read_json"](self.L["INDEX"], {})["records"])

    def test_first_use_builds_the_index(self):
        self.assertEqual(self.A["check"](self.L)["walked"], "whole")
        self.assertEqual(len(self.names()), 30)
        self.assertIsNone(self.A["check"](self.L)["walked"])

    def test_linked_rules_cover_descendants_and_skip_content_only_edits(self):
        external = Path(self.tmp.name).resolve() / "outside"
        targets = [(external / "alpha", True), (external / "alpha/child", True),
                   (external / "alpha/note.md", False), (external / "standalone.md", False),
                   (self.skills.resolve() / "local", True)]
        rows = [{"real": str(p / "SKILL.md" if folder else p), "real_dir": folder} for p, folder in targets]
        self.assertEqual(self.L["linked_reads"](rows), [(external / "alpha", True),
                                                       (external / "standalone.md", False)])
        self.A["check"](self.L, prepare_only=True)
        source = write_skill(self.skills, "filler-03", "A different description.")
        real_run_path = runpy.run_path
        def check_module(path, *args, **kwargs):
            self.assertNotEqual(Path(path).name, "find_command.py", "unexpected permissions sync")
            return real_run_path(path, *args, **kwargs)
        with patch.object(runpy, "run_path", side_effect=check_module):
            result = self.A["check"](self.L, prepare_only=True)
        self.assertEqual(result["walked"], [source.parent.name])

    def test_unchanged_folders_write_nothing(self):
        self.A["check"](self.L)
        auto = self.state / "skill-auto-v5.json"
        before = (auto.stat().st_mtime_ns, self.L["INDEX"].stat().st_mtime_ns)
        time.sleep(0.02)
        self.A["check"](self.L)
        self.assertEqual(before, (auto.stat().st_mtime_ns, self.L["INDEX"].stat().st_mtime_ns))

    def test_added_and_removed_skills_walk_only_their_folders(self):
        self.A["check"](self.L)
        write_skill(self.skills, "apology-letters", "Write apology emails to clients.")
        self.assertEqual(self.A["check"](self.L)["walked"], ["apology-letters"])
        self.assertIn("apology-letters", self.names())
        for f in (self.skills / "filler-03").iterdir():
            f.unlink()
        (self.skills / "filler-03").rmdir()
        self.assertEqual(self.A["check"](self.L)["walked"], ["filler-03"])
        self.assertNotIn("filler-03", self.names())
        self.assertEqual(len(self.names()), 30)

    def _times_move_when_walked(self):
        """Like NTFS, where the folder times a listing shows catch up only once a folder has
        been read: every folder the walk reads reports a later time afterwards."""
        scan = self.L["scan"]

        def moving(rts, index, changed=None):
            out = scan(rts, index, changed=changed)
            for root in rts:
                names = None if changed is None else changed.get(str(root), set())
                for d in Path(root).iterdir():
                    if d.is_dir() and (names is None or d.name in names):
                        t = d.stat().st_mtime + 5
                        os.utime(d, (t, t))
            return out
        self.L["scan"] = moving

    def test_times_that_move_on_reading_do_not_cause_rewalks(self):
        self._times_move_when_walked()
        self.assertEqual(self.A["check"](self.L)["walked"], "whole")
        auto = self.state / "skill-auto-v5.json"
        before = (auto.stat().st_mtime_ns, self.L["INDEX"].stat().st_mtime_ns)
        time.sleep(0.02)
        self.assertIsNone(self.A["check"](self.L)["walked"])
        self.assertEqual(before, (auto.stat().st_mtime_ns, self.L["INDEX"].stat().st_mtime_ns))
        write_skill(self.skills, "apology-letters", "Write apology emails to clients.")
        self.assertEqual(self.A["check"](self.L)["walked"], ["apology-letters"])
        self.assertIsNone(self.A["check"](self.L)["walked"])

    def test_folder_added_during_a_walk_is_walked_next_time(self):
        self.A["check"](self.L)
        scan = self.L["scan"]

        def adding(rts, index, changed=None):
            out = scan(rts, index, changed=changed)
            if not (self.skills / "late-one").exists():
                write_skill(self.skills, "late-one", "Arrives while the walk runs.")
            return out
        self.L["scan"] = adding
        write_skill(self.skills, "early-one", "Arrives before the walk.")
        self.assertEqual(self.A["check"](self.L)["walked"], ["early-one"])
        self.assertNotIn("late-one", self.names())
        self.assertEqual(self.A["check"](self.L)["walked"], ["late-one"])
        self.assertIn("late-one", self.names())

    def test_skill_in_a_new_root_is_found(self):
        self.A["check"](self.L)
        write_skill(self.home / ".claude/skills", "native-one", "Native skill.")
        self.assertEqual(self.A["check"](self.L)["walked"], "whole")
        self.assertIn("native-one", self.names())

    def test_edit_seen_while_routing_is_reread(self):
        self.A["check"](self.L)
        p = self.skills / "filler-05/SKILL.md"
        folder_time = (self.skills / "filler-05").stat().st_mtime_ns
        with p.open("a", encoding="utf-8") as f:  # an edit in place leaves the folder time alone
            f.write("more\n")
        os.utime(p.parent, ns=(folder_time, folder_time))
        # The SKILL.md's own time shows the edit on the next prompt.
        self.assertEqual(self.A["check"](self.L)["walked"], ["filler-05"])
        self.assertIsNone(self.A["check"](self.L)["walked"])
        # A path the routing saw is reread as well.
        self.assertEqual(self.A["check"](self.L, [str(p)])["walked"], ["filler-05"])
        row = next(r for r in self.L["read_json"](self.L["INDEX"], {})["records"] if r["name"] == "filler-05")
        self.assertEqual(row["stamp"][1], p.stat().st_size)

    def test_stale_path_spelled_differently_from_its_root(self):
        self.A["check"](self.L)
        real = self.skills / "filler-07"
        alias = Path(self.tmp.name) / "alias"
        try:
            os.symlink(self.home, alias, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("cannot make a link here")
        p = alias / ".agents/skills/filler-07/SKILL.md"
        with (real / "SKILL.md").open("a", encoding="utf-8") as f:
            f.write("more\n")
        self.assertEqual(self.A["check"](self.L, [str(p)])["walked"], ["filler-07"])

    def link(self, target, alias):
        try:
            os.symlink(target, alias, target_is_directory=target.is_dir())
        except (OSError, NotImplementedError):
            self.skipTest("cannot make a link here")

    def test_linked_skill_folders_are_indexed_and_followed(self):
        outside = Path(self.tmp.name) / "repo"
        write_skill(outside, "linked-writer", "Polish business letters.")
        write_skill(outside / "linked-writer", "nested-helper", "Check letter tone.")
        self.link(outside / "linked-writer", self.skills / "linked-writer")
        # A link back up the tree, a second link to the same folder and a broken link are not walked.
        self.link(self.skills, self.skills / "loop")
        self.link(outside / "linked-writer", self.skills / "again")
        self.link(outside / "gone", self.skills / "broken")
        self.link(self.home, self.skills / "home")
        self.A["check"](self.L)
        rows = self.L["read_json"](self.L["INDEX"], {})["records"]
        found = {r["name"]: r["path"] for r in rows}
        self.assertEqual(len(rows), 32)
        # Offered by the path it was reached by (the root is spelled out in full, as on Windows a
        # short 8.3 temp folder name is), not by where the link points.
        self.assertEqual(found["linked-writer"], str(self.skills.resolve() / "linked-writer" / "SKILL.md"))
        self.assertIn("nested-helper", found)
        # An edit in the linked folder is noticed with the next prompt.
        time.sleep(0.02)
        write_skill(outside, "linked-writer", "Polish and proofread business letters.")
        self.assertIn("linked-writer", self.A["check"](self.L)["walked"])
        self.assertIn("proofread", next(r["description"] for r in self.L["read_json"](self.L["INDEX"], {})["records"]
                                        if r["name"] == "linked-writer"))

    def test_linked_skill_file_is_indexed(self):
        outside = Path(self.tmp.name) / "notes"
        source = write_skill(outside, "kept-elsewhere", "Summarise meeting notes.")
        (self.skills / "kept-elsewhere").mkdir()
        self.link(source, self.skills / "kept-elsewhere" / "SKILL.md")
        self.A["check"](self.L)
        self.assertIn("kept-elsewhere", self.names())

    def test_daily_walk_and_format_change_walk_whole(self):
        self.A["check"](self.L)
        self.assertEqual(self.A["check"](self.L, now=time.time() + 2 * 86400)["walked"], "whole")
        # A plugin update that changes the index format rereads every skill once.
        auto = self.state / "skill-auto-v5.json"
        self.L["write_json"](auto, dict(json.loads(auto.read_text(encoding="utf-8")), format=self.L["FORMAT"] - 1))
        self.assertEqual(self.A["check"](self.L)["walked"], "whole")
        self.assertIsNone(self.A["check"](self.L)["walked"])

    def test_keywords_are_not_started_when_turned_off(self):
        self.assertNotIn("keywords", self.A["check"](self.L))
        with patch.dict(os.environ, {"SKILL_OMAKASE_KEYWORD_CMD": "unused"}):
            os.environ.pop("SKILL_OMAKASE_NO_AUTO_KEYWORDS")
            (self.state / "settings.json").write_text(json.dumps({**BLANK, "auto_keywords": False}), encoding="utf-8")
            self.assertNotIn("keywords", self.A["check"](self.L))
            self.assertFalse(self.A["status"](self.L)["keywords_auto"])

    def test_remove_extra_root_by_its_original_spelling_after_removal(self):
        from contextlib import redirect_stdout
        from io import StringIO
        extra = self.home / "extra"
        extra.mkdir()
        spelling = self.skills / ".." / ".." / "extra"
        with redirect_stdout(StringIO()):
            self.L["command"](["add-root", str(spelling)])
            self.assertEqual(self.L["roots"](), [extra.resolve()])
            extra.rmdir()
            self.L["command"](["remove-root", str(spelling)])
            self.assertEqual(self.L["roots"](), [])

    def test_nested_personal_and_system_skills_with_noncanonical_home(self):
        spelled = self.skills / ".." / ".."
        native = self.home / ".claude/skills"
        nested = write_skill(native / "pack", "my-skill", "Use a nested native skill.")
        external = write_skill(self.skills, "my-skill", "Another copy of this skill.")
        write_skill(self.home / ".codex/skills/.system", "system-skill", "Use a system skill.")
        os.environ.update(HOME=str(spelled), USERPROFILE=str(spelled))
        L = runpy.run_path(str(CORE / "local_index.py"))
        L["scan"](L["DEFAULT"], L["INDEX"])
        rows = L["read_json"](L["INDEX"], {})["records"]
        self.assertIn("system-skill", {r["name"] for r in rows})
        copies = [{"name": "my-skill", "path": str(p.resolve())} for p in (external, nested)]
        self.assertEqual(L["one_per_name"](copies), [copies[0]])
        native_root=(spelled / ".claude/skills").resolve()
        self.assertFalse(L["claude_native"](copies[1], native_root))
        direct=write_skill(native, "my-skill", "Direct personal skill.")
        self.assertTrue(L["claude_native"](copies[1], native_root))
        winner={"name":"my-skill","path":str(direct.resolve())}
        self.assertEqual(L["one_per_name"](copies+[winner]), [winner])

    def test_find_checks_indexed_names_and_canonical_paths(self):
        from unittest.mock import patch
        path = self.skills / "filler-00/SKILL.md"
        good = {"name": "filler-00", "path": str(path.resolve()), "description": "Reporting"}
        candidates = [dict(good, name="bad name"),
                      dict(good, path=str(path.parent / ".." / path.parent.name / path.name)), good]
        find = self.L["find"]
        with patch.dict(find.__globals__, scored=lambda *args: [(1, r) for r in candidates]):
            self.assertEqual([r["name"] for r in find("reporting")], ["filler-00"])

    def test_changed_target_can_start_immediately_after_success(self):
        from unittest.mock import patch
        self.L["write_json"](self.L["KEYWORDS"], {"version": 1, "records": {}})
        check = self.A["check"]
        with patch.dict(check.__globals__, spawn_keywords=lambda want: "started"), \
                patch.dict(os.environ, {"SKILL_OMAKASE_KEYWORD_CMD": "unused"}):
            os.environ.pop("SKILL_OMAKASE_NO_AUTO_KEYWORDS")
            self.assertEqual(check(self.L, now=10000)["keywords"], "started")
            state, worker = self.A["_paths"](self.L)
            attempted = self.L["read_json"](state, {})
            target = [attempted["changed"], attempted["kw_code"]]
            self.L["write_json"](worker, {"done_for": target})
            write_skill(self.skills, "new-tool", "Prepare reports.")
            self.assertEqual(check(self.L, now=10600)["keywords"], "started")
            write_skill(self.skills, "another-tool", "Create receipts.")
            self.assertNotIn("keywords", check(self.L, now=10601))
            self.L["write_json"](worker, {"done_for": None, "unavailable": False})
            self.assertNotIn("keywords", check(self.L, now=14199))
            self.assertEqual(check(self.L, now=14200)["keywords"], "started")
            self.L["write_json"](worker, {"done_for": None, "unavailable": True})
            self.assertNotIn("keywords", check(self.L, now=14200+3600))
            self.assertEqual(check(self.L, now=14200+86400)["keywords"], "started")


    def test_keywords_run_in_the_background_for_new_skills(self):
        # Once the user has made keywords, a new skill gets them without being asked again.
        fake = Path(self.tmp.name) / "fake_keywords.py"
        fake.write_text("import json,sys,re\n"
                        "ids=[int(x) for x in re.findall(r'\"id\": (\\d+)',sys.stdin.read())]\n"
                        "print(json.dumps({'skills':[{'id':i,'keywords':['お詫び'],'requests':['お詫びメールを書いて']} for i in ids]}))\n",
                        encoding="utf-8")
        os.environ["SKILL_OMAKASE_KEYWORD_CMD"] = f'"{sys.executable}" -I "{fake}"'
        no_auto = os.environ.pop("SKILL_OMAKASE_NO_AUTO_KEYWORDS", None)
        try:
            self.L["write_json"](self.L["KEYWORDS"], {"version": 1, "records": {}})
            self.assertEqual(self.A["check"](self.L).get("keywords"), "started")
            kw_state = self.state / "skill-auto-keywords-v5.json"
            for _ in range(300):
                if kw_state.exists():
                    break
                time.sleep(0.1)
            done = json.loads(kw_state.read_text(encoding="utf-8"))
            self.assertEqual(done.get("keywords_written"), 30, done)
            self.assertEqual(len(json.loads(self.L["KEYWORDS"].read_text(encoding="utf-8"))["records"]), 30)
            # Caught up: nothing is started again until a skill changes.
            self.assertNotIn("keywords", self.A["check"](self.L, now=time.time() + 2 * 3600))
        finally:
            os.environ.pop("SKILL_OMAKASE_KEYWORD_CMD", None)
            if no_auto is not None:
                os.environ["SKILL_OMAKASE_NO_AUTO_KEYWORDS"] = no_auto


class FirstInstallKeywords(unittest.TestCase):
    """Keywords start with the first routed prompt after install, with no command, and the user
    is told that they started, how far they are, and when they are done."""

    setUp = AutoIndex.setUp
    tearDown = AutoIndex.tearDown

    def env(self, delay=0, **extra):
        fake = Path(self.tmp.name) / "fake_keywords.py"
        fake.write_text(FAKE, encoding="utf-8")
        env = {"SKILL_OMAKASE_KEYWORD_CMD": f'"{sys.executable}" -I "{fake}" {delay}', **extra}
        # Only these variables are put back afterwards (cleanups run after tearDown, which puts HOME back).
        saved = {k: os.environ.get(k) for k in (*env, "SKILL_OMAKASE_NO_AUTO_KEYWORDS")}
        os.environ.update(env)
        os.environ.pop("SKILL_OMAKASE_NO_AUTO_KEYWORDS", None)

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.addCleanup(restore)

    def wait_done(self):
        kw_state = self.state / "skill-auto-keywords-v5.json"
        prog = self.state / "skill-auto-keywords-progress-v5.json"
        for _ in range(600):
            # The run's last step is removing its progress file; until then it may still write here.
            if kw_state.exists() and not prog.exists():
                return json.loads(kw_state.read_text(encoding="utf-8"))
            time.sleep(0.1)
        self.fail("the keyword run did not finish")

    def test_first_prompt_starts_keywords_and_tells_the_user(self):
        for i in range(40):
            write_skill(self.skills, f"more-{i:02d}", f"Handle chore {i}.")
        self.env()
        self.assertFalse(self.L["KEYWORDS"].exists())
        first = self.A["check"](self.L)
        self.assertEqual(first.get("keywords"), "started")
        self.assertIn("70件", first["notice"])
        self.assertIn("検索語の自動作成をオフ", first["notice"])
        done = self.wait_done()
        self.assertEqual((done["keywords_written"], done["total"]), (70, 70), done)
        self.assertEqual(len(json.loads(self.L["KEYWORDS"].read_text(encoding="utf-8"))["records"]), 70)
        self.assertFalse((self.state / "skill-auto-keywords-progress-v5.json").exists())
        told = self.A["check"](self.L)
        self.assertIn("検索語ができました（70件）", told.get("notice", ""))
        self.assertNotIn("keywords", told)
        self.assertNotIn("notice", self.A["check"](self.L), "the end is told once")

    def test_a_few_new_skills_are_quiet(self):
        self.env()
        self.assertNotIn("notice", self.A["check"](self.L), "30 skills is below the size worth telling")
        self.wait_done()
        self.assertNotIn("notice", self.A["check"](self.L))

    def test_progress_is_shown_while_a_run_goes_on(self):
        self.env()
        now = time.time()
        self.L["write_json"](self.L["KEYWORDS"], {"version": 1, "records": {}})
        self.L["write_json"](self.state / "skill-auto-keywords-progress-v5.json",
                             {"pid": 1, "started": now - 60, "beat": now - 5, "done": 50, "total": 200})
        out = self.A["check"](self.L, now=now)
        self.assertEqual(out.get("keywords"), "running", "a run still reporting is not started twice")
        self.assertIn("50/200件", out["notice"])
        self.assertIn("あと約3分", out["notice"])
        self.assertEqual(self.A["status"](self.L)["keywords_running"]["done"], 50)
        # A run that stopped reporting long ago is taken as gone and started again.
        later = self.A["check"](self.L, now=now + 2 * 3600)
        self.assertEqual(later.get("keywords"), "started")
        self.wait_done()

    def test_no_model_command_is_told_once(self):
        self.env()
        os.environ.pop("SKILL_OMAKASE_KEYWORD_CMD")
        empty = Path(self.tmp.name) / "empty"
        empty.mkdir()
        with patch.dict(os.environ, {"PATH": str(empty), "CLAUDE_EXE": "", "CODEX_EXE": ""}):
            out = self.A["check"](self.L)
            self.assertEqual(out.get("keywords"), "unavailable")
            self.assertIn("claude か codex", out["notice"])
            again = self.A["check"](self.L, now=time.time() + 2 * 3600)
            self.assertNotIn("keywords", again, "looked for again only after a day")
            self.assertNotIn("notice", again)

    def test_turning_off_stops_a_run_between_batches(self):
        for i in range(170):
            write_skill(self.skills, f"more-{i:03d}", f"Handle chore {i}.")
        self.env(delay=0.5)
        self.A["check"](self.L)
        prog = self.state / "skill-auto-keywords-progress-v5.json"
        for _ in range(100):
            if prog.exists() and json.loads(prog.read_text(encoding="utf-8")).get("done"):
                break
            time.sleep(0.05)
        (self.state / "settings.json").write_text(json.dumps({**BLANK, "auto_keywords": False}), encoding="utf-8")
        done = self.wait_done()
        self.assertGreater(done["keywords_stopped"], 0, done)
        self.assertIsNone(done["done_for"], "a stopped run is not taken as finished")
        saved = json.loads(self.L["KEYWORDS"].read_text(encoding="utf-8"))["records"]
        self.assertEqual(len(saved), done["keywords_written"], "what was made before stopping is kept")
        self.assertNotIn("keywords", self.A["check"](self.L))


class KeywordBatches(unittest.TestCase):
    def test_progress_and_stop(self):
        K = runpy.run_path(str(CORE / "keywords.py"))
        rows = [{"path": f"s{i}/SKILL.md", "name": f"s{i}", "description": "d", "stamp": [1]} for i in range(100)]
        seen, asked = [], []

        def runner(prompt):
            ids = [json.loads(line)["id"] for line in prompt.splitlines() if line.startswith('{"id"')]
            asked.append(len(ids))
            return {"skills": [{"id": i, "keywords": ["語"], "requests": [], "kind": "task"} for i in ids]}

        saved, stats = K["update"](rows, {}, runner=runner, workers=1,
                                   progress=lambda keep, done, total: seen.append((done, total)),
                                   stop=lambda: len(asked) >= 2)
        self.assertEqual(seen, [(0, 100), (25, 100), (50, 100), (75, 100), (100, 100)])
        self.assertEqual((stats["keywords_written"], stats["keywords_stopped"], len(saved)), (50, 50, 50))


class HookBuildsIndex(unittest.TestCase):
    def test_hook_routes_a_skill_added_without_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, project = Path(tmp) / "home", Path(tmp) / "project"
            (project / ".git").mkdir(parents=True)
            state = home / ".skill-omakase"
            state.mkdir(parents=True)
            (state / "settings.json").write_text(json.dumps(
                {"all_projects": False, "folderless": False, "projects": [str(project.resolve())]}), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k not in ("PLUGIN_ROOT", "SKILL_OMAKASE_HOST", "SKILL_OMAKASE_STATE_DIR")}
            env.update(HOME=str(home), USERPROFILE=str(home), CLAUDE_PLUGIN_ROOT=str(PLUGIN))

            def hook():
                event = json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": str(project),
                                    "prompt": "README.md の日本語を自然に整えて。"})
                r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "hooks/run_hook.py")],
                                   input=event.encode(), capture_output=True, env=env, cwd=project, timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
                return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"]

            # Some unrelated skills, so the search has the word weights of a real install.
            for i, topic in enumerate(("sql queries", "slide decks", "unit tests", "invoice pdfs", "docker images",
                                       "email newsletters", "budget sheets", "react components", "git rebases",
                                       "terraform modules", "csv cleanup", "api clients", "logo vectors",
                                       "podcast audio", "seo audits", "chess openings", "recipe cards",
                                       "tax forms", "map tiles", "kubernetes manifests")):
                write_skill(home / ".agents/skills", f"filler-{i}", f"Work with {topic}.")
            self.assertNotIn("nihongo", hook())
            write_skill(home / ".agents/skills", "nihongo", "Japanese writing and Japanese proofreading; polish Japanese prose. 日本語の文章を自然に整える。")
            self.assertIn('"name": "nihongo"', hook())


class HookTellsTheUser(unittest.TestCase):
    def test_start_is_a_line_for_the_user_and_settings_turn_it_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, project = Path(tmp) / "home", Path(tmp) / "project"
            (project / ".git").mkdir(parents=True)
            fake = Path(tmp) / "fake_keywords.py"
            fake.write_text(FAKE, encoding="utf-8")
            for i in range(60):
                write_skill(home / ".agents/skills", f"chore-{i}", f"Handle chore {i}.")
            env = {k: v for k, v in os.environ.items()
                   if k not in ("PLUGIN_ROOT", "SKILL_OMAKASE_HOST", "SKILL_OMAKASE_STATE_DIR", "SKILL_OMAKASE_NO_AUTO_KEYWORDS")}
            env.update(HOME=str(home), USERPROFILE=str(home), CLAUDE_PLUGIN_ROOT=str(PLUGIN),
                       SKILL_OMAKASE_KEYWORD_CMD=f'"{sys.executable}" -I "{fake}"')
            router = [sys.executable, "-I", "-B", "-X", "utf8", str(CORE / "router.py")]
            subprocess.run(router + ["project", "on"], env=env, cwd=project, check=True, capture_output=True, timeout=30)

            def hook():
                event = json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": str(project),
                                    "prompt": "取引先へのお詫びメールを書いて。"})
                r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "hooks/run_hook.py")],
                                   input=event.encode(), capture_output=True, env=env, cwd=project, timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
                return json.loads(r.stdout)

            out = hook()
            self.assertIn("検索語づくりを裏で始めました", out.get("systemMessage", ""))
            self.assertNotIn("検索語づくり", json.dumps(out.get("hookSpecificOutput", {}), ensure_ascii=False))
            state = home / ".skill-omakase/skill-auto-keywords-v5.json"
            for _ in range(300):
                if state.exists():
                    break
                time.sleep(0.1)
            self.assertIn("検索語ができました（60件）", hook().get("systemMessage", ""))
            self.assertNotIn("systemMessage", hook())
            off = subprocess.run(router + ["auto-keywords", "off"], env=env, cwd=project, check=True,
                                 capture_output=True, text=True, timeout=30)
            self.assertIs(json.loads(off.stdout)["auto_keywords"], False)
            self.assertIn("hookSpecificOutput", hook(), "the saved setting is still a valid settings file")


if __name__ == "__main__":
    unittest.main()


class SameCodeOnBothHosts(unittest.TestCase):
    """Claude Code's plugin copy is a git checkout (CRLF on Windows) and Codex's comes from the
    release ZIP (LF). Both share ~/.skill-omakase, so the code stamps must not depend on line
    endings, or every switch between the two hosts looks like a new keyword/feature version."""

    def test_crlf_copy_gives_the_same_stamps(self):
        import shutil
        with tempfile.TemporaryDirectory() as t:
            crlf = Path(t) / "core"
            shutil.copytree(CORE, crlf)
            for f in crlf.glob("*.py"):
                f.write_bytes(f.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            code = lambda d: subprocess.run(
                [sys.executable, "-I", "-c",
                 "import runpy,sys;a=runpy.run_path(sys.argv[1]+'/auto_index.py');"
                 "l=runpy.run_path(sys.argv[1]+'/local_index.py');print(a['_keyword_code'](),l['FEATURE_KEY'])", str(d)],
                capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(code(CORE), code(crlf))
