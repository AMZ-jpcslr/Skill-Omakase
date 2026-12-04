"""skill-suggest: suggestions from the hosts' own local history, read-only, no prompt text out."""
import json
import os
from pathlib import Path
import runpy
import tempfile
import time
import unittest
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/skill-omakase"
SUGGEST = PLUGIN / "skills/skill-suggest/suggest.py"


def skill(home, root, name, description):
    path = home / root / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n# {name}\n", encoding="utf-8")
    return path


class SkillSuggest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = {"SKILL_OMAKASE_STATE_DIR": str(self.home / "state"), "CLAUDE_CONFIG_DIR": str(self.home / ".claude"),
                    "CODEX_HOME": str(self.home / ".codex")}
        self.saved = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        self.now = time.time()

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def index(self, *paths):
        L = runpy.run_path(str(PLUGIN / "skills/skill-omakase-settings/local_index.py"))
        roots = sorted({p.parent.parent for p in paths})
        L["scan"](roots, L["INDEX"])

    def claude_history(self, prompts):
        with (self.home / ".claude/history.jsonl").open("w", encoding="utf-8") as f:
            for day, text in prompts:
                f.write(json.dumps({"display": text, "pastedContents": {}, "timestamp": int((self.now - day * 86400) * 1000),
                                    "project": None}, ensure_ascii=False) + "\n")

    def report(self, **kw):
        M = runpy.run_path(str(SUGGEST))
        return M["analyse"](**kw)

    def test_named_skill_gets_the_words_the_user_says(self):
        p = skill(self.home, ".agents/skills", "team-status", "Write the team's status report in the house format.")
        self.index(p)
        self.claude_history([(d, "$team-status 今週の週報を書いて") for d in range(4)])
        out = self.report(include_public=False)
        named = next(s for s in out["settings"] if s["kind"] == "named_by_hand")
        self.assertEqual(named["skill"], "team-status")
        self.assertIn("週報", named["add_to_description"])
        # Single words only: no request is reproduced.
        self.assertNotIn("今週の週報を書いて", json.dumps(out, ensure_ascii=False))

    def test_recurring_uncovered_work_finds_a_public_skill(self):
        p = skill(self.home, ".agents/skills", "apology-letters", "Formal apology letter templates for customers.")
        self.index(p)
        self.claude_history([(d, "Figmaのデザインを画面に実装して") for d in range(3)])
        out = self.report()
        self.assertEqual(out["uncovered_requests"], 3)
        self.assertTrue(out["public"], out)
        top = out["public"][0]
        self.assertIn("figma", top["skill"])
        self.assertTrue(top["url"].startswith("https://github.com/"))
        self.assertEqual(top["days"], 3)

    def test_installed_skill_beats_public_and_is_flagged(self):
        p = skill(self.home, ".agents/skills", "figma-implementation", "Implement Figma designs as code: Figma frames to components.")
        self.index(p)
        self.claude_history([(d, "Figmaのデザインを画面に実装して") for d in range(3)])
        out = self.report()
        self.assertFalse(any("figma" in x["skill"] for x in out["public"]))
        flagged = [s for s in out["settings"] if s["kind"] == "installed_but_not_selected"]
        routed = out["uncovered_requests"] == 0
        self.assertTrue(routed or flagged, out)

    def test_codex_sessions_and_skill_use_are_read_without_writing(self):
        used = skill(self.home, ".agents/skills", "docker-expert", "Docker containerization expert: create Dockerfiles and compose files.")
        idle = skill(self.home, ".agents/skills", "pdf-tools", "Extract tables from PDF files.")
        self.index(used, idle)
        day = self.home / ".codex/sessions/2026/11/20"
        day.mkdir(parents=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - 3600))
        log = day / "rollout-1.jsonl"
        rows = [{"timestamp": stamp, "type": "event_msg", "payload": {"type": "user_message", "message": f"Dockerfileを作成して {i}"}}
                for i in range(25)]
        rows.append({"timestamp": stamp, "type": "response_item", "payload": {
            "type": "function_call", "name": "shell", "arguments": json.dumps({"command": ["cat", str(used)]})}})
        # Skills merely listed to the model are not use.
        rows.append({"timestamp": stamp, "type": "response_item", "payload": {
            "type": "message", "role": "developer", "content": [{"type": "input_text", "text": str(idle)}]}})
        log.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        before = log.stat().st_mtime_ns
        out = self.report(include_public=False)
        self.assertEqual(out["hosts"], {"codex": 25})
        unused = next(s for s in out["settings"] if s["kind"] == "unused")
        self.assertIn("pdf-tools", unused["examples"])
        self.assertNotIn("docker-expert", unused["examples"])
        self.assertEqual(log.stat().st_mtime_ns, before)

    def test_no_history(self):
        out = self.report()
        self.assertEqual(out["note"], "no_history")
        self.assertEqual(out["public"], [])

    def test_report_uses_installed_keywords_only(self):
        self.index(skill(self.home, ".agents/skills", "remotion", "Create videos in React."))
        self.claude_history([(d, "動画を作って") for d in range(5)])
        out = self.report(include_public=False)
        missing = next(s for s in out["settings"] if s["kind"] == "keywords_missing")
        self.assertEqual(missing["skills_with_keywords"], 0)

    def test_log_timestamps_and_non_object_lines(self):
        from datetime import timezone
        module = runpy.run_path(str(SUGGEST))
        for fraction, micros in [("12", 120000), ("1234", 123400), ("123456789", 123456)]:
            parsed = module["when"](f"2026-11-26T02:23:51.{fraction}Z")
            self.assertEqual((parsed.microsecond, parsed.tzinfo), (micros, timezone.utc))
        since = module["when"]("2026-11-25T00:00:00")
        self.assertEqual(since.tzinfo, timezone.utc)
        path = self.home / ".claude/projects/project/test.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text('["SKILL.md"]\n' + json.dumps({"timestamp": "2026-11-26T01:00:00",
                        "type": "tool_use", "name": "Skill", "input": {"skill": "example"}}))
        os.utime(path, (since.timestamp()+86400,)*2)
        self.assertIn("example", module["read_history"](since, [10000])[1])

    def test_path_and_unknown_variables_survive_invocation_removal(self):
        from unittest.mock import patch
        self.index(skill(self.home, ".agents/skills", "team-status", "Write team status updates."),
                   skill(self.home, ".agents/skills", "src", "Work on source code."))
        prompt = "$team-status Fix /src/app.py using $UNKNOWN."
        self.claude_history([(0, prompt)])
        analyse = runpy.run_path(str(SUGGEST))["analyse"]
        L, R = analyse.__globals__["engine"]()
        L["rank"] = lambda *args: []
        from unittest.mock import Mock
        clauses = Mock(wraps=L["OPEN"]["work_clauses"])
        with patch.dict(analyse.__globals__, engine=lambda: (L, R)), patch.dict(L["OPEN"], work_clauses=clauses):
            analyse(include_public=False)
        self.assertEqual(clauses.call_args_list[0].args[0].strip(), "Fix /src/app.py using $UNKNOWN.")

    def test_find_names_installed_then_public(self):
        p = skill(self.home, ".agents/skills", "terraform-modules", "Write and refactor Terraform modules for AWS infrastructure.")
        self.index(p)
        M = runpy.run_path(str(SUGGEST))
        out = M["find"]("Terraformのモジュールを整理して")
        self.assertEqual([x["skill"] for x in out["local"]], ["terraform-modules"])
        # Found by the router: no public alternatives are pushed.
        if out["local"][0]["basis"] == "router":
            self.assertEqual(out["public"], [])

    def test_installed_copy_borrows_catalogue_terms(self):
        # An English-only installed skill that is also in the catalogue is found from Japanese.
        self.index(skill(self.home, ".agents/skills", "remotion",
                         "Best practices for Remotion - video creation in React."))
        M = runpy.run_path(str(SUGGEST))
        out = M["find"]("動画制作に使えるスキルは？")
        self.assertIn("remotion", [x["skill"] for x in out["local"]])
        self.assertNotIn("remotion", [x["skill"] for x in out["public"]])

    def test_little_history_gets_a_starter_list(self):
        self.index(skill(self.home, ".agents/skills", "apology-letters", "Formal apology letter templates."))
        self.claude_history([(0, "ありがとう")])
        out = self.report()
        self.assertEqual(out["starter"]["reason"], "little_history")
        self.assertTrue(out["starter"]["public"])
        self.assertTrue(all(x["trust"] in ("official", "curated") for x in out["starter"]["public"]))

    def test_topics_and_browse(self):
        p = skill(self.home, ".agents/skills", "deck-maker", "Build slide decks from notes. Presentation slides.")
        self.index(p)
        M = runpy.run_path(str(SUGGEST))
        topics = M["topics"]()["topics"]
        self.assertTrue(topics and all(t["public"] >= 3 for t in topics))
        out = M["browse"]("slide")
        self.assertEqual([x["skill"] for x in out["local"]], ["deck-maker"])
        self.assertTrue(out["public"])
        self.assertIn("elsewhere", M["browse"]("zzqqxx-nothing"))

    def test_unrelated_word_overlap_is_not_a_match(self):
        self.index(skill(self.home, ".agents/skills", "apology-letters", "Formal apology letter templates."))
        M = runpy.run_path(str(SUGGEST))
        # "ファイル" alone is common to many entries and says nothing about the work.
        self.assertNotIn("the-honoured-one", [x["skill"] for x in M["find"]("量子化学計算の入力ファイルを作る")["public"]])

    def test_listed_briefly(self):
        # Shown in the skill menu and callable when asked in words; one short line in the list.
        head = (PLUGIN / "skills/skill-suggest/SKILL.md").read_text(encoding="utf-8").split("---")[1]
        self.assertNotIn("disable-model-invocation", head)
        desc = next(l for l in head.splitlines() if l.startswith("description:"))
        self.assertLessEqual(len(desc), 200)

    def test_catalog_is_links_and_metadata_only(self):
        data = json.loads((PLUGIN / "skills/skill-suggest/catalog.json").read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 2)
        self.assertGreater(len(data["skills"]), 100)
        allowed = {"name", "description", "url", "kind", "source", "keywords", "category"}
        ids = {s["id"] for s in data["sources"]}
        for row in data["skills"]:
            self.assertLessEqual(set(row), allowed)
            self.assertIn(row["source"], ids)
            self.assertLessEqual(len(row["description"]), 300)

    def test_build_catalog_keywords_are_publishable_and_reused(self):
        from unittest.mock import patch
        builder = runpy.run_path(str(PLUGIN.parents[1] / "tools/build_catalog.py"))
        base = {"url": "https://example.org/a", "name": "example", "description": "Create reports."}
        fresh = dict(base)
        def generate(rows, saved):
            self.assertEqual([r["path"] for r in rows], [base["url"]])
            return {base["url"]: {"keywords": ["reports"], "requests": ["Write this"], "asked": "schema"}}, {}
        with patch("runpy.run_path", return_value={"update": generate}):
            builder["add_keywords"]([fresh], [])
        self.assertEqual(fresh, dict(base, keywords=["reports"]))
        copy = dict(base)
        with patch("runpy.run_path", return_value={}):
            builder["add_keywords"]([copy], [fresh])
        self.assertEqual(copy, fresh)


if __name__ == "__main__":
    unittest.main()
