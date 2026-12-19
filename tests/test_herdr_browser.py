"""The OpenBot browser for Herdr agents, and the activity line, through the real bridge."""
import base64
import json
import re
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import herdr_browser  # noqa: E402
import openbot_browser_cli  # noqa: E402
from test_bridge import ONE_PIXEL_PNG, BridgeTests  # noqa: E402

RUN = "signed-run-assertion"
CLAUDE_WORKING = (Path(__file__).resolve().parent / "fixtures" / "screens" / "claude-running.txt").read_text()


class FakeOpenBot:
    """OpenBot's browser route: records what the gateway sent and answers like OpenBot."""

    def __init__(self, test):
        self.calls = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.calls.append(({k.lower(): v for k, v in self.headers.items()}, body))
                if self.headers.get("x-agent-fabric-credential") != "Bearer " + "Z" * 48 or body.get("run") != RUN:
                    answer = (401, {"error": "Not authorised."})
                elif body["action"] == "screenshot":
                    answer = (200, {"image": base64.b64encode(ONE_PIXEL_PNG).decode(), "url": "https://example.com/"})
                else:
                    answer = (200, {"title": "Example", "url": "https://example.com/", "text": "Hello from the page"})
                data = json.dumps(answer[1]).encode()
                self.send_response(answer[0])
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/agent-fabric/browser"


class CallbackAddress(unittest.TestCase):
    def test_only_https_or_a_private_address(self):
        ok = ["https://bot.example.com/api/agent-fabric/browser", "http://127.0.0.1:3000/api/agent-fabric/browser",
              "http://100.67.1.2:3000/api/agent-fabric/browser"]
        bad = ["", "http://bot.example.com/api", "https://user:pw@bot.example.com/api", "ftp://x/y",
               "https://bot.example.com/api?x=1"]
        for value in ok:
            self.assertEqual(herdr_browser.callback_url(value), value)
        for value in bad:
            self.assertIsNone(herdr_browser.callback_url(value), value)


class BrowserThroughTheBridge(BridgeTests):
    """Reuses the bridge harness (test_bridge.py); only the tests below run from this class."""

    def setUp(self):
        super().setUp()
        self.openbot = FakeOpenBot(self)
        self.bridge.PORT = self.server.server_port
        patcher = patch.object(herdr_browser, "CALLBACK_URL", self.openbot.url)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.agent_did = []

    def fake_command(self, *args, session=None, **kwargs):
        if args[:2] == ("agent", "prompt") and "Browse the example page" in args[3]:
            prompt = args[3]
            turn = re.search(r"python3 \S+openbot_browser_cli\.py (\S+) navigate", prompt)
            self.agent_did.append(("hint", bool(turn)))
            if turn:
                pane = next(a for a in self.roster[session] if a["pane_id"] == args[2])
                path = Path(turn.group(1))
                path = path if path.is_absolute() else Path(pane["cwd"]) / path
                self.agent_did.append(("credential on disk", "Z" * 48 in path.read_text()))
                for argv in ([str(path), "navigate", "https://example.com/"], [str(path), "screenshot"]):
                    self.agent_did.append((argv[1], openbot_browser_cli.main(argv)))
                self.turn_file = path
        return super().fake_command(*args, session=session, **kwargs)

    def browse(self, forwarded=True):
        message = self.message("Browse the example page")
        if forwarded:
            message["forwardedProps"] = {"openbotRun": RUN}
        status, body = self.request("POST", "/ag-ui", message)
        self.assertEqual(status, 200)
        return self.events(body)

    def test_an_agent_browses_on_the_persons_openbot_computer(self):
        events = self.browse()
        self.assertIn(("hint", True), self.agent_did)
        self.assertIn(("credential on disk", False), self.agent_did)
        self.assertIn(("navigate", 0), self.agent_did)
        self.assertIn(("screenshot", 0), self.agent_did)
        # OpenBot got the signed run and the credential OpenBot itself presented, nothing else.
        headers, body = self.openbot.calls[0]
        self.assertEqual(body, {"run": RUN, "action": "navigate", "url": "https://example.com/"})
        self.assertEqual(headers["x-agent-fabric-credential"], "Bearer " + "Z" * 48)
        # Every call names the gateway, never urllib's default signature (edge proxies may refuse it).
        for headers, _ in self.openbot.calls:
            self.assertEqual(headers["user-agent"], herdr_browser.USER_AGENT)
            self.assertNotIn("python-urllib", headers["user-agent"].lower())
        # The screenshot reached the reply through the existing outbox.
        reply = next(e for e in events if e.get("type") == "TEXT_MESSAGE_CONTENT")["delta"]
        self.assertIn("data:image/png;base64,", reply)
        # The turn is over: its file is gone and its key no longer works.
        self.assertFalse(self.turn_file.exists())
        self.assertFalse(herdr_browser._TURNS)

    def test_no_signed_run_means_no_browser(self):
        self.browse(forwarded=False)
        self.assertEqual(self.agent_did, [("hint", False)])
        self.assertEqual(self.openbot.calls, [])

    def test_unknown_keys_are_refused_without_reaching_openbot(self):
        status, body = self.request("POST", "/openbot-browser/" + "A" * 43, {"action": "read"}, auth=False)
        self.assertEqual(status, 404)
        self.assertEqual(self.openbot.calls, [])


class ActivityThroughTheBridge(BridgeTests):
    def setUp(self):
        super().setUp()
        self.bridge.ACTIVITY_SECONDS = 0.05

    def fake_command(self, *args, session=None, **kwargs):
        if args[:2] == ("agent", "read") and "visible" in args:
            return CLAUDE_WORKING
        if args[:2] == ("agent", "prompt"):
            time.sleep(0.4)
        return super().fake_command(*args, session=session, **kwargs)

    def test_progress_says_what_the_agent_is_doing_once_per_change(self):
        status, body = self.request("POST", "/ag-ui", self.message("Do some work"))
        lines = [e["value"] for e in self.events(body)
                 if e.get("name") == "agent-fabric.progress" and "line" in e.get("value", {})]
        self.assertEqual(lines, [{"state": "working", "line": "Listing files in current directory",
                                  "elapsedSeconds": 2}])

    def test_switched_off_keeps_the_bare_heartbeat(self):
        self.bridge.ACTIVITY_LINE = False
        self.bridge.HEARTBEAT_SECONDS = 0.1
        status, body = self.request("POST", "/ag-ui", self.message("Do some work"))
        progress = [e["value"] for e in self.events(body) if e.get("name") == "agent-fabric.progress"]
        self.assertTrue(progress)
        self.assertTrue(all("line" not in value for value in progress))


class Acting(unittest.TestCase):
    """snapshot, click, type, key and scroll: off unless switched on; never submit (BROWSER_ACT.md)."""

    def setUp(self):
        self.openbot = FakeOpenBot(self)
        for patcher in (patch.object(herdr_browser, "CALLBACK_URL", self.openbot.url),):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.key = "k" * 43
        herdr_browser._TURNS[self.key] = herdr_browser.Turn(RUN, "Bearer " + "Z" * 48, None, time.monotonic() + 60)
        self.addCleanup(herdr_browser._TURNS.pop, self.key, None)

    def test_off_unless_switched_on(self):
        with patch.dict("os.environ", {"OPENBOT_BROWSER_ACT": ""}):
            status, _ = herdr_browser.call(self.key, {"action": "click", "ref": "e1", "snapshotId": 1})
        self.assertEqual(status, 400)
        self.assertEqual(self.openbot.calls, [])

    def test_sends_only_known_fields_and_never_submit(self):
        with patch.dict("os.environ", {"OPENBOT_BROWSER_ACT": "1"}):
            ok = [herdr_browser.call(self.key, body)[0] for body in (
                {"action": "snapshot"},
                {"action": "type", "ref": "e1", "snapshotId": 2, "text": "Hello"},
                {"action": "key", "key": "Tab"},
                {"action": "scroll", "deltaY": -300},
            )]
            refused = [herdr_browser.call(self.key, body)[0] for body in (
                {"action": "type", "ref": "e1", "snapshotId": 2, "text": "x", "submit": True},
                {"action": "click", "ref": "e1"},
                {"action": "click", "ref": "e1", "snapshotId": True},
                {"action": "type", "ref": "e1", "snapshotId": 2, "text": "x" * 20_001},
                {"action": "key", "key": "Tab", "ref": "e1"},
                {"action": "drag"},
                {"action": "key", "key": " "},
                {"action": "key", "key": "Space", "ref": "e3", "snapshotId": 2},
                {"action": "key", "key": "Enter"},
                {"action": "key", "key": "Control+a"},
            )]
        self.assertEqual(ok, [200, 200, 200, 200])
        self.assertEqual(refused, [400] * 10)
        sent = [body for _, body in self.openbot.calls]
        self.assertEqual(sent[1], {"run": RUN, "action": "type", "ref": "e1", "snapshotId": 2, "text": "Hello"})
        self.assertTrue(all("submit" not in body for body in sent))

    def test_the_prompt_mentions_acting_only_when_on(self):
        turn = Path("/x/browser.json")
        with patch.dict("os.environ", {"OPENBOT_BROWSER_ACT": ""}):
            self.assertNotIn("snapshot", herdr_browser.prompt_hint(turn, "browser.json", Path("cli.py")))
        with patch.dict("os.environ", {"OPENBOT_BROWSER_ACT": "1"}):
            hint = herdr_browser.prompt_hint(turn, "browser.json", Path("cli.py"))
        self.assertIn("snapshot", hint)
        self.assertIn("never press the final Post", hint)

    def test_cli_arguments(self):
        import io
        body = openbot_browser_cli.request_body
        self.assertEqual(body(["t", "click", "e3", "7"]), {"action": "click", "ref": "e3", "snapshotId": 7})
        self.assertEqual(body(["t", "type", "e1", "7", "-"], io.StringIO("Long\narticle")),
                         {"action": "type", "ref": "e1", "snapshotId": 7, "text": "Long\narticle"})
        self.assertEqual(body(["t", "type", "e1", "7", "two", "words"])["text"], "two words")
        self.assertEqual(body(["t", "key", "Tab"]), {"action": "key", "key": "Tab"})
        self.assertEqual(body(["t", "scroll", "-200"]), {"action": "scroll", "deltaY": -200})
        for bad in (["t", "key", "Space"], ["t", "key", "Enter"], ["t", "click", "e3"], ["t", "click", "e3", "x"], ["t", "scroll", "up"], ["t", "drag"], ["t", "read", "x"]):
            self.assertIsNone(body(bad), bad)
        listing = openbot_browser_cli.show("snapshot", {"snapshotId": 7, "url": "https://example.com/", "canAct": True,
                                                       "elements": [{"ref": "e2", "role": "textbox", "name": "Password",
                                                                     "type": "password", "personOnly": "x"}]})
        self.assertIn("e2 textbox \"Password\" type=password (the person fills this in)", listing)


class InstallerPins(unittest.TestCase):
    def test_install_sh_pins_the_new_modules_as_they_are(self):
        import hashlib
        root = Path(__file__).resolve().parents[1]
        installer = (root / "install.sh").read_text()
        for module in ("activity_line.py", "herdr_browser.py", "openbot_browser_cli.py"):
            digest = hashlib.sha256((root / module).read_bytes()).hexdigest()
            self.assertIn(f'[{module}]="{digest}"', installer, f"update install.sh's pin for {module}")


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(CallbackAddress))
    suite.addTests(loader.loadTestsFromTestCase(InstallerPins))
    suite.addTests(loader.loadTestsFromTestCase(Acting))
    for case in (BrowserThroughTheBridge, ActivityThroughTheBridge):
        for name in vars(case):
            if name.startswith("test_"):
                suite.addTest(case(name))
    return suite


if __name__ == "__main__":
    unittest.main()
