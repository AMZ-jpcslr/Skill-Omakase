"""Index-time keywords where only the Codex CLI is installed; a stand-in codex, no network."""
import json
import os
from pathlib import Path
import runpy
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

CORE = Path(__file__).resolve().parents[1] / "plugins/skill-omakase/skills/skill-omakase-settings"

FAKE = r'''#!{python}
import json, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
schema = json.load(open(args[args.index("--output-schema") + 1]))
json.dump({{"args": args, "prompt": prompt, "schema": schema}}, open({log!r}, "w"))
out = {{"skills": [{{"id": 0, "keywords": ["翻訳"], "requests": ["英語に訳して"], "kind": "task"}}]}}
open(args[args.index("-o") + 1], "w").write("done.\n" + json.dumps(out))
'''


@unittest.skipIf(os.name == "nt", "the stand-in codex is a POSIX script")
class CodexKeywords(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.log = base / "call.json"
        self.exe = base / "codex"
        self.exe.write_text(FAKE.format(python=sys.executable, log=str(self.log)), encoding="utf-8")
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IXUSR)
        self.K = runpy.run_path(str(CORE / "keywords.py"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_codex_writes_keywords_with_a_closed_schema(self):
        with patch.dict(os.environ, {"CODEX_EXE": str(self.exe)}):
            data = self.K["codex_runner"]("prompt text")
        self.assertEqual(data["skills"][0]["keywords"], ["翻訳"])
        call = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(call["prompt"], "prompt text")
        for flag in ("exec", "--ephemeral", "--skip-git-repo-check", "read-only"):
            self.assertIn(flag, call["args"])
        item = call["schema"]["properties"]["skills"]["items"]
        self.assertFalse(call["schema"]["additionalProperties"])
        self.assertFalse(item["additionalProperties"])

    def test_runner_follows_the_host_and_falls_back(self):
        g = self.K["default_runner"].__globals__
        env = {k: v for k, v in os.environ.items() if k not in ("PLUGIN_ROOT", "SKILL_OMAKASE_KEYWORD_CMD")}
        with patch.dict(os.environ, env, clear=True):
            with patch.dict(g, find_claude=lambda: None, find_codex=lambda: "codex"):
                self.assertIs(self.K["default_runner"](), g["codex_runner"])
            with patch.dict(g, find_claude=lambda: "claude", find_codex=lambda: "codex"):
                self.assertIs(self.K["default_runner"](), g["claude_runner"])
                with patch.dict(os.environ, {"PLUGIN_ROOT": "/plugin"}):
                    self.assertIs(self.K["default_runner"](), g["codex_runner"])
            with patch.dict(g, find_claude=lambda: None, find_codex=lambda: None):
                with self.assertRaises(self.K["Unavailable"]):
                    self.K["default_runner"]()


if __name__ == "__main__":
    unittest.main()
