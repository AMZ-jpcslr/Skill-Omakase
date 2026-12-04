"""Run the packaged hook entry point with an isolated, synthetic skills index."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/skill-omakase"
ROUTER = PLUGIN / "skills/skill-omakase-settings/router.py"
HOOK = json.loads((PLUGIN / "hooks/hooks.json").read_text(encoding="utf-8"))
HOOK = HOOK["hooks"]["UserPromptSubmit"][0]["hooks"][0]
SHORTLIST_HEAD = "説明の語が依頼と近かった導入済みスキルの一覧"


class PackagedReadmeRouting(unittest.TestCase):
    def test_same_hook_received_by_codex(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            project = home / "trial"
            project.mkdir()
            # Codex sets CLAUDE_PLUGIN_ROOT alongside PLUGIN_ROOT for compatibility.
            env = dict(os.environ, HOME=folder, USERPROFILE=folder, PLUGIN_ROOT=str(PLUGIN), CLAUDE_PLUGIN_ROOT=str(PLUGIN))
            env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]

            def run(command, payload=None):
                result = subprocess.run(command, cwd=project, env=env, input=payload,
                                        capture_output=True, check=True, timeout=10)
                return json.loads(result.stdout)

            for name, description in {
                "readme": "README documentation and technical writing.",
                "nihongo": "Japanese writing and Japanese proofreading; polish Japanese prose.",
                "synthetic-motion": "Best practices for video creation in React. Render title animations and motion graphics.",
            }.items():
                path = home / ".agents/skills" / name / "SKILL.md"
                path.parent.mkdir(parents=True)
                path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n", encoding="utf-8")
            cli = [sys.executable, "-I", "-B", "-X", "utf8", str(ROUTER)]
            self.assertEqual(run(cli + ["index", "refresh"])["indexed"], 3)
            self.assertTrue(run(cli + ["project", "on"])["current_active"])
            hook_command = HOOK["commandWindows"] if os.name == "nt" else ["sh", "-c", HOOK["command"]]
            # (prompt, built-in README guide, skills listed for the agent to choose among). No rule
            # picks a skill: the search lists the close ones and the agent decides; a question about
            # the work, or a request to leave it alone, gets no guide.
            cases = [
                ("READMEを読みやすくしてください。", True, {"readme"}),
                ("Rewrite the README for new users.", True, {"readme"}),
                # A file the request names is weak context, not a word of the request ("経費.xlsx").
                ("Please revise README.md for first-time contributors.", True, set()),
                ("Polish the README for first-time contributors.", True, {"readme"}),
                ("READMEを推敲してください。", True, {"readme"}),
                ("Make the README easier to read.", True, {"readme"}),
                ("READMEの説明文を初めて読む人にも自然な日本語に直して。", True, {"readme"}),
                ("READMEのリンク先だけ直してください。", True, {"readme"}),
                ("READMEに「日本語を読みやすくしてください。」をそのまま1行だけ追加してください。", False, {"readme"}),
                ("READMEを読みやすくする方法を教えてください。", False, set()),
                ("READMEを読みやすくしないでください。", False, set()),
                ("Explain how to rewrite the README for new users.", False, {"readme"}),
                ("Do not rewrite the README.", False, set()),
                ("今回は自動選択を使わないで。READMEを読みやすくしてください。", False, set()),
                ("Make a two-second title video and export it as MP4.", False, {"synthetic-motion"}),
                ("参考例：READMEを書き直す画面。2秒の紹介動画を作って。", False, {"synthetic-motion"}),
            ]
            for prompt, guide, expected in cases:
                with self.subTest(prompt=prompt):
                    payload = json.dumps({"hook_event_name": "UserPromptSubmit",
                                          "prompt": prompt, "cwd": str(project)}).encode("utf-8")
                    output = run(hook_command, payload)
                    context = output.get("hookSpecificOutput", {}).get("additionalContext", "")
                    received = {name for name in ("readme", "nihongo", "synthetic-motion")
                                if f'"name": "{name}"' in context}
                    self.assertEqual(received, expected)
                    self.assertEqual("- readme:" in context, guide)
                    if expected:
                        self.assertIn(SHORTLIST_HEAD, context)
                    elif guide:
                        self.assertIn("導入済みスキルの候補は上にない", context)

if __name__ == "__main__":
    unittest.main()
