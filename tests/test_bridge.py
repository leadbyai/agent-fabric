"""Offline tests. No real Herdr session or production endpoint is touched."""

import base64
import http.client
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch


ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/"
    "5XcAAAAASUVORK5CYII="
)


PACKAGE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PACKAGE_ROOT))
BRIDGE_PATH = PACKAGE_ROOT / "release" / "bridge.py"
if not BRIDGE_PATH.is_file():
    BRIDGE_PATH = PACKAGE_ROOT / "bridge.py"



def _key_base():
    """A folder chain the key-file checks accept: /tmp when it is root-owned and sticky (then each
    test's own 0700 folder below it), whatever TMPDIR is."""
    try:
        st = os.stat("/tmp")
        return "/tmp" if st.st_uid == 0 and st.st_mode & 0o1000 else None
    except OSError:
        return None


KEY_BASE = _key_base()

class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "demo").mkdir()
        (root / "pricing").mkdir()
        (root / "other").mkdir()
        self.roster = {
            "Main": [
                {"pane_id": "wA:p1", "name": "demo", "terminal_title_stripped": "Demo",
                 "agent_status": "done", "cwd": str(root / "demo")},
                {"pane_id": "w3:p1", "name": "pricing", "terminal_title_stripped": "Pricing",
                 "agent_status": "idle", "cwd": str(root / "pricing")},
            ],
            "Other": [{"pane_id": "w1:p2", "terminal_title_stripped": "Other Agent",
                       "agent_status": "working", "cwd": str(root / "other")}],
        }
        self.prompts = []
        self.replies = {}
        env = {
            "HERDR_SESSION": "Main",
            "HERDR_SESSIONS": "Main,Other,Review",
            "HERDR_AGENT_TARGET": "demo",
            "OPENBOT_BRIDGE_TOKEN": "Z" * 48,
            "OPENBOT_BRIDGE_ALLOWED_ROOTS": str(root),
            "OPENBOT_BRIDGE_WORKDIR": str(root / "demo"),
            "OPENBOT_BRIDGE_ARTIFACT_DIR": str(root / "artifacts"),
            "OPENBOT_BRIDGE_PUBLIC_ORIGIN": "https://lbai-agents.leadbyai.bot",
            "OPENBOT_BRIDGE_ARTIFACT_MODE": "inline",
        }
        with patch.dict(os.environ, env):
            spec = importlib.util.spec_from_file_location("bridge_test", BRIDGE_PATH)
            self.bridge = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.bridge)
        self.bridge.command = self.fake_command
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self.bridge.Handler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def fake_command(self, *args, session=None, **kwargs):
        if session == "Review":
            raise RuntimeError("server_not_running")
        agents = self.roster.get(session, [])
        if args[:2] == ("agent", "list"):
            return json.dumps({"result": {"agents": agents}})
        if args[:2] == ("agent", "get"):
            target = args[2]
            found = next((a for a in agents if a["pane_id"] == target or a.get("name") == target), None)
            if not found:
                raise RuntimeError("No such agent")
            return json.dumps({"result": {"agent": found}})
        if args[:2] == ("agent", "prompt"):
            pane_id, prompt = args[2], args[3]
            self.prompts.append((session, pane_id, prompt))
            marker = re.search(r"OPENBOT_BEGIN_([A-F0-9]{16})", prompt).group(1)
            if "Create a screenshot" in prompt:
                current = next(a for a in agents if a["pane_id"] == pane_id)
                outbox = Path(current["cwd"]) / ".openbot-outbox" / marker
                (outbox / "screen.png").write_bytes(ONE_PIXEL_PNG)
                response = "Created screenshot."
                if "without marker" not in prompt:
                    response += "\nOPENBOT_IMAGE: screen.png"
            else:
                response = f"Reply from {session}/{pane_id}"
            self.replies[(session, pane_id)] = (
                f"OPENBOT_BEGIN_{marker}\n{response}\nOPENBOT_END_{marker}"
            )
            return '{"result":{"agent_status":"done"}}'
        if args[:2] == ("agent", "read"):
            return self.replies[(session, args[2])]
        raise AssertionError(f"Unexpected Herdr command {args}")

    def request(self, method, path, data=None, auth=True, raw=False, token=None):
        con = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + (token or "Z" * 48)
        con.request(method, path, body=json.dumps(data) if data is not None else None,
                    headers=headers)
        response = con.getresponse()
        status, payload = response.status, response.read()
        con.close()
        return status, payload if raw else payload.decode("utf-8")

    @staticmethod
    def message(text, file=None):
        content = [{"type": "text", "text": text}]
        if file:
            content.append({"type": "text", "text": f'Attached file "test.csv":\n\n{file}'})
        return {"threadId": "t1", "runId": "r1", "messages": [{"role": "user", "content": content}]}

    def test_discovery_shows_offline_session_and_new_agents(self):
        self.roster["Main"].append({"pane_id": "wD:p2", "agent_status": "blocked",
                                    "terminal_title_stripped": "QA", "cwd": self.tmp.name})
        status, body = self.request("GET", "/agents")
        self.assertEqual(status, 200)
        sessions = json.loads(body)["sessions"]
        self.assertEqual([s["online"] for s in sessions], [True, True, False])
        self.assertEqual(sessions[0]["agents"][-1]["title"], "QA")
        status, body = self.request("GET", "/attention")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["blocked"][0]["pane_id"], "wD:p2")
        self.assertEqual(json.loads(body)["offline_sessions"], ["Review"])

    def test_legacy_route_still_works(self):
        status, body = self.request("POST", "/ag-ui", self.message("Hello demo"))
        self.assertEqual(status, 200)
        self.assertIn("Reply from Main/wA:p1", body)
        self.assertEqual(self.prompts[-1][1], "wA:p1")

    def test_per_agent_route_and_attachment_workdir(self):
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui",
                                    self.message("Read this CSV", "name,amount\nSample,42f\n"))
        self.assertEqual(status, 200)
        self.assertIn("RUN_FINISHED", body)
        inbox = Path(self.tmp.name) / "pricing" / ".openbot-inbox"
        self.assertEqual(len(list(inbox.glob("*/1-test.csv"))), 1)
        self.assertFalse((Path(self.tmp.name) / "demo" / ".openbot-inbox").exists())

    def test_stopped_or_unknown_agent_never_gets_prompt(self):
        status, body = self.request("POST", "/sessions/Review/agents/w1:p1/ag-ui",
                                    self.message("Hello"))
        self.assertEqual(status, 503)
        status, body = self.request("POST", "/sessions/Other/agents/w9:p1/ag-ui",
                                    self.message("Hello"))
        self.assertEqual(status, 404)
        self.assertEqual(self.prompts, [])

    def test_busy_agent_is_not_prompted(self):
        status, body = self.request("POST", "/sessions/Other/agents/w1:p2/ag-ui",
                                    self.message("Hello"))
        self.assertEqual(status, 409)
        self.assertEqual(self.prompts, [])

    def test_unauthorized_calls_rejected(self):
        self.assertEqual(self.request("GET", "/agents", auth=False)[0], 401)
        self.assertEqual(self.request("POST", "/ag-ui", self.message("Hello"), auth=False)[0], 401)
        self.assertEqual(self.prompts, [])

    def use_route_tokens(self):
        import hashlib
        self.tok_pricing, self.tok_other = "P" * 43, "O" * 43
        self.bridge.TOKEN = ""
        self.bridge.ROUTE_HASHES = {
            ("Main", "w3:p1"): hashlib.sha256(self.tok_pricing.encode()).hexdigest(),
            ("Other", "w1:p2"): hashlib.sha256(self.tok_other.encode()).hexdigest()}

    def test_route_token_file_parsing(self):
        import hashlib
        a, b = (hashlib.sha256(x.encode()).hexdigest() for x in ("a", "b"))
        parsed = self.bridge.parse_route_hashes(f"# c\nMain/w3:p1 {a}\nOther/w1:p2 {b.upper()} # x\n")
        self.assertEqual(parsed, {("Main", "w3:p1"): a, ("Other", "w1:p2"): b})
        for bad in (f"Main/w3:p1 {a}\nMain/w3:p1 {b}\n", f"Main/w3:p1 {a}\nOther/w1:p2 {a}\n",
                    f"Main {a}\n", f"Main/notapane {a}\n", f"Main/w3:p1 {a[:-1]}\n"):
            with self.assertRaises(ValueError):
                self.bridge.parse_route_hashes(bad)

    def test_credential_scope_function(self):
        import hashlib
        scope = self.bridge.credential_scope
        routes = {("Main", "w3:p1"): hashlib.sha256(b"P" * 43).hexdigest()}
        self.assertEqual(scope("Bearer " + "P" * 43, route_hashes=routes), frozenset({("Main", "w3:p1")}))
        self.assertIsNone(scope("Bearer " + "Q" * 43, route_hashes=routes))
        self.assertIsNone(scope("Bearer " + routes[("Main", "w3:p1")], route_hashes=routes))  # hash is not the token
        self.assertIsNone(scope("P" * 43, route_hashes=routes))
        wide = hashlib.sha256(b"W" * 43).hexdigest()
        self.assertEqual(scope("Bearer " + "W" * 43, token_sha256=wide), self.bridge.ALL_ROUTES)
        self.assertIsNone(scope("Bearer " + "W" * 44, token_sha256=wide))
        self.assertEqual(scope("Bearer " + "Z" * 48, token="Z" * 48), self.bridge.ALL_ROUTES)
        self.assertIsNone(scope("Bearer " + "Z" * 47, token="Z" * 48))
        self.assertIsNone(scope("", token=""))

    def test_route_token_reaches_only_its_agent(self):
        self.use_route_tokens()
        self.assertEqual(self.request("GET", "/agents")[0], 401)  # bridge-wide token no longer accepted
        status, body = self.request("GET", "/agents", token=self.tok_pricing)
        self.assertEqual(status, 200)
        sessions = json.loads(body)["sessions"]
        self.assertEqual([(s["name"], [a["pane_id"] for a in s["agents"]]) for s in sessions],
                         [("Main", ["w3:p1"])])
        # Another agent's route, and the legacy route, are refused without prompting.
        self.assertEqual(self.request("POST", "/sessions/Main/agents/wA:p1/ag-ui", self.message("x"),
                                      token=self.tok_pricing)[0], 404)
        self.assertEqual(self.request("POST", "/sessions/Other/agents/w1:p2/ag-ui", self.message("x"),
                                      token=self.tok_pricing)[0], 404)
        self.assertEqual(self.request("POST", "/ag-ui", self.message("x"), token=self.tok_pricing)[0], 404)
        self.assertEqual(self.request("GET", "/agent", token=self.tok_pricing)[0], 404)
        self.assertEqual(self.prompts, [])
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("Hello"),
                                    token=self.tok_pricing)
        self.assertEqual(status, 200)
        self.assertIn("Reply from Main/w3:p1", body)
        self.assertEqual([(s, p) for s, p, _ in self.prompts], [("Main", "w3:p1")])

    def test_route_token_scopes_request_status_and_attention(self):
        self.use_route_tokens()
        self.bridge.LEDGER = self.bridge.RequestLedger(str(Path(self.tmp.name) / "scoped.sqlite3"))
        key = self.bridge.RequestLedger.key("Main", "w3:p1", "t1", "r1")
        self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("Hello"), token=self.tok_pricing)
        self.assertEqual(self.request("GET", f"/requests/{key}", token=self.tok_pricing)[0], 200)
        self.assertEqual(self.request("GET", f"/requests/{key}", token=self.tok_other)[0], 404)
        status, body = self.request("GET", "/attention", token=self.tok_other)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["offline_sessions"], [])  # Review is outside this token's scope

    def use_client_keys(self, text):
        folder = tempfile.TemporaryDirectory(dir=KEY_BASE)
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "client-keys.sha256"
        path.write_text(text)
        os.chmod(path, 0o600)
        self.client_keys_path = path
        self.bridge.CLIENT_KEYS = self.bridge.client_keys.ClientKeys(path, "herdr", log=lambda m: None,
                                                                     owners={os.geteuid()})

    def test_client_key_whole_session_reaches_new_panes_only_there(self):
        import hashlib
        web = "C" * 43
        self.use_route_tokens()  # OpenBot on per-agent keys, as on a hash-only gateway
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(web.encode()).hexdigest()}\n")
        # OpenBot's own key is unchanged.
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("Hi"),
                                    token=self.tok_pricing)
        self.assertEqual(status, 200)
        # The app key lists only Main, including a pane that appeared after the key was made.
        self.roster["Main"].append({"pane_id": "w7:p4", "name": "helper", "terminal_title_stripped": "Helper",
                                    "agent_status": "idle", "cwd": str(Path(self.tmp.name) / "demo")})
        status, body = self.request("GET", "/agents", token=web)
        self.assertEqual(status, 200)
        self.assertEqual([(s["name"], sorted(a["pane_id"] for a in s["agents"]))
                          for s in json.loads(body)["sessions"]], [("Main", ["w3:p1", "w7:p4", "wA:p1"])])
        status, body = self.request("POST", "/sessions/Main/agents/w7:p4/ag-ui", self.message("Hello helper"),
                                    token=web)
        self.assertEqual(status, 200)
        self.assertIn("Reply from Main/w7:p4", body)
        # Nothing outside Main, and not the legacy single-agent route.
        before = len(self.prompts)
        self.assertEqual(self.request("POST", "/sessions/Other/agents/w1:p2/ag-ui", self.message("x"),
                                      token=web)[0], 404)
        self.assertEqual(self.request("POST", "/ag-ui", self.message("x"), token=web)[0], 401)   # not listed
        self.assertEqual(len(self.prompts), before)
        # Revoked by editing the file: refused at the next request, no restart.
        self.client_keys_path.write_text("# none\n")
        os.utime(self.client_keys_path, ns=(time.time_ns(), time.time_ns() + 2_000_000_000))
        self.assertEqual(self.request("GET", "/agents", token=web)[0], 401)
        self.assertEqual(self.request("GET", "/agents", token=self.tok_pricing)[0], 200)

    def test_client_key_beside_bridge_wide_token(self):
        import hashlib
        web = "C" * 43
        self.use_client_keys(f"openwebui Other/w1:p2 {hashlib.sha256(web.encode()).hexdigest()}\n")
        self.assertEqual(self.request("GET", "/agents")[0], 200)              # bridge-wide key as before
        status, body = self.request("GET", "/agents", token=web)
        self.assertEqual([(s["name"], [a["pane_id"] for a in s["agents"]])
                          for s in json.loads(body)["sessions"]], [("Other", ["w1:p2"])])
        self.assertEqual(self.request("GET", "/agent", token=web)[0], 401)   # not on the client allowlist

    def test_client_key_never_sees_openbot_requests(self):
        import hashlib
        web = "C" * 43
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(web.encode()).hexdigest()}\n")
        self.bridge.LEDGER = self.bridge.RequestLedger(str(Path(self.tmp.name) / "clients.sqlite3"))
        openbot_key = self.bridge.RequestLedger.key("Main", "w3:p1", "t1", "r1")
        self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("OpenBot user"))
        self.assertEqual(self.request("GET", f"/requests/{openbot_key}")[0], 200)          # OpenBot: as before
        self.assertEqual(self.request("GET", f"/requests/{openbot_key}", token=web)[0], 404)
        # A client posting OpenBot's own thread and run ids gets its own ledger row, not OpenBot's reply.
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("OpenBot user"),
                                    token=web)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.prompts), 2)
        client_key = self.bridge.RequestLedger.key("Main", "w3:p1", "client-openwebui/t1", "r1")
        self.assertEqual(self.request("GET", f"/requests/{client_key}", token=web)[0], 200)
        # /attention lists no OpenBot request ids to a client key.
        with self.bridge.LEDGER._open() as db:
            db.execute("UPDATE requests SET state='uncertain'")
        ids = lambda token: [r["id"] for r in json.loads(self.request("GET", "/attention", token=token)[1])
                             ["unresolved_requests"]]
        self.assertEqual(sorted(ids(None)), sorted([openbot_key, client_key]))
        self.assertEqual(ids(web), [client_key])

    def test_client_keys_cannot_fill_the_queue(self):
        import hashlib
        web = "C" * 43
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(web.encode()).hexdigest()}\n")
        limits = self.bridge.CLIENT_REQUESTS
        for _ in range(limits.per_client):
            self.assertTrue(limits.take_slot("openwebui"))
        try:
            status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("x"), token=web)
            self.assertEqual((status, json.loads(body)["code"]), (503, "client_capacity"))
            self.assertEqual(self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("y"))[0], 200)
        finally:
            for _ in range(limits.per_client):
                limits.release_slot("openwebui")
        self.assertEqual(self.request("POST", "/sessions/Main/agents/wA:p1/ag-ui", self.message("z"), token=web)[0], 200)
        self.assertTrue(limits.take_slot("openwebui"))      # the finished request gave its slot back
        limits.release_slot("openwebui")

    def test_client_model_switch_is_opt_in(self):
        import hashlib
        web, ops = "C" * 43, "D" * 43
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(web.encode()).hexdigest()}\n"
                             f"ops Main/* {hashlib.sha256(ops.encode()).hexdigest()} model-switch\n")
        self.bridge.MODEL_SWITCH = True
        status, body = self.request("PUT", "/sessions/Main/agents/w3:p1/model", {"model": "x"}, token=web)
        self.assertEqual((status, json.loads(body)["error"]), (403, "model_switch_not_allowed"))
        status, body = self.request("PUT", "/sessions/Main/agents/w3:p1/model", {"model": "x"}, token=ops)
        self.assertNotEqual(json.loads(body).get("error"), "model_switch_not_allowed")
        status, body = self.request("PUT", "/sessions/Main/agents/w3:p1/model", {"model": "x"})
        self.assertNotEqual(json.loads(body).get("error"), "model_switch_not_allowed")

    def test_client_key_revoked_while_queued_sends_nothing(self):
        import hashlib
        web = "C" * 43
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(web.encode()).hexdigest()}\n")
        keys = self.bridge.CLIENT_KEYS
        real = keys.herdr_grant
        calls = []

        def grant(header, all_routes, discovery):
            calls.append(1)
            return real(header, all_routes, discovery) if len(calls) == 1 else (None, None, False)
        keys.herdr_grant = grant
        self.bridge.LEDGER = self.bridge.RequestLedger(str(Path(self.tmp.name) / "revoked.sqlite3"))
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui",
                                    self.message("x", file="a,b\n1,2"), token=web)
        self.assertEqual(status, 401)                     # no busy wait here: refused before any stream
        self.assertEqual(self.prompts, [])
        # Nothing was staged into the agent's folder, and no request id was recorded for the client.
        self.assertFalse(list((Path(self.tmp.name) / "pricing").rglob("test.csv")))
        key = self.bridge.RequestLedger.key("Main", "w3:p1", "client-openwebui/t1", "r1")
        self.assertIsNone(self.bridge.CLIENT_REQUESTS.owner(key))

    def test_openbot_keys_cannot_name_client_threads(self):
        import hashlib
        message = self.message("x")
        message["threadId"] = "client-openwebui/t1"
        self.assertEqual(self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", message)[0], 200)  # feature off
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(b'C' * 43).hexdigest()}\n")
        message["runId"] = "r2"
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", message)
        self.assertEqual(status, 400)
        self.assertEqual(len(self.prompts), 1)

    def test_client_key_gets_no_browser_or_file_hand_back(self):
        import hashlib
        web = "C" * 43
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(web.encode()).hexdigest()}\n")
        opened = []
        message = self.message("x")
        message["forwardedProps"] = {"openbotRun": {"id": "r", "token": "t"}}
        with patch.object(self.bridge.herdr_browser, "open_turn", lambda *a, **k: opened.append(a) or None):
            self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", message, token=web)
        self.assertEqual(opened, [])
        self.assertEqual(len(self.prompts), 1)
        handler = self.bridge.Handler.__new__(self.bridge.Handler)
        handler.client = "openwebui"
        self.assertFalse(handler.offers_send_file({"tools": [{"name": "send_file"}]}))

    def test_client_keys_reach_only_listed_routes(self):
        import hashlib
        web = "C" * 43
        self.use_client_keys(f"openwebui * {hashlib.sha256(web.encode()).hexdigest()}\n")
        logs = []
        with patch.object(self.bridge.Handler, "log_message", lambda h, fmt, *a: logs.append(fmt % a)):
            # Unlisted routes, existing and new: 401 to a client key, as before to OpenBot's own key.
            self.assertEqual(self.request("GET", "/agent", token=web)[0], 401)
            self.assertEqual(self.request("GET", "/agent")[0], 200)
            self.assertEqual(self.request("GET", "/some-new-route", token=web)[0], 401)
            self.assertEqual(self.request("GET", "/some-new-route")[0], 404)
            self.assertEqual(self.request("POST", "/ag-ui", self.message("x"), token=web)[0], 401)
            self.assertEqual(self.request("DELETE", "/agents", token=web)[0], 501)   # no such method at all
            # Listed routes work.
            self.assertEqual(self.request("GET", "/agents", token=web)[0], 200)
            self.assertEqual(self.request("GET", "/attention", token=web)[0], 200)
            self.assertEqual(self.request("GET", "/sessions/Main/agents/w3:p1/model", token=web)[0], 200)
        self.assertIn("client=openwebui refused GET /some-new-route", logs)
        self.assertIn("client=openwebui refused POST /ag-ui", logs)
        allowed = self.bridge.client_route_allowed
        self.assertTrue(allowed("GET", "/requests/" + "a" * 64))
        self.assertFalse(allowed("GET", "/requests/abc"))
        self.assertTrue(allowed("POST", "/sessions/Main/agents/w3:p1/ag-ui"))
        self.assertFalse(allowed("POST", "/sessions/Main/agents/w3:p1/model"))
        self.assertTrue(allowed("PUT", "/sessions/Main/agents/w3:p1/model"))
        self.assertFalse(allowed("PUT", "/agents"))
        self.assertFalse(allowed("GET", "/health/../agent"))

    def test_client_run_limit_ends_only_client_runs(self):
        handler = self.bridge.Handler.__new__(self.bridge.Handler)
        handler.check_client_run_limit()                       # OpenBot's own request: no limit
        self.assertEqual(handler.client_capped(123.0), 123.0)
        handler.client_deadline = time.monotonic() - 1
        self.assertLess(handler.client_capped(time.monotonic() + 3600), time.monotonic())
        with self.assertRaisesRegex(RuntimeError, "run limit"):
            handler.check_client_run_limit()

    def test_client_run_limit_over_http(self):
        import hashlib
        web = "C" * 43
        self.use_client_keys(f"openwebui Main/* {hashlib.sha256(web.encode()).hexdigest()}\n")
        self.bridge.CLIENT_RUN_SECONDS = 0                     # already over: the run ends for the client
        self.bridge.RECOVERY_SECONDS = 1
        self.bridge.ACTIVE_WAIT_SECONDS = 1
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", self.message("x"), token=web)
        self.assertIn("run limit", body)
        self.assertTrue(self.bridge.CLIENT_REQUESTS.take_slot("openwebui"))   # its slot was given back
        self.bridge.CLIENT_REQUESTS.release_slot("openwebui")
        status, body = self.request("POST", "/sessions/Main/agents/wA:p1/ag-ui", self.message("y"))
        self.assertIn("Reply from Main/wA:p1", body)          # OpenBot's own key: unchanged

    def test_bind_host_policy(self):
        self.bridge.check_bind_host("127.0.0.1")
        self.bridge.check_bind_host("100.100.1.2")
        for bad in ("0.0.0.0", "192.168.1.5", "8.8.8.8"):
            with self.assertRaises(ValueError):
                self.bridge.check_bind_host(bad)

    def test_multi_page_instruction_reaches_herdr_without_truncation(self):
        prompt = "Please complete the following checklist.\n" + ("A" * 12000)
        status, body = self.request("POST", "/ag-ui", self.message(prompt))
        self.assertEqual(status, 200)
        self.assertIn("RUN_FINISHED", body)
        self.assertIn(prompt, self.prompts[-1][2])

    def test_utf8_large_instruction_is_staged_without_truncation(self):
        # A four-byte character exceeds Linux's per-argument safe size, and
        # must be passed as a private file rather than rejected or truncated.
        prompt = "🚆" * ((self.bridge.MAX_PROMPT_BYTES // 4) + 1)
        status, body = self.request("POST", "/ag-ui", self.message(prompt))
        self.assertEqual(status, 200)
        self.assertIn("RUN_FINISHED", body)
        self.assertNotIn(prompt, self.prompts[-1][2])
        self.assertIn("full-user-instructions.txt", self.prompts[-1][2])
        staged = list((Path(self.tmp.name) / "demo" / ".openbot-inbox").glob(
            "*/1-full-user-instructions.txt"
        ))
        self.assertEqual(len(staged), 1)
        self.assertEqual(staged[0].read_text(), prompt)

    def test_screenshot_sent_from_openbot_reaches_correct_agent(self):
        message = {"threadId": "t1", "runId": "r1", "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Describe the screenshot"},
            {"type": "image", "source": {
                "type": "data", "mimeType": "image/png",
                "value": base64.b64encode(ONE_PIXEL_PNG).decode("ascii"),
            }, "metadata": {"filename": "capture.png"}},
        ]}]}
        status, body = self.request("POST", "/sessions/Main/agents/w3:p1/ag-ui", message)
        self.assertEqual(status, 200)
        self.assertIn("RUN_FINISHED", body)
        paths = list((Path(self.tmp.name) / "pricing" / ".openbot-inbox").glob(
            "*/1-capture.png"
        ))
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0].read_bytes(), ONE_PIXEL_PNG)
        self.assertIn("1-capture.png", self.prompts[-1][2])

    def test_screenshot_from_agent_is_embedded_in_authenticated_chat(self):
        status, body = self.request("POST", "/ag-ui", self.message("Create a screenshot"))
        self.assertEqual(status, 200)
        self.assertIn("RUN_FINISHED", body)
        self.assertIn("data:image/png;base64,", body)
        self.assertIn(base64.b64encode(ONE_PIXEL_PNG).decode("ascii"), body)
        self.assertNotIn("https://lbai-agents.leadbyai.bot/artifacts/", body)
        # Inline mode exposes no unauthenticated public artifact endpoint.
        self.assertEqual(self.request("GET", "/artifacts/" + "x" * 43 + ".png", auth=False)[0], 404)

    # ---------------------------------------------------------------- OpenBot 1.2+: send_file (dual mode)
    SEND_FILE_TOOL = {"name": "send_file", "description": "Send a file", "parameters": {"type": "object"}}

    def herdr_log(self):
        """Every Herdr command from here on, to prove what reached (or never reached) the pane."""
        log = []
        original = self.bridge.command

        def logged(*args, **kwargs):
            log.append(args[:2])
            return original(*args, **kwargs)
        self.bridge.command = logged
        self.addCleanup(setattr, self.bridge, "command", original)
        return log

    @staticmethod
    def sse_events(body):
        return [json.loads(line[5:]) for line in body.splitlines() if line.startswith("data:")]

    def test_send_file_offered_pictures_go_back_as_its_tool_calls(self):
        status, body = self.request("POST", "/ag-ui", {**self.message("Create a screenshot"),
                                                       "tools": [self.SEND_FILE_TOOL]})
        self.assertEqual(status, 200)
        events = self.sse_events(body)
        types = [e["type"] for e in events]
        args = [json.loads(e["delta"]) for e in events if e["type"] == "TOOL_CALL_ARGS"]
        self.assertEqual([a["name"] for a in args], ["screen.png"])
        self.assertEqual(base64.b64decode(args[0]["content"]), ONE_PIXEL_PNG)
        self.assertTrue(all(e["toolCallName"] == "send_file" for e in events if e["type"] == "TOOL_CALL_START"))
        self.assertLess(types.index("TEXT_MESSAGE_END"), types.index("TOOL_CALL_START"))
        self.assertLess(types.index("TOOL_CALL_END"), types.index("RUN_FINISHED"))
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertNotIn("data:image/png;base64,", text)
        self.assertNotIn("OPENBOT_IMAGE:", text)

    def test_send_file_takes_pictures_only_and_refuses_credentials_and_keys(self):
        outbox = Path(self.tmp.name) / "demo" / ".openbot-outbox" / "SENDFILE1"
        outbox.mkdir(parents=True)
        (outbox / "shot.png").write_bytes(ONE_PIXEL_PNG)
        (outbox / "dump.json").write_text("{}")
        (outbox / "page.html").write_text("<html>")
        (outbox / "key.png").write_bytes(ONE_PIXEL_PNG + b"-----BEGIN OPENSSH PRIVATE KEY-----")
        (outbox / "fake.png").write_bytes(b"not a picture")
        reply, files = self.bridge.collect_for_send_file("Done.", outbox)
        self.assertEqual([name for name, _ in files], ["shot.png"], "only pictures: JSON and HTML stay behind")
        self.assertIn("key.png: contains a private key", reply)
        self.assertIn("fake.png: not a PNG, JPEG or WebP picture", reply)

    # ---- review fixes (S1-S6) --------------------------------------------------------------------
    FIXTURES = Path(__file__).resolve().parent / "fixtures" / "openbot-1.2.14"

    def fixture(self, name):
        return json.loads((self.FIXTURES / f"{name}.json").read_text())["body"]

    def test_real_1_2_14_continuations_never_reach_the_pane_and_the_next_turn_does(self):
        log = self.herdr_log()
        prompts_before = len(self.prompts)
        for name in ("continuation-1to1", "continuation-group"):
            status, body = self.request("POST", "/ag-ui", self.fixture(name))
            self.assertEqual(status, 200, name)
            self.assertEqual([e["type"] for e in self.sse_events(body)], ["RUN_STARTED", "RUN_FINISHED"], name)
        self.assertEqual(len(self.prompts), prompts_before)
        self.assertNotIn(("agent", "prompt"), log)
        self.assertIsNone(self.bridge.send_file_continuation(self.fixture("next-turn-after-send-file")))

    def test_a_trailing_system_note_still_never_reaches_the_pane(self):
        log = self.herdr_log()
        body = self.continuation([{"ok": True}])
        body["messages"].append({"id": "s9", "role": "system", "content": "a note OpenBot added"})
        prompts_before = len(self.prompts)
        status, _ = self.request("POST", "/ag-ui", body)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.prompts), prompts_before)
        self.assertNotIn(("agent", "prompt"), log)

    def test_the_continuation_is_answered_before_the_pane_is_looked_up(self):
        log = self.herdr_log()
        status, _ = self.request("POST", "/sessions/Main/agents/w9:p9/ag-ui", self.continuation([{"ok": True}]))
        self.assertEqual(status, 200)
        self.assertEqual(log, [], "no Herdr command at all")

    def test_a_reply_folder_error_keeps_the_reply_with_a_note(self):
        def boom(*args, **kwargs):
            raise FileNotFoundError("reply folder removed")
        with patch.object(self.bridge, "collect_for_send_file", boom):
            status, body = self.request("POST", "/ag-ui", {**self.message("Create a screenshot"),
                                                           "tools": [self.SEND_FILE_TOOL]})
        events = self.sse_events(body)
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertIn("Created screenshot.", text)
        self.assertIn("Not attached: the files could not be read.", text)
        reply, files = self.bridge.collect_for_send_file("Done.", Path(self.tmp.name) / "gone" / "box")
        self.assertEqual(files, [])
        self.assertIn("Not attached: the files could not be read.", reply)

    def test_credential_names_and_key_blocks(self):
        self.assertTrue(all(self.bridge._looks_like_credential(n) for n in (
            "credentials", "config", "token.json", "client_secret_9.json", "id.ppk", "svc.token", ".env")))
        self.assertFalse(self.bridge._looks_like_credential("chart.png"))
        self.assertTrue(self.bridge._PRIVATE_KEY_RE.search(b"x-----BEGIN PGP PRIVATE KEY BLOCK-----"))
        self.assertTrue(self.bridge._PRIVATE_KEY_RE.search(b"PuTTY-User-Key-File-3: ssh-rsa"))

    def test_the_refused_file_is_named_from_the_call(self):
        body = self.continuation([{"ok": False, "error": "too big"}])
        body["messages"][1]["toolCalls"][0]["function"]["arguments"] = json.dumps({"name": "big.png", "content": "eA=="})
        status, data = self.request("POST", "/ag-ui", body)
        self.assertIn("big.png: too big", data)

    def test_without_send_file_in_tools_the_inline_picture_is_kept(self):
        status, body = self.request("POST", "/ag-ui", self.message("Create a screenshot"))
        self.assertIn("data:image/png;base64,", body)
        self.assertNotIn("TOOL_CALL", body)

    def continuation(self, results, run="run-cont"):
        calls = [{"id": f"call_{i}", "type": "function", "function": {"name": "send_file", "arguments": "{}"}}
                 for i in range(len(results))]
        return {"threadId": "thread-1", "runId": run, "tools": [self.SEND_FILE_TOOL],
                "messages": [{"id": "m1", "role": "user", "content": "Create a screenshot"},
                             {"id": "a1", "role": "assistant", "content": "Created screenshot.", "toolCalls": calls}]
                + [{"id": f"t{i}", "role": "tool", "toolCallId": f"call_{i}", "content": json.dumps(r)}
                   for i, r in enumerate(results)]}

    def test_the_send_file_continuation_never_reaches_the_pane(self):
        log = self.herdr_log()
        prompts_before = len(self.prompts)
        ok = {"ok": True, "file": {"attachmentId": "a" * 36, "name": "screen.png", "mimeType": "image/png"}}
        for path in ("/ag-ui", "/sessions/Main/agents/w3:p1/ag-ui"):
            with self.subTest(path=path):
                status, body = self.request("POST", path, self.continuation([ok]))
                self.assertEqual(status, 200)
                self.assertEqual([e["type"] for e in self.sse_events(body)], ["RUN_STARTED", "RUN_FINISHED"])
        self.assertEqual(len(self.prompts), prompts_before, "nothing typed into any pane")
        self.assertNotIn(("agent", "prompt"), log)
        self.assertNotIn(("agent", "read"), log, "the pane is not even read")

    def test_a_refused_file_is_said_in_the_continuation_still_without_the_pane(self):
        log = self.herdr_log()
        status, body = self.request("POST", "/ag-ui", self.continuation(
            [{"ok": True}, {"ok": False, "name": "tool.exe", "error": "tool.exe can't be sent."}]))
        self.assertEqual(status, 200)
        self.assertIn("tool.exe can't be sent.", body)
        self.assertNotIn(("agent", "prompt"), log)

    def test_a_person_message_after_the_results_is_an_ordinary_run(self):
        body = self.continuation([{"ok": True}])
        body["messages"].append({"id": "m2", "role": "user", "content": "and another thing"})
        prompts_before = len(self.prompts)
        status, _ = self.request("POST", "/ag-ui", body)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.prompts), prompts_before + 1)

    # ---- re-review follow-ups ------------------------------------------------------------------
    def test_an_over_limit_body_is_answered_in_the_chat_before_the_pane(self):
        log = self.herdr_log()
        self.bridge.MAX_BODY = 4096
        body = {"threadId": "t-big", "runId": "r-big", "messages": [{"id": "m1", "role": "user", "content": "x" * 10_000}]}
        status, data = self.request("POST", "/ag-ui", body)
        self.assertEqual(status, 200)
        events = self.sse_events(data)
        self.assertEqual(events[0], {"type": "RUN_STARTED", "threadId": "t-big", "runId": "r-big"})
        self.assertIn("too many files", "".join(e.get("delta", "") for e in events))
        self.assertEqual(log, [])

    def test_history_tool_call_arguments_are_let_go(self):
        body = json.loads((self.FIXTURES / "next-turn-after-send-file.json").read_text())["body"]
        body["messages"][3]["toolCalls"][0]["function"]["arguments"] = json.dumps({"name": "big.png", "content": "A" * 5000})
        self.assertGreater(self.bridge.blank_tool_call_arguments(body), 5000)
        self.assertEqual(body["messages"][3]["toolCalls"][0]["function"]["arguments"], "")

    def test_the_prompt_states_the_picture_limit_on_send_file_servers(self):
        self.request("POST", "/ag-ui", {**self.message("Create a screenshot"), "tools": [self.SEND_FILE_TOOL]})
        self.assertIn("up to 8 MB", self.prompts[-1][2])
        self.request("POST", "/ag-ui", self.message("Create a screenshot"))
        self.assertNotIn("up to 8 MB", self.prompts[-1][2])

    def test_an_io_error_before_the_stream_starts_is_a_json_503(self):
        def boom(*args, **kwargs):
            raise PermissionError("could not start the stream")
        with patch.object(self.bridge.Handler, "start_stream", boom):
            status, data = self.request("POST", "/ag-ui", self.message("Create a screenshot"))
        self.assertEqual(status, 503, data)

    # ---- round 3: drained body, ids from headers or top-level keys -------------------------------
    def post_big_body(self, headers=None):
        self.bridge.MAX_BODY = 100_000
        # messages first and the ids at the end, over 64 KB, read by a client that sends the whole body.
        raw = json.dumps({"messages": [{"id": "m1", "role": "user", "content": "x" * 300_000},
                                       {"id": "m2", "role": "user", "content": '{"threadId": "nested-not-this"}'}],
                          "threadId": "t-tail", "runId": "r-tail"}).encode()
        con = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=20)
        con.request("POST", "/ag-ui", body=raw, headers={"Content-Type": "application/json",
                                                         "Authorization": "Bearer " + "Z" * 48, **(headers or {})})
        response = con.getresponse()
        status, payload = response.status, response.read().decode()
        con.close()
        return status, payload

    def test_a_body_over_64k_with_ids_at_the_end_is_answered_and_readable(self):
        log = self.herdr_log()
        status, data = self.post_big_body()
        self.assertEqual(status, 200)
        events = self.sse_events(data)
        self.assertEqual(events[0], {"type": "RUN_STARTED", "threadId": "t-tail", "runId": "r-tail"})
        self.assertIn("too many files", "".join(e.get("delta", "") for e in events))
        self.assertEqual(log, [])

    def test_a_trickling_client_cannot_hold_the_drain_past_its_deadline(self):
        import re as re_module
        import socket as socket_module
        import time as time_module
        log = self.herdr_log()
        self.bridge.MAX_BODY = 1000
        self.bridge.DRAIN_SECONDS = 1.5
        start = time_module.monotonic()
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_port), timeout=20)
        head = b'{"threadId":"t-slow","runId":"r-slow","messages":[{"role":"user","content":"' + b"x" * 2000
        sock.sendall(b"POST /ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + b"Z" * 48
                     + b"\r\nContent-Type: application/json\r\nContent-Length: 50000000\r\n\r\n" + head)
        sock.settimeout(0.2)
        answer = b""
        while time_module.monotonic() - start < 15 and b"RUN_FINISHED" not in answer:
            try:
                sock.sendall(b"x")        # one byte at a time: a trickle against a declared 50 MB
            except OSError:
                pass
            try:
                answer += sock.recv(65536)
            except (socket_module.timeout, BlockingIOError):
                pass
            except OSError:
                break
        sock.close()
        self.assertIn(b"too many files", answer)
        self.assertTrue(re_module.search(rb'"threadId":\s*"t-slow"', answer))
        self.assertLess(time_module.monotonic() - start, 10, "the drain stopped at its deadline")
        self.assertEqual(log, [])

    def test_sixty_stalled_uploaders_all_get_the_answer_and_no_reset(self):
        import socket as socket_module
        import threading as threading_module
        log = self.herdr_log()
        self.bridge.MAX_BODY = 1000
        self.bridge.DRAIN_SECONDS = 1.0
        results = []

        def uploader(n):
            try:
                sock = socket_module.create_connection(("127.0.0.1", self.server.server_port), timeout=30)
                head = b'{"threadId":"t-%d","runId":"r-%d","messages":[{"role":"user","content":"' % (n, n) + b"x" * 2000
                sock.sendall(b"POST /ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + b"Z" * 48
                             + b"\r\nContent-Type: application/json\r\nContent-Length: 50000000\r\n\r\n" + head)
                answer = b""                    # then it stalls: no more bytes, it only reads
                while True:
                    data = sock.recv(65536)
                    if not data:
                        break
                    answer += data
                sock.close()
                results.append("answer" if b"too many files" in answer else "empty")
            except ConnectionResetError:
                results.append("reset")
            except OSError as error:
                results.append(type(error).__name__)

        threads = [threading_module.Thread(target=uploader, args=(n,)) for n in range(60)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(results.count("reset"), 0, results)
        self.assertEqual(results.count("answer"), 60, results)
        self.assertEqual(log, [])

    def test_an_under_limit_trickle_meets_the_overall_deadline(self):
        import socket as socket_module
        import time as time_module
        self.bridge.BODY_READ_SECONDS = 1.5
        start = time_module.monotonic()
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_port), timeout=20)
        sock.sendall(b"POST /ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + b"Z" * 48
                     + b"\r\nContent-Type: application/json\r\nContent-Length: 5000\r\n\r\n{")
        sock.settimeout(0.2)
        answer = b""
        while time_module.monotonic() - start < 15:
            try:
                sock.sendall(b" ")
            except OSError:
                pass
            try:
                data = sock.recv(65536)
                if not data:
                    break
                answer += data
            except (socket_module.timeout, BlockingIOError):
                pass
            except OSError:
                break
        sock.close()
        self.assertIn(b" 400 ", answer.split(b"\r\n", 1)[0] + b" ")
        self.assertLess(time_module.monotonic() - start, 10)
        self.assertEqual(self.prompts, [])

    # ---- round 7: a size-scaled deadline, a drain that stops on a stall, chunked uploads off rfile ----------
    def r7_set(self, **values):
        mod = self.bridge
        for name, value in values.items():
            self.addCleanup(setattr, mod, name, getattr(mod, name))
            setattr(mod, name, value)

    def r7_send(self, head, keep_sending=b"", seconds=15):
        """Send `head`, then (if given) one `keep_sending` per 0.2 s, reading the answer until it is complete."""
        import socket as socket_module
        import time as time_module
        start = time_module.monotonic()
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_port), timeout=20)
        sock.sendall(head)
        sock.settimeout(0.2)
        answer = b""
        while time_module.monotonic() - start < seconds:
            if keep_sending:
                try:
                    sock.sendall(keep_sending)
                except OSError:
                    pass
            try:
                data = sock.recv(65536)
                if not data:
                    break
                answer += data
                if b"RUN_FINISHED" in answer or b"RUN_ERROR" in answer:
                    break
            except (socket_module.timeout, BlockingIOError):
                pass
            except OSError:
                break
        sock.close()
        return answer, time_module.monotonic() - start

    def r7_head(self, extra):
        return (b"POST /ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: " + b"Bearer " + b"Z" * 48
                + b"\r\nContent-Type: application/json\r\n" + extra + b"\r\n")

    def test_a_large_body_on_a_slow_relay_gets_time_at_the_minimum_rate(self):
        # Fixed deadline 1 s, minimum rate 4,000 bytes a second: a 12,000-byte body may take 3 s. Sent at about
        # 6,000 bytes a second (2 s), it arrives; with the fixed deadline alone it would be refused at 1 s.
        import json as json_module
        import socket as socket_module
        import time as time_module
        self.r7_set(BODY_READ_SECONDS=1.0, BODY_MIN_RATE=4000)
        body = json_module.dumps({"threadId": "t-slow-relay", "runId": "r-slow-relay",
                                  "messages": [{"id": "m1", "role": "user", "content": "chunked hello " + "y" * 11800}]}).encode()
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_port), timeout=20)
        sock.sendall(self.r7_head(b"Content-Length: %d\r\n" % len(body)))
        for at in range(0, len(body), 600):         # 600 bytes per 0.1 s
            sock.sendall(body[at:at + 600])
            time_module.sleep(0.1)
        sock.settimeout(20)
        answer = b""
        while b"RUN_FINISHED" not in answer and b"RUN_ERROR" not in answer:
            data = sock.recv(65536)
            if not data:
                break
            answer += data
        sock.close()
        self.assertIn(b" 200 ", answer.split(b"\r\n", 1)[0] + b" ")
        self.assertIn("chunked hello", str(self.prompts))

    def test_a_stalled_over_limit_upload_is_answered_without_waiting_out_the_drain(self):
        # Drain allowed 30 s; the sender stops after 2 KB of a declared 50 MB: answered once 0.5 s pass with nothing.
        self.r7_set(MAX_BODY=1000, DRAIN_SECONDS=30.0, STALL_SECONDS=0.5)
        head = b'{"threadId":"t-stall","runId":"r-stall","messages":[{"role":"user","content":"' + b"x" * 2000
        answer, took = self.r7_send(self.r7_head(b"Content-Length: 50000000\r\n") + head)
        self.assertIn(b"too many files", answer)
        self.assertLess(took, 8, "the drain stopped on the stall, not at its 30 s deadline")
        self.assertEqual(self.prompts, [])

    def test_a_chunked_upload_sent_in_pieces_is_read_whole(self):
        import json as json_module
        import socket as socket_module
        import time as time_module
        body = json_module.dumps({"threadId": "t-chunked", "runId": "r-chunked",
                                  "messages": [{"id": "m1", "role": "user", "content": "chunked hello"}]}).encode()
        first, second = body[:20], body[20:]
        framed = (b"%x\r\n" % len(first) + first + b"\r\n" + b"%x\r\n" % len(second) + second + b"\r\n0\r\n\r\n")
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_port), timeout=20)
        sock.sendall(self.r7_head(b"Transfer-Encoding: chunked\r\n"))
        for at in range(0, len(framed), 7):        # 7 bytes at a time, splitting size lines, data and CRLFs
            sock.sendall(framed[at:at + 7])
            time_module.sleep(0.01)
        sock.settimeout(20)
        answer = b""
        while b"RUN_FINISHED" not in answer and b"RUN_ERROR" not in answer:
            data = sock.recv(65536)
            if not data:
                break
            answer += data
        sock.close()
        self.assertIn(b" 200 ", answer.split(b"\r\n", 1)[0] + b" ")
        self.assertIn(b"RUN_FINISHED", answer)
        self.assertIn("chunked hello", str(self.prompts))

    def test_a_chunked_trickle_meets_the_deadline(self):
        # Before, a chunked upload had no overall deadline (30 s per rfile read). Now: the same rule as Content-Length.
        self.r7_set(BODY_READ_SECONDS=1.0)
        answer, took = self.r7_send(self.r7_head(b"Transfer-Encoding: chunked\r\n") + b"1000\r\n{", keep_sending=b" ")
        self.assertIn(b" 400 ", answer.split(b"\r\n", 1)[0] + b" ")
        self.assertLess(took, 5)
        self.assertEqual(self.prompts, [])

    def test_the_companions_run_headers_come_first(self):
        status, data = self.post_big_body({"X-OpenBot-Thread-Id": "t-header", "X-OpenBot-Run-Id": "r-header"})
        self.assertEqual(self.sse_events(data)[0], {"type": "RUN_STARTED", "threadId": "t-header", "runId": "r-header"})

    def test_top_level_id_never_takes_a_nested_copy(self):
        f = self.bridge.top_level_id
        self.assertEqual(f(b'{"messages":[{"content":"\\"threadId\\":\\"no\\""}', b'}],"threadId":"yes"}', "threadId"), "yes")
        self.assertEqual(f(b'{"threadId":"first","messages":[', b"]}", "threadId"), "first")

    def test_screenshot_is_auto_attached_without_marker_over_agui(self):
        status, body = self.request("POST", "/ag-ui",
                                    self.message("Create a screenshot without marker"))
        self.assertEqual(status, 200)
        self.assertIn("RUN_FINISHED", body)
        self.assertIn("data:image/png;base64,", body)
        self.assertNotIn("OPENBOT_IMAGE:", body)

    def test_opt_in_capability_url_mode_is_explicit_and_retrievable(self):
        self.bridge.ARTIFACT_MODE = "signed_url"
        status, body = self.request("POST", "/ag-ui", self.message("Create a screenshot"))
        self.assertEqual(status, 200)
        match = re.search(r"https://lbai-agents.leadbyai.bot(/artifacts/[A-Za-z0-9_-]+\.png)", body)
        self.assertIsNotNone(match)
        artifact_path = match.group(1)
        status, raw = self.request("GET", artifact_path, auth=False, raw=True)
        self.assertEqual(status, 200)
        self.assertEqual(raw, ONE_PIXEL_PNG)
        self.assertEqual(self.request("GET", "/artifacts/" + "x" * 43 + ".png", auth=False)[0], 404)

    def test_agent_must_not_export_other_paths_as_screenshots(self):
        root = Path(self.tmp.name)
        outbox = root / "demo" / ".openbot-outbox" / "MARKER123"
        outbox.mkdir(parents=True)
        (outbox / "escape.png").symlink_to(root / "other" / "secret.png")
        with self.assertRaises(RuntimeError):
            self.bridge.persist_reply_images("OPENBOT_IMAGE: escape.png", outbox)
        self.assertFalse((root / "other" / "secret.png").exists())

    def test_indented_image_declaration_is_embedded(self):
        # Two live Blog Desk replies used 2 and then 4 spaces; indentation is
        # now irrelevant because the per-request outbox drives image delivery.
        outbox = Path(self.tmp.name) / "demo" / ".openbot-outbox" / "INDENT123"
        outbox.mkdir(parents=True)
        (outbox / "1-image.png").write_bytes(ONE_PIXEL_PNG)
        for spaces in (0, 2, 4, 8):
            with self.subTest(spaces=spaces):
                reply = "Image copied.\n" + " " * spaces + "OPENBOT_IMAGE: 1-image.png\n"
                rendered = self.bridge.persist_reply_images(reply, outbox)
                self.assertNotIn("OPENBOT_IMAGE:", rendered)
                self.assertEqual(rendered.count("![Screenshot](data:image/png;base64,"), 1)

    def test_outbox_image_with_spaces_in_filename_is_auto_attached(self):
        outbox = Path(self.tmp.name) / "demo" / ".openbot-outbox" / "NOMARKER123"
        outbox.mkdir(parents=True)
        (outbox / "Screenshot May 2026.png").write_bytes(ONE_PIXEL_PNG)
        rendered = self.bridge.persist_reply_images("Screenshot saved.", outbox)
        self.assertIn("Screenshot saved.", rendered)
        self.assertIn("![Screenshot](data:image/png;base64,", rendered)

    def test_more_than_four_outbox_images_are_rejected(self):
        outbox = Path(self.tmp.name) / "demo" / ".openbot-outbox" / "OVERFLOW123"
        outbox.mkdir(parents=True)
        for index in range(5):
            (outbox / f"{index}.png").write_bytes(ONE_PIXEL_PNG)
        with self.assertRaisesRegex(RuntimeError, "more than 4 screenshots"):
            self.bridge.persist_reply_images("Too many", outbox)

    def test_image_declaration_inside_code_indent_is_not_interpreted(self):
        # Without a saved image, a literal Markdown example stays as text.
        outbox = Path(self.tmp.name) / "demo" / ".openbot-outbox" / "CODE123"
        outbox.mkdir(parents=True)
        reply = "Example:\n    OPENBOT_IMAGE: not-a-file.png"
        self.assertEqual(self.bridge.persist_reply_images(reply, outbox), reply)

    def test_nul_character_has_distinct_error_and_is_not_submitted(self):
        status, body = self.request("POST", "/ag-ui", self.message("Hello\x00world"))
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["code"], "invalid_nul_character")
        self.assertEqual(self.prompts, [])

    def test_an_over_limit_body_is_answered_in_the_chat_not_413_or_400(self):
        original_limit = self.bridge.MAX_BODY
        try:
            self.bridge.MAX_BODY = 100
            status, body = self.request("POST", "/ag-ui", self.message("A" * 500))
            # Since the send_file follow-up: answered in the chat (start a new chat), never a 413.
            self.assertEqual(status, 200)
            self.assertIn("too many files", body)
            self.assertEqual(self.prompts, [])
        finally:
            self.bridge.MAX_BODY = original_limit

    def test_reflows_wrapped_prose_without_merging_paragraphs(self):
        original = (
            "One change I'd push for: don't name Microsoft or Copilot in the fake chat. Microsoft hasn't said what caused the\n"
            "outage. A made-up chat between a Microsoft engineer\n"
            "and Copilot suggests an AI agent caused it, which we can't back up. It would also break our rule against running\n"
            "down named vendors, on a public post with\n"
            "LeadByAI's name on it.\n\n"
            "Instead, I'd label it as satire: an on-call engineer at a very large software company and their AI assistant. The\n"
            "assistant breaks things with total confidence,\n"
            "the engineer calls it out, and it answers with the same mistake again. Everyone\n"
            "will know who we mean. Right after the chat, we\n"
            "state plainly that the real cause hasn't been disclosed."
        )
        expected = (
            "One change I'd push for: don't name Microsoft or Copilot in the fake chat. Microsoft hasn't said what caused the "
            "outage. A made-up chat between a Microsoft engineer "
            "and Copilot suggests an AI agent caused it, which we can't back up. It would also break our rule against running "
            "down named vendors, on a public post with LeadByAI's name on it.\n\n"
            "Instead, I'd label it as satire: an on-call engineer at a very large software company and their AI assistant. The "
            "assistant breaks things with total confidence, "
            "the engineer calls it out, and it answers with the same mistake again. Everyone "
            "will know who we mean. Right after the chat, we "
            "state plainly that the real cause hasn't been disclosed."
        )
        self.assertEqual(self.bridge.normalize_prose_wrapping(original), expected)
        self.assertEqual(self.bridge.normalize_prose_wrapping(expected), expected)

    def test_preserves_markdown_and_intentional_line_breaks(self):
        message = (
            "# Release notes\n"
            "- First item has quite a lot of text which wraps visually when the window is small\n"
            "  and is an indented continuation of the list\n"
            "- Second item is preserved\n\n"
            "| Key | Value |\n| --- | --- |\n| a | b |\n\n"
            "```python\n"
            "def handle_text():\n"
            "    return 'A relatively long line that should never be reflowed because it belongs to code'\n"
            "```\n\n"
            "> This quote is a deliberate long line with a single newline before the next line\n"
            "> It remains a quote\n\n"
            "Engineer: This dialogue line is intentionally separate from the next one.\n"
            "Agent: You're right, I should leave this conversation formatted exactly as written.\n\n"
            "This is a deliberately long line with an explicit Markdown hard line break.  \n"
            "The next line must remain separate.\n\n"
            "Short verse\nLike poetry\nStays apart"
        )
        self.assertEqual(self.bridge.normalize_prose_wrapping(message), message)

    def test_preserves_json_logs_and_unfenced_commands(self):
        message = (
            '{"message":"A long JSON record with all sorts of content and spacing"}\n'
            '{"level":"warning","code":409}\n\n'
            '2026-11-12 ERROR the first process had a failure that must be inspected\n'
            '2026-11-12 INFO second process resumed normally\n\n'
            'sudo systemctl status openbot-herdr-gateway.service\n'
            'sudo journalctl -u openbot-herdr-gateway.service'
        )
        self.assertEqual(self.bridge.normalize_prose_wrapping(message), message)

    def test_agent_reply_is_normalized_before_ag_ui_stream(self):
        wrapped = (
            "This message has a deliberately lengthy initial line that wraps awkwardly halfway through a single\n"
            "sentence and leaves a strange short final line in the OpenBot interface."
        )
        with patch.object(self.bridge, "extract_reply", return_value=wrapped):
            status, body = self.request("POST", "/ag-ui", self.message("Hi"))
        self.assertEqual(status, 200)
        events = [json.loads(line.removeprefix("data: ")) for line in body.splitlines()
                  if line.startswith("data: ")]
        content = next(event for event in events if event.get("type") == "TEXT_MESSAGE_CONTENT")
        self.assertEqual(content["delta"], wrapped.replace("\n", " "))

    @staticmethod
    def events(body):
        return [json.loads(line.removeprefix("data: ")) for line in body.splitlines()
                if line.startswith("data: ")]

    def enable_bounded_queue(self, seconds=1):
        self.bridge.BUSY_WAIT_SECONDS = seconds
        self.bridge.HEARTBEAT_SECONDS = 0.03
        self.bridge.STATE_POLL_SECONDS = 0.03

    def test_busy_agent_waits_then_delivers_same_turn(self):
        self.enable_bounded_queue()
        agent = self.roster["Main"][0]
        agent["agent_status"] = "working"

        def finish_previous_work():
            time.sleep(0.14)
            agent["agent_status"] = "idle"

        finishing = threading.Thread(target=finish_previous_work)
        finishing.start()
        try:
            status, body = self.request("POST", "/ag-ui", self.message("Deliver when ready"))
        finally:
            finishing.join(timeout=2)
        events = self.events(body)
        self.assertEqual(status, 200)
        self.assertTrue(any(event.get("name") == "agent-fabric.progress" and
                            event["value"]["state"] == "queued" for event in events))
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertEqual(len(self.prompts), 1)

    def test_busy_agent_wait_expires_without_submitting(self):
        self.enable_bounded_queue(seconds=0.12)
        self.roster["Main"][0]["agent_status"] = "working"
        status, body = self.request("POST", "/ag-ui", self.message("Never delivered"))
        self.assertEqual(status, 200)  # AG-UI errors use RUN_ERROR after stream starts.
        events = self.events(body)
        self.assertEqual(events[-1]["type"], "RUN_ERROR")
        self.assertIn("No prompt submitted", events[-1]["message"])
        self.assertEqual(self.prompts, [])

    def test_blocked_agent_is_not_queued_or_prompted(self):
        self.enable_bounded_queue()
        self.roster["Main"][0]["agent_status"] = "blocked"
        status, body = self.request("POST", "/ag-ui", self.message("Needs approval"))
        self.assertEqual(status, 200)
        self.assertEqual(self.events(body)[-1]["type"], "RUN_ERROR")
        self.assertEqual(self.prompts, [])

    def test_replaced_agent_is_not_prompted_after_queue_wait(self):
        self.enable_bounded_queue()
        agent = self.roster["Main"][0]
        agent["agent_status"] = "working"
        agent["agent_session"] = {"value": "original"}

        def replace_occupant():
            time.sleep(0.12)
            agent["agent_session"] = {"value": "replacement"}
            agent["agent_status"] = "idle"

        replacing = threading.Thread(target=replace_occupant)
        replacing.start()
        try:
            status, body = self.request("POST", "/ag-ui", self.message("Wrong process must not receive this"))
        finally:
            replacing.join(timeout=2)
        self.assertEqual(status, 200)
        self.assertEqual(self.events(body)[-1]["type"], "RUN_ERROR")
        self.assertIn("session changed", self.events(body)[-1]["message"])
        self.assertEqual(self.prompts, [])

    def test_timed_out_submission_reconciles_without_duplicate_prompt(self):
        self.bridge.RECOVERY_SECONDS = 1
        self.bridge.HEARTBEAT_SECONDS = 0.02
        base = self.fake_command

        def timeout_once(*args, **kwargs):
            if args[:2] == ("agent", "prompt"):
                base(*args, **kwargs)  # Prompt WAS submitted.
                raise RuntimeError('Herdr command failed: {"code":"timeout","message":"timed out waiting for agent status"}')
            return base(*args, **kwargs)

        self.bridge.command = timeout_once
        status, body = self.request("POST", "/ag-ui", self.message("Submit once"))
        self.assertEqual(status, 200)
        self.assertEqual(self.events(body)[-1]["type"], "RUN_FINISHED")
        self.assertEqual(len(self.prompts), 1)

    def stalled_with_screen(self, screen):
        base = self.fake_command

        def stalled(*args, **kwargs):
            if args[:2] == ("agent", "prompt"):
                base(*args, **kwargs)
                raise RuntimeError('Herdr command failed (exit=1): {"error":{"code":"agent_prompt_stalled",'
                                   '"message":"agent prompt produced no observed working or blocked state"}}')
            if args[:2] == ("agent", "read"):
                return screen
            return base(*args, **kwargs)

        self.bridge.command = stalled
        status, body = self.request("POST", "/ag-ui", self.message("Are you there?"))
        self.assertEqual(status, 200)
        return self.events(body)[-1]

    def test_signed_out_agent_gets_a_plain_sign_in_message(self):
        last = self.stalled_with_screen("❯ Are you there?\n\n● Login reached its time limit · Please run /login\n\n"
                                        "✻ Baked for 0s · done 9:32 PM\n❯ \n  ⏵⏵ bypass permissions on")
        self.assertEqual(last["type"], "RUN_ERROR")
        self.assertIn("signed out of Claude", last["message"])
        self.assertNotIn("agent_prompt_stalled", last["message"])
        self.assertEqual(len(self.prompts), 1)

    def test_stall_without_sign_in_note_keeps_the_herdr_error(self):
        last = self.stalled_with_screen("✻ Baked for 0s · done\n"
                                        "● Remote Control disconnected — OAuth token unavailable — run /login\n❯ ")
        self.assertEqual(last["type"], "RUN_ERROR")
        self.assertIn("agent_prompt_stalled", last["message"])

    def test_signed_out_screen_reads_only_the_tail(self):
        old = "● Please run /login\n" + "\n".join(f"line {i}" for i in range(30))
        self.assertFalse(self.bridge.signed_out_screen(old))
        self.assertTrue(self.bridge.signed_out_screen("x\n● Invalid API key · Please run /login\n❯"))
        self.assertFalse(self.bridge.signed_out_screen("❯ why does it say Please run /login?\n❯"))
        self.assertTrue(self.bridge.signed_out_screen("  ⎿  Not logged in · Please run /login\n❯"))

    def test_working_turn_outlives_the_correlation_window(self):
        self.enable_bounded_queue()
        self.bridge.LEDGER = self.bridge.RequestLedger(str(Path(self.tmp.name) / "long-reply.sqlite3"))
        self.bridge.RECOVERY_SECONDS = 0.04
        self.bridge.ACTIVE_WAIT_SECONDS = 1
        self.bridge.STATE_POLL_SECONDS = 0.02
        target = self.roster["Main"][0]
        finished_at = 0
        working_checks = 0
        base = self.fake_command

        def late_reply(*args, **kwargs):
            nonlocal finished_at, working_checks
            if args[:2] == ("agent", "prompt"):
                base(*args, **kwargs)
                finished_at = time.monotonic() + 0.16
                raise RuntimeError("timed out waiting for agent status")
            if args[:2] == ("agent", "get") and finished_at:
                target["agent_status"] = "working" if time.monotonic() < finished_at else "done"
                working_checks += target["agent_status"] == "working"
            if args[:2] == ("agent", "read"):
                self.assertEqual(target["agent_status"], "done")
            return base(*args, **kwargs)

        self.bridge.command = late_reply
        status, body = self.request("POST", "/ag-ui", self.message("A late answer"))
        events = self.events(body)
        self.assertEqual(status, 200)
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        self.assertIn("Reply from Main/wA:p1", body)
        self.assertTrue(any(event.get("value", {}).get("state") == "working" for event in events))
        self.assertGreater(working_checks, 1)
        self.assertEqual(len(self.prompts), 1)
        key = self.bridge.LEDGER.key("Main", "wA:p1", "t1", "r1")
        self.assertEqual(self.bridge.LEDGER.get(key)["state"], "finished")

    def test_active_wait_limit_leaves_one_uncertain_submission(self):
        self.enable_bounded_queue()
        self.bridge.LEDGER = self.bridge.RequestLedger(str(Path(self.tmp.name) / "long-reply.sqlite3"))
        self.bridge.RECOVERY_SECONDS = 0.04
        self.bridge.ACTIVE_WAIT_SECONDS = 0.12
        self.bridge.STATE_POLL_SECONDS = 0.02
        target = self.roster["Main"][0]
        base = self.fake_command

        def never_finishes(*args, **kwargs):
            if args[:2] == ("agent", "prompt"):
                base(*args, **kwargs)
                target["agent_status"] = "working"
                raise RuntimeError("timed out waiting for agent status")
            if args[:2] == ("agent", "read"):
                self.fail("Cannot collect the reply while Herdr reports working")
            return base(*args, **kwargs)

        self.bridge.command = never_finishes
        request = self.message("An active turn must not hold the gateway forever")
        status, body = self.request("POST", "/ag-ui", request)
        self.assertEqual(status, 200)
        self.assertEqual(self.events(body)[-1]["type"], "RUN_ERROR")
        self.assertIn("active wait limit", body)
        key = self.bridge.LEDGER.key("Main", "wA:p1", "t1", "r1")
        self.assertEqual(self.bridge.LEDGER.get(key)["state"], "uncertain")
        self.assertIn("No duplicate prompt sent", self.request("POST", "/ag-ui", request)[1])
        self.assertEqual(len(self.prompts), 1)

    def test_recovery_refuses_a_pane_replaced_after_submission(self):
        self.enable_bounded_queue()
        self.bridge.RECOVERY_SECONDS = 1
        target = self.roster["Main"][0]
        target["terminal_id"] = "original"
        base = self.fake_command

        def replace_while_waiting(*args, **kwargs):
            if args[:2] == ("agent", "prompt"):
                base(*args, **kwargs)
                target["terminal_id"] = "replacement"
                raise RuntimeError("timed out waiting for agent status")
            if args[:2] == ("agent", "read"):
                self.fail("Must not read the replacement pane's transcript")
            return base(*args, **kwargs)

        self.bridge.command = replace_while_waiting
        status, body = self.request("POST", "/ag-ui", self.message("Only the original may reply"))
        self.assertEqual(status, 200)
        self.assertIn("Agent session changed after submission", body)
        self.assertEqual(len(self.prompts), 1)

    def test_ambiguous_timeout_never_retries_submitted_prompt(self):
        self.bridge.RECOVERY_SECONDS = 0.12
        self.bridge.HEARTBEAT_SECONDS = 0.02
        self.bridge.STATE_POLL_SECONDS = 0.02
        base = self.fake_command

        def timeout_without_correlated_reply(*args, **kwargs):
            if args[:2] == ("agent", "prompt"):
                base(*args, **kwargs)  # One submission; pretend result is not visible.
                raise RuntimeError('timed out waiting for agent status')
            if args[:2] == ("agent", "read"):
                return "No correlated answer in recent terminal output"
            return base(*args, **kwargs)

        self.bridge.command = timeout_without_correlated_reply
        status, body = self.request("POST", "/ag-ui", self.message("Do not retry"))
        self.assertEqual(status, 200)
        self.assertEqual(self.events(body)[-1]["type"], "RUN_ERROR")
        self.assertIn("could not be correlated", self.events(body)[-1]["message"])
        self.assertEqual(len(self.prompts), 1)

    def test_early_idle_status_waits_for_correlated_reply_before_next_prompt(self):
        """A successful Herdr --wait return may precede its reply marker."""
        self.enable_bounded_queue(seconds=2)
        self.bridge.RECOVERY_SECONDS = 1
        submitted = threading.Event()
        allow_reply = threading.Event()
        recorded = {}
        base = self.fake_command

        def early_idle(*args, **kwargs):
            if args[:2] == ("agent", "prompt") and "Message one" in args[3]:
                self.prompts.append((kwargs.get("session"), args[2], args[3]))
                marker = re.search(r"OPENBOT_BEGIN_([A-F0-9]{16})", args[3]).group(1)
                recorded["first_reply"] = (
                    f"OPENBOT_BEGIN_{marker}\nTEST A COMPLETE\nOPENBOT_END_{marker}"
                )
                submitted.set()
                return '{"result":{"agent_status":"done"}}'
            if args[:2] == ("agent", "read") and not allow_reply.is_set():
                return "First reply has not appeared in Herdr yet"
            if args[:2] == ("agent", "read") and len(self.prompts) == 1:
                return recorded["first_reply"]
            return base(*args, **kwargs)

        self.bridge.command = early_idle
        results = {}

        def send(number, text):
            body = self.message(text)
            body["runId"] = f"run{number}"
            body["threadId"] = f"thread{number}"
            results[number] = self.request("POST", "/ag-ui", body)

        first = threading.Thread(target=send, args=(1, "Message one"))
        second = threading.Thread(target=send, args=(2, "Message two"))
        first.start()
        self.assertTrue(submitted.wait(timeout=2))
        second.start()
        try:
            time.sleep(0.15)
            self.assertEqual(len(self.prompts), 1,
                             "Second prompt must not bypass uncorrelated first request")
            allow_reply.set()
            first.join(timeout=3)
            second.join(timeout=3)
        finally:
            allow_reply.set()
            first.join(timeout=3)
            second.join(timeout=3)

        self.assertEqual([results[i][0] for i in (1, 2)], [200, 200])
        self.assertTrue(all(self.events(results[i][1])[-1]["type"] == "RUN_FINISHED"
                            for i in (1, 2)))
        self.assertEqual(len(self.prompts), 2)
        self.assertIn("TEST A COMPLETE", results[1][1])

    def test_stream_disconnect_after_submission_does_not_abandon_ledger(self):
        """A browser that cancels its stream cannot abort submitted Herdr work."""
        self.bridge.LEDGER = self.bridge.RequestLedger(
            str(Path(self.tmp.name) / "requests.sqlite3"))
        self.bridge.HEARTBEAT_SECONDS = 0.02
        original = self.fake_command

        def slow_command(*args, **kwargs):
            if args[:2] == ("agent", "prompt"):
                time.sleep(0.10)
            return original(*args, **kwargs)

        self.bridge.command = slow_command
        original_send_event = self.bridge.Handler.send_event

        def disconnect_when_reserved(handler, payload):
            if payload.get("name") == "agent-fabric.request":
                raise BrokenPipeError("browser closed the AG-UI stream")
            return original_send_event(handler, payload)

        with patch.object(self.bridge.Handler, "send_event", new=disconnect_when_reserved), \
             patch.object(self.bridge.Handler, "send_reply", side_effect=BrokenPipeError):
            status, _ = self.request("POST", "/ag-ui", self.message("One task"))
        self.assertEqual(status, 200)
        self.assertEqual(len(self.prompts), 1)
        key = self.bridge.LEDGER.key("Main", "wA:p1", "t1", "r1")
        record = self.bridge.LEDGER.get(key)
        self.assertEqual(record["state"], "finished")
        self.assertIn("Reply from Main/wA:p1", record["reply"])

    def test_completed_request_is_replayed_without_resubmitting(self):
        ledger_file = str(Path(self.tmp.name) / "requests.sqlite3")
        self.bridge.LEDGER = self.bridge.RequestLedger(ledger_file)
        self.enable_bounded_queue()
        request = self.message("One submission, multiple transport attempts")
        first_status, first_body = self.request("POST", "/ag-ui", request)
        second_status, second_body = self.request("POST", "/ag-ui", request)
        self.assertEqual((first_status, second_status), (200, 200))
        self.assertEqual(self.events(first_body)[-1]["type"], "RUN_FINISHED")
        self.assertEqual(self.events(second_body)[-1]["type"], "RUN_FINISHED")
        self.assertEqual(len(self.prompts), 1)
        key = self.bridge.LEDGER.key("Main", "wA:p1", "t1", "r1")
        self.assertEqual(self.bridge.LEDGER.get(key)["state"], "finished")
        self.assertEqual(Path(ledger_file).stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.request("GET", "/requests/" + key, auth=False)[0], 401)
        # Reinstantiate from disk: a restarted gateway still must not resend.
        self.bridge.LEDGER = self.bridge.RequestLedger(ledger_file)
        third_status, third_body = self.request("POST", "/ag-ui", request)
        self.assertEqual(third_status, 200)
        self.assertEqual(self.events(third_body)[-1]["type"], "RUN_FINISHED")
        self.assertEqual(len(self.prompts), 1)

    def test_uncertain_request_uses_stored_run_id_to_prevent_duplicate(self):
        self.enable_bounded_queue()
        self.bridge.LEDGER = self.bridge.RequestLedger(str(Path(self.tmp.name) / "requests.sqlite3"))
        self.bridge.RECOVERY_SECONDS = 0
        base = self.fake_command

        def timed_out(*args, **kwargs):
            if args[:2] == ("agent", "prompt"):
                base(*args, **kwargs)
                raise RuntimeError('timed out waiting for agent status')
            return base(*args, **kwargs)

        self.bridge.command = timed_out
        request = self.message("Never submit a second time")
        status, body = self.request("POST", "/ag-ui", request)
        self.assertEqual(status, 200)
        self.assertEqual(self.events(body)[-1]["type"], "RUN_ERROR")
        status, body = self.request("POST", "/ag-ui", request)
        self.assertEqual(status, 200)
        self.assertIn("No duplicate prompt sent", self.events(body)[-1]["message"])
        self.assertEqual(len(self.prompts), 1)
        key = self.bridge.LEDGER.key("Main", "wA:p1", "t1", "r1")
        status, data = self.request("GET", "/requests/" + key)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["state"], "uncertain")
        self.assertIsNone(json.loads(data)["reply"])
        status, attention = self.request("GET", "/attention")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(attention)["unresolved_requests"][0]["id"], key)

    def test_same_run_identifier_with_different_input_is_rejected(self):
        self.enable_bounded_queue()
        self.bridge.LEDGER = self.bridge.RequestLedger(str(Path(self.tmp.name) / "requests.sqlite3"))
        self.assertEqual(self.request("POST", "/ag-ui", self.message("Original"))[0], 200)
        status, body = self.request("POST", "/ag-ui", self.message("Different text"))
        self.assertEqual(status, 409)
        self.assertIn("reused", body)
        self.assertEqual(len(self.prompts), 1)

    def test_two_messages_to_same_agent_are_serialized(self):
        self.enable_bounded_queue(seconds=3)
        started = threading.Event()
        original = self.fake_command

        def slow_first(*args, **kwargs):
            if args[:2] == ("agent", "prompt") and "Message one" in args[3]:
                started.set()
                time.sleep(0.18)
            return original(*args, **kwargs)

        self.bridge.command = slow_first
        results = {}

        def send(index, text):
            body = self.message(text)
            body["runId"] = "r" + str(index)
            results[index] = self.request("POST", "/ag-ui", body)

        first = threading.Thread(target=send, args=(1, "Message one"))
        second = threading.Thread(target=send, args=(2, "Message two"))
        first.start()
        try:
            self.assertTrue(started.wait(timeout=2))
            second.start()
            second.join(timeout=4)
        finally:
            first.join(timeout=4)
        self.assertEqual([results[i][0] for i in (1, 2)], [200, 200])
        self.assertTrue(all(self.events(results[i][1])[-1]["type"] == "RUN_FINISHED"
                            for i in (1, 2)))
        self.assertEqual(len(self.prompts), 2)
        self.assertIn("Message one", self.prompts[0][2])
        self.assertIn("Message two", self.prompts[1][2])


if __name__ == "__main__":
    unittest.main()
