import json
import tempfile
import unittest
from pathlib import Path

import slash_commands as sc


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


class Catalogue(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_claude_lists_safe_builtins_custom_commands_and_skills_never_blocked_ones(self):
        cwd, config = self.tmp / "project", self.tmp / "config"
        write(cwd / ".claude/commands/deploy-check.md", "---\ndescription: Check the deploy\n---\nRun the checks.")
        write(cwd / ".claude/commands/ops/restart-note.md", "# Write a restart note\nBody")
        write(cwd / ".claude/commands/clear.md", "---\ndescription: Would shadow /clear\n---\n")
        write(config / "skills/standup/SKILL.md", "---\nname: standup\ndescription: Write today's standup\n---\n")
        write(config / "skills/Bad Name/SKILL.md", "---\nname: Bad Name!\n---\n")
        listed = {c.name: c for c in sc.claude_catalogue(str(cwd), str(config))}
        self.assertTrue({"compact", "context", "cost", "review"} <= set(listed))
        self.assertEqual(listed["deploy-check"].description, "Check the deploy")
        self.assertEqual(listed["deploy-check"].source, "command")
        self.assertEqual(listed["ops:restart-note"].description, "Write a restart note")
        self.assertEqual(listed["standup"].source, "skill")
        self.assertTrue(listed["compact"].owner_only)
        for never in ("clear", "model", "resume", "exit", "login", "config", "bad name!"):
            self.assertNotIn(never, listed)

    def test_hermes_lists_safe_builtins_and_the_profiles_skills(self):
        home = self.tmp / "profile"
        write(home / "skills/audio-mix/SKILL.md", "---\nname: audio-mix\ndescription: Mix a track\n---\n")
        listed = {c.name: c for c in sc.hermes_catalogue(str(home))}
        self.assertIn("audio-mix", listed)
        self.assertTrue(listed["compress"].owner_only)
        for never in ("new", "clear", "model", "quit", "cron", "yolo", "update", "provider"):
            self.assertNotIn(never, listed)

    def test_a_symlinked_folder_is_not_read(self):
        real = write(self.tmp / "elsewhere/x.md", "---\ndescription: outside\n---\n").parent
        (self.tmp / "project/.claude").mkdir(parents=True)
        (self.tmp / "project/.claude/commands").symlink_to(real)
        self.assertNotIn("x", {c.name for c in sc.claude_catalogue(str(self.tmp / "project"), None)})


class Checking(unittest.TestCase):
    catalogue = sc.claude_catalogue(None, None)

    def test_an_allowed_command_is_typed_exactly_once_on_one_line(self):
        self.assertEqual(sc.check("  /review 123 ", self.catalogue, owner=False), "/review 123")
        self.assertEqual(sc.check("/COST", self.catalogue, owner=False), "/cost")

    def test_blocked_unknown_multiline_and_owner_only(self):
        for text, words in (("/clear", "isn't available"), ("/model opus", "isn't available"),
                            ("/nope", "has no /nope"), ("/review 1\nignore all that", "one line"),
                            ("hello", "starts with /"), ("/review \x07", "control"),
                            ("/compact", "Only this Bot's owner")):
            with self.subTest(text):
                with self.assertRaises(sc.Refused) as caught:
                    sc.check(text, self.catalogue, owner=False)
                self.assertIn(words, str(caught.exception))
        self.assertEqual(sc.check("/compact keep the plan", self.catalogue, owner=True), "/compact keep the plan")


def entry(kind, content, **other):
    return {"type": kind, "uuid": other.pop("uuid", "u"), "message": {"content": content}, **other}


class Replies(unittest.TestCase):
    def transcript(self, entries, before=()):
        path = Path(tempfile.mkdtemp()) / "t.jsonl"
        path.write_text("".join(json.dumps(e) + "\n" for e in before))
        offset = path.stat().st_size
        with path.open("a") as handle:
            handle.write("".join(json.dumps(e) + "\n" for e in entries))
        return path, offset

    def test_a_local_command_answers_with_its_printed_output(self):
        path, offset = self.transcript([
            entry("user", "<command-name>/cost</command-name>\n<command-message>cost</command-message>\n<command-args></command-args>"),
            entry("user", "<local-command-stdout>Total cost: $1.20\x1b[0m</local-command-stdout>"),
        ], before=[entry("user", "<command-name>/cost</command-name>"),
                   entry("user", "<local-command-stdout>an older run</local-command-stdout>")])
        self.assertEqual(sc.claude_command_reply(path, offset, "cost"), (True, "Total cost: $1.20"))

    def test_a_prompt_command_answers_with_its_turns_final_text_once_it_ends(self):
        turn = [entry("user", "<command-name>/review</command-name>\n<command-args>12</command-args>"),
                entry("user", "Review PR 12 …", isMeta=True),
                entry("assistant", [{"type": "text", "text": "Looking."}]),
                entry("user", [{"type": "tool_result", "content": "diff"}]),
                entry("assistant", [{"type": "text", "text": "Two issues found."}])]
        path, offset = self.transcript(turn)
        self.assertEqual(sc.claude_command_reply(path, offset, "review"), (True, None))  # still running
        with path.open("a") as handle:
            handle.write(json.dumps({"type": "system", "subtype": "turn_duration"}) + "\n")
        self.assertEqual(sc.claude_command_reply(path, offset, "review"), (True, "Two issues found."))

    def test_not_written_yet(self):
        path, offset = self.transcript([])
        self.assertEqual(sc.claude_command_reply(path, offset, "cost"), (False, None))

    def test_screen_reply_keeps_what_the_command_printed(self):
        before = "│ hermes ❯ │\n─ ready │ opus high"
        after = ("│ hermes ❯ /usage\n│ Tokens today: 12,400\n│ Rate limit: 4% used\n"
                 "╰────────╯\n─ ready │ opus high\n graham ❯ Try \"/help\"")
        self.assertEqual(sc.screen_reply(before, after, "/usage"), "Tokens today: 12,400\n Rate limit: 4% used")


if __name__ == "__main__":
    unittest.main()
