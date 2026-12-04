"""Claude Code packaging and host-specific hook wording; temporary HOME only."""
import json
import re
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/skill-omakase"
PROMPT = "README.md の日本語を自然に整えて。リンク先と見出しは変えないで。"


class ClaudeCodeHost(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home, self.project = base / "home", base / "project"
        (self.project / ".git").mkdir(parents=True)
        state = self.home / ".skill-omakase"
        state.mkdir(parents=True)
        (state / "settings.json").write_text(json.dumps(
            {"all_projects": False, "folderless": False, "projects": [str(self.project.resolve())]}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def add_unrelated_skills(self):
        # A catalogue of one skill makes every word equally common; some twenty others give the
        # search the word weights any real install has.
        topics = ("sql queries", "slide decks", "python unit tests", "invoice pdfs", "docker images",
                  "kubernetes manifests", "email newsletters", "budget spreadsheets", "react components",
                  "git rebases", "terraform modules", "csv cleanup", "api clients", "logo vectors",
                  "podcast audio", "seo audits", "chess openings", "recipe cards", "tax forms", "map tiles")
        for i, topic in enumerate(topics):
            skill = self.home / ".agents/skills" / f"filler-{i}" / "SKILL.md"
            skill.parent.mkdir(parents=True, exist_ok=True)
            skill.write_text(f"---\nname: filler-{i}\ndescription: Work with {topic}.\n---\n", encoding="utf-8")

    def run_hook(self, extra_env, prompt=PROMPT, shell=False):
        env = {k: v for k, v in os.environ.items() if k not in ("PLUGIN_ROOT", "SKILL_OMAKASE_HOST", "SKILL_OMAKASE_STATE_DIR")}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), CLAUDE_PLUGIN_ROOT=str(PLUGIN), **extra_env)
        event = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": prompt, "cwd": str(self.project)})
        if shell:
            hook = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"][0]["hooks"][0]
            cmd = ["sh", "-c", hook["command"]]
        else:
            cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "hooks/run_hook.py")]
        r = subprocess.run(cmd, input=event.encode(), capture_output=True, env=env, cwd=self.project, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        return json.loads(r.stdout)

    def context(self, out):
        return out["hookSpecificOutput"]["additionalContext"]

    def test_claude_code_wording(self):
        txt = self.context(self.run_hook({}))
        self.assertIn("- readme:", txt)
        self.assertIn("【候補の扱い】", txt)
        self.assertNotIn("【スキル判断の作業ログ】", txt)
        # Paths in the search command (C:/Users/x/Documents/Codex/...) are not wording for a host.
        self.assertNotIn("Codex", re.sub(r'"[^"]*"', "", txt))

    def add_indexed_skill(self):
        self.add_unrelated_skills()
        skill = self.home / ".agents/skills/nihongo/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: nihongo\ndescription: Japanese writing and Japanese proofreading; polish Japanese prose. 日本語の文章を自然に整える。\n---\n", encoding="utf-8")
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "skills/skill-omakase-settings/router.py"), "index", "refresh"],
                       env=env, check=True, capture_output=True, timeout=30)

    def test_claude_code_reads_candidates_by_default(self):
        self.add_indexed_skill()
        txt = self.context(self.run_hook({}))
        self.assertIn('"name": "nihongo"', txt)
        self.assertIn('"summary": "Japanese writing and Japanese proofreading; polish Japanese prose. 日本語の文章を自然に整える。"', txt)
        # Listed with its excerpt for the agent to weigh; no rule hands it over to be read.
        self.assertIn("説明の語が依頼と近かった導入済みスキルの一覧", txt)
        self.assertIn("SKILL.mdだけを作業前にReadで開いて", txt)

    def test_agent_can_search_in_its_own_words(self):
        """Nothing matches the user's words; the hook names one command, and the agent's wording finds the skill."""
        skill = self.home / ".agents/skills/apology-letters/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: apology-letters\ndescription: Write apology emails and letters to clients.\n---\n", encoding="utf-8")
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        router = PLUGIN / "skills/skill-omakase-settings/router.py"
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(router), "index", "refresh"],
                       env=env, check=True, capture_output=True, timeout=30)
        txt = self.context(self.run_hook({}, prompt="取引先に納期の遅れを詫びる連絡を書いて。"))
        self.assertRegex(txt, r'find\.py" "<(?:task|step)>"|index find')
        self.assertNotIn('"name"', txt)
        r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(router), "index", "find", "write an apology email to a client"],
                           env=env, check=True, capture_output=True, timeout=30)
        self.assertEqual([c["name"] for c in json.loads(r.stdout)["candidates"]], ["apology-letters"])

    def add_native_skill(self):
        self.add_unrelated_skills()
        skill = self.home / ".claude/skills/nihongo-native/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: nihongo-native\ndescription: Japanese writing and Japanese proofreading; polish Japanese prose. 日本語の文章を自然に整える。\n---\n", encoding="utf-8")
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "skills/skill-omakase-settings/router.py"), "index", "refresh"],
                       env=env, check=True, capture_output=True, timeout=30)

    def test_native_skills_are_named_not_read(self):
        # Claude Code already lists ~/.claude/skills; the router names them with the excerpt that
        # tells them apart from look-alikes in that list, and never asks for a Read of them.
        self.add_native_skill()
        txt = self.context(self.run_hook({}))
        self.assertIn('はっきり合うものがなければ呼ばずに進める: [{"name": "nihongo-native", "summary": ', txt)
        self.assertNotIn("SKILL.mdをReadで1回開いて", txt)
        self.assertNotIn('"path"', txt)

    def test_closest_native_skills_are_listed_for_the_agent_to_choose(self):
        # The closest few of Claude Code's own list by the search are named, best first, so the
        # fitting one is not left out when index-time keywords vary. The agent chooses in the same turn.
        skills = self.home / ".claude/skills"
        descs = {
            "household-robot-planning": "Plan step-by-step action sequences for a household robot in a simulated home: walk, grab, open, put objects.",
            "warehouse-robot-planning": "Plan pick and place routes for warehouse robots moving shelves between storage zones.",
            "trip-itinerary-planning": "Plan travel itineraries with flights, hotels and daily sightseeing.",
            "meal-planning": "Plan weekly meals and shopping lists for a household.",
            "robot-arm-kinematics": "Compute inverse kinematics for a robot arm to grab objects.",
            "home-energy-audit": "Audit household energy use in a home and suggest savings.",
            "sprint-planning": "Plan software sprints, estimate tasks and set goals.",
        }
        for name, desc in descs.items():
            (skills / name).mkdir(parents=True)
            (skills / name / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n", encoding="utf-8")
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "skills/skill-omakase-settings/router.py"), "index", "refresh"],
                       env=env, check=True, capture_output=True, timeout=30)
        txt = self.context(self.run_hook({}, prompt="Write the action plan for a household robot in a simulated home: walk to the kitchen, grab the cup, put it in the sink."))
        listed = json.loads(txt.split("呼ばずに進める: ", 1)[1].split("\n", 1)[0])
        names = [r["name"] for r in listed]
        self.assertEqual(names[0], "household-robot-planning")
        self.assertLessEqual(len(names), 5)
        self.assertGreater(len(names), 1)
        self.assertTrue(all(r["summary"] for r in listed))
        self.assertNotIn('"path"', txt)

    def test_grouped_personal_skill_is_offered_by_path(self):
        self.add_native_skill()
        skills = self.home / ".claude/skills"
        pack = skills / "pack"
        pack.mkdir()
        (skills / "nihongo-native").rename(pack / "nihongo-native")
        txt = self.context(self.run_hook({}))
        self.assertIn('"dir": "%s"' % pack.resolve().as_posix(), txt)
        self.assertIn('"name": "nihongo-native"', txt)
        self.assertIn("SKILL.mdだけを作業前にReadで開いて", txt)
        self.assertNotIn("それをSkillツールで呼ぶ", txt)

    def test_copy_of_a_native_skill_is_named_not_read(self):
        # The same skill in ~/.agents/skills and ~/.claude/skills: Claude Code loads the latter itself.
        # The native copy is added after the refresh; the hook indexes it on its own.
        self.add_indexed_skill()
        native = self.home / ".claude/skills/nihongo/SKILL.md"
        native.parent.mkdir(parents=True)
        native.write_text("---\nname: nihongo\ndescription: Japanese writing and Japanese proofreading; polish Japanese prose. 日本語の文章を自然に整える。\n---\n", encoding="utf-8")
        txt = self.context(self.run_hook({}))
        self.assertIn('はっきり合うものがなければ呼ばずに進める: [{"name": "nihongo", "summary": ', txt)
        self.assertNotIn(".agents/skills/nihongo", txt)

    def test_create_only_skill_is_listed_with_its_excerpt(self):
        self.add_unrelated_skills()
        skill = self.home / ".agents/skills/readme/SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: readme\ndescription: Create README files and generate project documentation.\n---\n", encoding="utf-8")
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "skills/skill-omakase-settings/router.py"), "index", "refresh"],
                       env=env, check=True, capture_output=True, timeout=30)
        txt = self.context(self.run_hook({}, prompt="READMEの日本語を自然に整えて。"))
        # Listed with its excerpt ("Create README files"); the agent, which reads the request,
        # can tell that it creates rather than edits.
        self.assertIn('"summary": "Create README files', txt)
        self.assertNotIn("SKILL.mdをReadで1回開いて", txt)

    def test_japanese_request_searches_first_while_keywords_are_missing(self):
        # English descriptions without Japanese keywords yet: the agent searches once in English.
        self.add_indexed_skill()
        txt = self.context(self.run_hook({}, prompt="取引先に納期の遅れを詫びる連絡を書いて。"))
        self.assertIn("【先に1回検索する】", txt)
        self.assertIn("日本語の検索語がまだない", txt)
        self.assertRegex(txt, r'find\.py" "<(?:task|step)>"|index find')
        # An English request reaches English descriptions by its own words.
        txt = self.context(self.run_hook({}, prompt="Write an apology email to a client about the late delivery."))
        self.assertNotIn("日本語の検索語がまだない", txt)

    def test_child_run_is_silent(self):
        self.assertEqual(self.run_hook({"SKILL_OMAKASE_CHILD": "1"}), {})

    def test_codex_candidates_unchanged(self):
        self.add_indexed_skill()
        txt = self.context(self.run_hook({"PLUGIN_ROOT": str(PLUGIN)}))
        self.assertIn('"name": "nihongo"', txt)
        self.assertIn("説明の語が依頼と近かった導入済みスキルの一覧", txt)
        self.assertIn('"skills": [{"name": "nihongo"', txt)

    def test_codex_wording_unchanged(self):
        txt = self.context(self.run_hook({"PLUGIN_ROOT": str(PLUGIN)}))
        self.assertIn("【スキル判断の作業ログ】", txt)
        self.assertNotIn("【候補の扱い】", txt)

    def test_summary_only_when_asked(self):
        txt = self.context(self.run_hook({}, PROMPT + "\nスキル判断を表示"))
        self.assertIn("最終返答の末尾に", txt)

    def settings_cli(self, *args):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        r = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(PLUGIN / "skills/skill-omakase-settings/router.py"), *args],
                           env=env, cwd=self.project, capture_output=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
        return json.loads(r.stdout)

    def test_picks_line_on_by_default_in_both_hosts(self):
        for env in ({}, {"PLUGIN_ROOT": str(PLUGIN)}):
            txt = self.context(self.run_hook(env))
            self.assertIn("`Skill Omakase: ` に続けて", txt)
            self.assertIn("Skill Omakase: 該当なし", txt)

    def test_picks_line_on_no_match(self):
        self.add_indexed_skill()
        txt = self.context(self.run_hook({}, "このCSVの列名を英語に揃えて、重複行を消して。"))
        self.assertIn("`Skill Omakase: ` に続けて", txt)

    def test_picks_line_can_be_turned_off(self):
        self.assertTrue(self.settings_cli("status")["show_picks"])
        self.assertFalse(self.settings_cli("show-picks", "off")["show_picks"])
        for env in ({}, {"PLUGIN_ROOT": str(PLUGIN)}):
            txt = self.context(self.run_hook(env))
            self.assertNotIn("Skill Omakase: ", txt)
            self.assertIn("- readme:", txt)
        # Turning routing off and on again keeps the display preference.
        self.settings_cli("off")
        self.assertFalse(self.settings_cli("project", "on")["show_picks"])

    def test_detailed_summary_replaces_picks_line(self):
        txt = self.context(self.run_hook({}, PROMPT + "\nスキル判断を表示"))
        self.assertNotIn("`Skill Omakase: ` に続けて", txt)

    def test_opt_out_and_small_talk_are_silent(self):
        self.assertEqual(self.run_hook({}, PROMPT + "\n今回はスキルを使わないで"), {})
        self.assertEqual(self.run_hook({}, "123 + 456 はいくつ？"), {})

    def test_disabled_folder_is_silent(self):
        (self.home / ".skill-omakase/settings.json").write_text(json.dumps(
            {"all_projects": False, "folderless": False, "projects": []}), encoding="utf-8")
        self.assertEqual(self.run_hook({}), {})

    @unittest.skipIf(os.name == "nt", "Codex uses commandWindows on Windows")
    def test_shared_hooks_json_command(self):
        self.assertIn("【候補の扱い】", self.context(self.run_hook({}, shell=True)))
        self.assertIn("【スキル判断の作業ログ】", self.context(self.run_hook({"PLUGIN_ROOT": str(PLUGIN)}, shell=True)))

    def test_manifests(self):
        claude = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text(encoding="utf-8"))
        codex = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(claude["name"], codex["name"])
        self.assertEqual(claude["version"], codex["version"])
        entry = next(p for p in market["plugins"] if p["name"] == claude["name"])
        self.assertTrue((ROOT / entry["source"]).resolve() == PLUGIN.resolve())
        for skill in ("skill-omakase-settings",):
            head = (PLUGIN / "skills" / skill / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
            self.assertIn("disable-model-invocation: true", head)


if __name__ == "__main__":
    unittest.main()
