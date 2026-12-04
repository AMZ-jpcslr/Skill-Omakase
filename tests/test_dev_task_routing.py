"""Developer writing tasks and clause splitting; synthetic metadata modelled on real skills."""
import runpy
import unittest
from pathlib import Path
import os
os.environ.pop("SKILL_OMAKASE_STATE_DIR", None)  # each test uses its own state folder under its own HOME
os.environ.setdefault("SKILL_OMAKASE_NO_AUTO_KEYWORDS", "1")  # no test starts a real model run on its own

CORE = Path(__file__).resolve().parents[1] / "plugins/skill-omakase/skills/skill-omakase-settings"
INDEX = runpy.run_path(str(CORE / "local_index.py"))
OPEN = INDEX["OPEN"]


def row(name, description):
    return {"name": name, "path": f"{name}/SKILL.md", "description": description}


ROWS = [
    row("commit", "Creates commits following conventional commit format and issue references. Trigger on any commit or git commit."),
    row("changelog-automation", "Automate changelog generation from commits, PRs, and releases following Keep a Changelog format."),
    row("wiki-changelog", "Generate structured changelogs from git history. Use when user asks to summarize commits."),
    row("pr-writer", "Create pull requests following engineering practices."),
    row("code-reviewer", "Elite code review expert specializing in modern AI-powered code"),
    row("receiving-code-review", "Code review requires technical evaluation, not emotional performance."),
    row("professional-proofreader", 'Use when a user asks to "proofread", "fix grammar", and to proofread a document file and save an updated version.'),
    row("photopea-embedded-editor", "Embed Photopea in web apps using photopea.js. Covers embedding, file I/O, scripting, exporting, layers, text, filters, and the full API."),
    row("internal-comms", "Write internal communications such as status reports, leadership updates, 3P updates, newsletters and FAQs."),
    row("team-collaboration-standup-notes", "Expert team communication specialist focused on async-first standup practices and note generation."),
    row("avoid-ai-writing", "Audit and rewrite content to remove 21 categories of AI writing patterns."),
    row("humanize-chinese", "Detect and rewrite AI-like Chinese text; make Chinese text sound more natural."),
    row("lookdev", "Human-in-the-loop web studio to tune AI-generated output by eye with an inline edit studio."),
    row("draft-career-es", "エントリーシートの志望動機や自己PRを作成・添削する。"),
    row("cv-generator", "Generator for CVs and resumes from a profile."),
    row("docker-expert", "Docker containerization expert: create Dockerfiles, images and compose files."),
    row("odoo-docker-deployment", "Create a Docker and docker-compose setup for Odoo with PostgreSQL."),
    row("fixing-accessibility", "Audit and fix HTML accessibility issues including ARIA labels and form errors."),
]
# Unrelated filler gives the term weights a realistic catalogue size.
TOPICS = ("kubernetes", "terraform", "spreadsheet", "calendar", "pdf", "slides", "audio", "maps", "invoice", "sql")
ROWS += [row(f"filler-{t}-{i}", f"Work with {t} projects: setup, analysis and reporting for {t} variant {i}.")
         for t in TOPICS for i in range(20)]


def names(prompt):
    return {r["name"] for _, r in INDEX["rank"](prompt, ROWS, [])}


class DevTaskRouting(unittest.TestCase):
    def test_clauses(self):
        clauses = OPEN["work_clauses"]
        self.assertEqual(clauses("変更を見て、コミットメッセージを書いて"), ["変更を見て、コミットメッセージを書いて"])
        self.assertEqual(clauses("READMEを直して、コミットはしないで"), ["readmeを直して"])
        self.assertEqual(clauses("Summarize notes.md in three bullets. Do not edit the file."), ["summarize notes.md in three bullets"])
        # A negation after the verb limits the work; one before it is no request.
        self.assertEqual(clauses("Write a backtest for this strategy without lookahead bias"), ["write a backtest for this strategy without lookahead bias"])
        self.assertEqual(clauses("Fix the parser but don't change the public API"), ["fix the parser but don't change the public api"])
        self.assertEqual(clauses("Don't change anything yet"), [])
        self.assertEqual(clauses("Never mind, write nothing"), [])
        # A link pasted after the request does not hide it.
        self.assertEqual(clauses("この投稿の本文をJSONで取ってきて https://example.com/p/1"), ["この投稿の本文をjsonで取ってきて https://example.com/p/1"])
        self.assertEqual(clauses("これって何？ https://example.com/p/1"), [])

    def test_selection(self):
        cases = [
            ("ステージ済みの変更を見て、コミットメッセージを書いて。", {"commit"}),
            ("このブランチのPR説明文を作成して。", {"pr-writer"}),
            ("Proofread notes-en.md. Fix grammar and spelling only. Do not edit the file.", {"professional-proofreader"}),
            ("Summarize notes-en.md in three bullet points. Do not edit the file.", set()),
            ("123 + 456 はいくつ？", set()),
            # "generated" is not "generator"; the AI-writing task wins.
            ("Rewrite launch-post.md so it no longer sounds AI-generated.", {"avoid-ai-writing"}),
            ("Check this form for accessibility issues and fix them.", {"fixing-accessibility"}),
            ("weekly-notes.txt から、Memoチームの今週の3Pアップデートを書いて。", {"internal-comms"}),
            ("Write this week's 3P update for the Memo team from weekly-notes.txt.", {"internal-comms"}),
            ("launch-post-en.md のAIっぽい英語を自然に書き直して。", {"avoid-ai-writing"}),
            ("Rewrite launch-post-en.md so it no longer sounds AI-generated. Do not edit the file.", {"avoid-ai-writing"}),
        ]
        for prompt, expect in cases:
            with self.subTest(prompt=prompt):
                self.assertEqual(names(prompt), expect)

    def test_close_candidates_are_listed_plain_one_first(self):
        # Close candidates are all listed for the agent to choose; the one whose name carries
        # no unrequested words ("odoo", "receiving") comes first.
        ordered = lambda p: [r["name"] for _, r in INDEX["rank"](p, ROWS, [])]
        self.assertEqual(ordered("このNode.jsアプリのDockerfileを作成して。")[0], "docker-expert")
        self.assertEqual(ordered("src/memo_store.py をコードレビューして。")[0], "code-reviewer")
        stages = {r["name"]: k for k, r in INDEX["rank"]("src/memo_store.py をコードレビューして。", ROWS, [])}
        self.assertEqual(stages.get("code-reviewer"), "open-shortlist")

    def test_equal_family_members_are_both_offered(self):
        self.assertEqual(names("前回のタグからの変更をまとめてCHANGELOGを更新して。"), {"changelog-automation", "wiki-changelog"})


if __name__ == "__main__":
    unittest.main()
