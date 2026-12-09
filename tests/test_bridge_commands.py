"""Slash commands through the gateway: the list an agent offers, and a command typed as itself."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from test_bridge import BridgeTests


class CommandTests(BridgeTests):
    def setUp(self):
        super().setUp()
        root = Path(self.tmp.name)
        self.config = root / "claude-config"
        (root / "demo/.claude/commands").mkdir(parents=True)
        (root / "demo/.claude/commands/deploy-check.md").write_text("---\ndescription: Check the deploy\n---\n")
        self.transcript = root / "session.jsonl"
        self.transcript.write_text("")
        self.roster["Main"][0]["agent"] = "claude"
        self.roster["Main"][1]["agent"] = "hermes"
        self.typed = []
        self.printed = {}     # command name -> what it writes to the transcript
        self.hermes_screen = ""
        self.process_info = {"foreground_processes": [{"name": "claude", "pid": 4242, "argv": ["claude"],
                                                       "cwd": str(root / "demo")}]}
        patches = [
            patch.object(self.bridge.transcript_reply, "transcript_path", lambda info, sid=None: self.transcript),
            patch.object(self.bridge, "_proc_env", lambda pid: {"CLAUDE_CONFIG_DIR": str(self.config)}),
            patch.object(self.bridge, "hermes_profile_home", lambda info: str(root / "hermes-profile")),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        original = self.fake_command

        def fake(*args, session=None, **kwargs):
            if args[:2] == ("agent", "prompt") and args[3].startswith("/"):
                pane_id, line = args[2], args[3]
                self.typed.append((session, pane_id, line))
                name = line[1:].split(" ", 1)[0]
                if pane_id == "wA:p1":
                    with self.transcript.open("a") as handle:
                        handle.write(json.dumps({"type": "user", "message": {
                            "content": f"<command-name>/{name}</command-name>"}}) + "\n")
                        handle.write(json.dumps({"type": "user", "message": {
                            "content": f"<local-command-stdout>{self.printed.get(name, 'ok')}</local-command-stdout>"}}) + "\n")
                else:
                    self.hermes_screen = f"│ hermes ❯ {line}\n│ {self.printed.get(name, 'ok')}\n╰───╯\n─ ready │ opus"
                return '{"result":{"agent_status":"done"}}'
            if args[:2] == ("agent", "read") and session == "Main" and args[2] == "w3:p1":
                return self.hermes_screen
            return original(*args, session=session, **kwargs)

        self.bridge.command = fake

    def run_command(self, pane, text, **props):
        body = self.message(text)
        body["forwardedProps"] = {"lbaiCommand": text, **props}
        status, payload = self.request("POST", f"/sessions/Main/agents/{pane}/ag-ui", body)
        self.assertEqual(status, 200, payload)
        texts = [json.loads(line[6:]).get("delta", "") for line in payload.splitlines()
                 if line.startswith("data: ") and '"TEXT_MESSAGE_CONTENT"' in line]
        return "".join(texts)

    def test_the_list_is_the_agents_own(self):
        status, body = self.request("GET", "/sessions/Main/agents/wA:p1/commands")
        self.assertEqual(status, 200)
        listed = {c["name"]: c for c in json.loads(body)["commands"]}
        self.assertEqual(listed["deploy-check"]["description"], "Check the deploy")
        self.assertTrue(listed["compact"]["ownerOnly"])
        self.assertNotIn("clear", listed)
        status, _ = self.request("GET", "/sessions/Main/agents/wA:p1/commands", auth=False)
        self.assertEqual(status, 401)

    def test_a_command_is_typed_as_itself_and_answers_with_its_output(self):
        self.printed["cost"] = "Total cost: $0.42"
        reply = self.run_command("wA:p1", "/cost")
        self.assertEqual(self.typed, [("Main", "wA:p1", "/cost")])
        self.assertEqual(self.prompts, [])  # no wrapped prompt at all
        self.assertEqual(reply, "Total cost: $0.42")

    def test_a_blocked_or_unknown_command_types_nothing(self):
        self.assertIn("isn't available", self.run_command("wA:p1", "/clear"))
        body = self.message("/nope")
        body["forwardedProps"] = {"lbaiCommand": "/nope"}
        body["runId"] = "r2"
        status, payload = self.request("POST", "/sessions/Main/agents/wA:p1/ag-ui", body)
        self.assertIn("has no /nope", payload)
        self.assertEqual(self.typed, [])

    def test_compact_only_for_the_owner(self):
        self.assertIn("Only this Bot's owner", self.run_command("wA:p1", "/compact"))
        self.assertEqual(self.typed, [])
        body = self.message("/compact")
        body["forwardedProps"] = {"lbaiCommand": "/compact", "lbaiOwner": True}
        body["runId"] = "r3"
        status, _ = self.request("POST", "/sessions/Main/agents/wA:p1/ag-ui", body)
        self.assertEqual(status, 200)
        self.assertEqual(self.typed, [("Main", "wA:p1", "/compact")])

    def test_a_hermes_command_answers_from_the_screen(self):
        self.printed["usage"] = "Tokens today: 12,400"
        reply = self.run_command("w3:p1", "/usage")
        self.assertEqual(self.typed, [("Main", "w3:p1", "/usage")])
        self.assertEqual(reply, "Tokens today: 12,400")

    def test_an_ordinary_message_that_starts_with_a_slash_is_still_a_message(self):
        status, _ = self.request("POST", "/sessions/Main/agents/wA:p1/ag-ui", self.message("/compact please"))
        self.assertEqual(status, 200)
        self.assertEqual(self.typed, [])
        self.assertIn("/compact please", self.prompts[-1][2])


def load_tests(loader, tests, pattern):
    """Only this file's own tests: the inherited BridgeTests run once, in test_bridge."""
    own = [name for name, value in vars(CommandTests).items() if name.startswith("test_") and callable(value)]
    return unittest.TestSuite(CommandTests(name) for name in sorted(own))


if __name__ == "__main__":
    unittest.main()
