"""Offline tests for the Hermes backend. No real Hermes gateway is touched."""

import asyncio
import base64
import contextlib
import http.client
import json
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PACKAGE_ROOT))
import hermes_bridge  # noqa: E402

TOKEN = "t" * 32
PROFILE_ID = "/home/example/.hermes/profiles/pilot"


import os  # noqa: E402


def _key_base():
    """A folder chain the key-file checks accept: /tmp when it is root-owned and sticky (then each
    test's own 0700 folder below it), whatever TMPDIR is."""
    try:
        st = os.stat("/tmp")
        return "/tmp" if st.st_uid == 0 and st.st_mode & 0o1000 else None
    except OSError:
        return None


KEY_BASE = _key_base()

class FakeClient:
    """Canonical-WS stand-in: records RPCs and plays scripted events after prompt.submit."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.events = asyncio.Queue()

    async def rpc(self, method, **params):
        self.gateway.calls.append((method, params))
        if method == "profiles.list":
            return {"install_id": "install-1", "profiles": [
                {"name": "default", "display_name": "Default"},
                {"name": "pilot", "display_name": "Pilot Bot"},
                {"name": "other", "display_name": "Other"}]}
        if method == "runtime.describe":
            if self.gateway.describe_params is None:
                raise RuntimeError("unknown_method")
            return {"session_create": {"parameters": self.gateway.describe_params}}
        if method == "session.create":
            title = params.get("title")
            launch = {"source": params.get("source"),
                      "launch_request": {k: v for k, v in params.items() if k != "request_id"}}
            if title in self.gateway.titles:  # Hermes resolves a title as an identity
                sid = self.gateway.titles[title]
                return {"stored_session_id": sid, "session_id": "live-" + sid, "info": self.gateway.info[sid]}
            if self.gateway.force_session:
                return {"stored_session_id": self.gateway.force_session, "session_id": "live-x", "info": launch}
            self.gateway.created += 1
            sid = f"S{self.gateway.created}"
            self.gateway.sessions[sid] = []
            self.gateway.titles[title] = sid
            self.gateway.info[sid] = launch
            return {"stored_session_id": sid, "session_id": "live-" + sid, "info": launch}
        if method == "session.resume":
            sid = params["session_id"]
            if sid not in self.gateway.sessions:
                raise RuntimeError("not_found")
            return {"stored_session_id": sid, "subscription_id": "sub"}
        if method == "prompt.submit":
            sid, input_id = params["session_id"], params["input_id"]
            admission = "A-" + input_id[:8]
            if input_id not in self.gateway.inputs:
                self.gateway.inputs.add(input_id)
                self.gateway.sessions[sid].append(params["text"])
            for kind, payload in self.gateway.script(sid, admission):
                await self.events.put({"method": "event", "params": {
                    "session_id": sid, "type": kind, "payload": payload, "admission_id": admission}})
            return {"admission_id": admission}
        if method in ("approval.respond", "clarify.respond"):
            return {"status": "ok"}
        raise AssertionError(f"unexpected rpc {method}")


class FakeGateway:
    def __init__(self, state="ready"):
        self.state = state
        self.calls, self.sessions, self.inputs, self.created = [], {}, set(), 0
        self.describe_params = ["model", "follow_profile_config", "request_id", "client"]
        self.titles, self.force_session, self.info = {}, None, {}
        self.script = lambda sid, adm: [("message.delta", {"text": "Hello "}),
                                        ("message.complete", {"text": "Hello there", "status": "complete"})]

    def discover(self, name):
        if self.state != "ready" or name == "absent":
            return SimpleNamespace(state="absent", endpoint=None, reason_code=None)
        pid = PROFILE_ID if name == "pilot" else f"/home/example/.hermes/profiles/{name}"
        return SimpleNamespace(state="ready", reason_code=None,
                               endpoint=SimpleNamespace(profile_id=pid, instance_id="run-1"))

    def profile_home(self, name):
        return Path("/home/example/.hermes/profiles") / name

    @contextlib.asynccontextmanager
    async def _connect(self):
        yield FakeClient(self)

    def connect(self, endpoint):
        return self._connect()


class HermesBridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gateway = FakeGateway()
        self.ledger = hermes_bridge.HermesLedger(str(Path(tmp.name) / "ledger.sqlite3"))
        handler = type("H", (hermes_bridge.HermesHandler,), {
            "config": {"token": TOKEN, "profiles": ("pilot",), "timeout": 30, "approval_wait": 0,
                       "allow_native": False},
            "connector": self.gateway, "ledger": self.ledger,
            "log_message": lambda *a: None})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, token=TOKEN):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        data = response.read().decode()
        return response.status, data

    def run_turn(self, text="hi", thread="thread-1", run="run-1", profile="pilot"):
        return self.request("POST", f"/profiles/{profile}/ag-ui", {
            "threadId": thread, "runId": run,
            "messages": [{"id": "m1", "role": "user", "content": text}]})

    @staticmethod
    def events(data):
        return [json.loads(line[5:]) for line in data.splitlines() if line.startswith("data:")]

    def test_health_needs_no_auth_but_everything_else_does(self):
        self.assertEqual(self.request("GET", "/health", token="wrong")[0], 200)
        self.assertEqual(self.request("GET", "/agents", token="wrong")[0], 401)
        self.assertEqual(self.run_turn.__func__(self, profile="pilot")[0], 200)
        self.assertEqual(self.request("POST", "/profiles/pilot/ag-ui", {}, token="wrong")[0], 401)

    def test_agents_lists_only_allowed_profiles_with_stable_identity(self):
        status, data = self.request("GET", "/agents")
        self.assertEqual(status, 200)
        listing = json.loads(data)
        self.assertEqual([p["name"] for p in listing["profiles"]], ["pilot"])
        pilot = listing["profiles"][0]
        self.assertEqual((pilot["install_id"], pilot["profile_id"]), ("install-1", PROFILE_ID))
        self.assertEqual(pilot["display_name"], "Pilot Bot")
        self.assertEqual(pilot["ag_ui_path"], "/profiles/pilot/ag-ui")

    def test_profile_not_allowed_is_refused_without_contacting_hermes(self):
        self.assertEqual(self.run_turn(profile="other")[0], 404)
        self.assertEqual(self.gateway.calls, [])

    def test_round_trip_streams_text_and_creates_one_gui_session(self):
        status, data = self.run_turn()
        self.assertEqual(status, 200)
        events = self.events(data)
        types = [e["type"] for e in events]
        self.assertEqual(types[0], "RUN_STARTED")
        self.assertEqual(types[-1], "RUN_FINISHED")
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertEqual(text, "Hello there")
        creates = [p for m, p in self.gateway.calls if m == "session.create"]
        self.assertEqual(len(creates), 1)
        self.assertEqual(creates[0]["source"], "gui")
        self.assertNotIn("unattended", [k for m, p in self.gateway.calls for k in p])

    def test_same_thread_reuses_its_session(self):
        self.run_turn(run="r1")
        self.run_turn(run="r2", text="again")
        self.assertEqual(self.gateway.created, 1)
        self.assertEqual(self.gateway.sessions["S1"], ["hi", "again"])
        self.assertIn("session.resume", [m for m, _ in self.gateway.calls])

    def test_retried_run_is_replayed_not_resubmitted(self):
        self.run_turn()
        before = len([m for m, _ in self.gateway.calls if m == "prompt.submit"])
        status, data = self.run_turn()
        self.assertEqual(status, 200)
        after = len([m for m, _ in self.gateway.calls if m == "prompt.submit"])
        self.assertEqual(before, after)
        self.assertIn("Hello there", data)

    def test_reused_run_id_with_new_text_is_refused(self):
        self.run_turn()
        self.assertEqual(self.run_turn(text="different")[0], 409)

    def test_approval_is_denied_and_surfaced(self):
        self.gateway.script = lambda sid, adm: [
            ("approval.request", {"prompt_id": "p1", "execution_generation": 3, "kind": "approval",
                                  "tool_name": "terminal", "choices": ["once", "session", "deny"]}),
            ("message.complete", {"text": "ok", "status": "complete"})]
        status, data = self.run_turn()
        self.assertEqual(status, 200)
        responses = [p for m, p in self.gateway.calls if m == "approval.respond"]
        self.assertEqual(responses, [{"session_id": "S1", "execution_generation": 3,
                                      "prompt_id": "p1", "choice": "deny"}])
        self.assertIn("agent-fabric.approval", data)
        self.assertIn("denied", data)

    def test_tool_calls_are_custom_events_not_agui_tool_calls(self):
        self.gateway.script = lambda sid, adm: [
            ("tool.start", {"tool_name": "web_search"}), ("tool.complete", {"tool_name": "web_search"}),
            ("message.complete", {"text": "done", "status": "complete"})]
        data = self.run_turn()[1]
        self.assertNotIn("TOOL_CALL", data)
        self.assertEqual(data.count("agent-fabric.tool"), 2)

    def test_other_sessions_events_are_ignored(self):
        def script(sid, adm):
            return [("message.delta", {"text": "LEAK"}),
                    ("message.complete", {"text": "fine", "status": "complete"})]
        original = FakeClient.rpc

        async def rpc(fake, method, **params):  # not "client": that is also a session.create parameter
            result = await original(fake, method, **params)
            if method == "prompt.submit":
                # A foreign session's event arrives first on the same connection.
                await fake.events.put({"method": "event", "params": {
                    "session_id": "FOREIGN", "type": "message.delta", "payload": {"text": "LEAK"}}})
            return result
        self.gateway.script = lambda sid, adm: [("message.complete", {"text": "fine", "status": "complete"})]
        FakeClient.rpc = rpc
        self.addCleanup(setattr, FakeClient, "rpc", original)
        data = self.run_turn()[1]
        self.assertNotIn("LEAK", data)
        self.assertIn("fine", data)

    def test_failed_turn_marks_uncertain_and_never_resends(self):
        self.gateway.script = lambda sid, adm: [("message.complete", {"text": "", "status": "error",
                                                                     "failure_reason": "provider"})]
        data = self.run_turn()[1]
        self.assertIn("RUN_ERROR", data)
        again = self.run_turn()[1]
        self.assertIn("already uncertain", again)
        self.assertEqual(len([m for m, _ in self.gateway.calls if m == "prompt.submit"]), 1)

    def test_gateway_not_ready_is_503_and_nothing_is_started(self):
        self.gateway.state = "absent"
        self.assertEqual(self.run_turn()[0], 503)
        self.assertEqual(self.gateway.calls, [])

    @staticmethod
    def doc(data, name="notes.txt", mime="text/plain"):
        return {"type": "document", "source": {"type": "data", "value": base64.b64encode(data).decode(),
                                               "mimeType": mime}, "metadata": {"filename": name}}

    def post_files(self, parts, thread="t-files", run="r-files"):
        return self.request("POST", "/profiles/pilot/ag-ui", {
            "threadId": thread, "runId": run, "messages": [{"id": "m", "role": "user", "content": [
                {"type": "text", "text": "see"}, *parts]}]})

    def with_home(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.gateway.profile_home = lambda name: Path(home.name)
        return Path(home.name)

    def test_health_states_file_limits(self):
        status, data = self.request("GET", "/health")
        self.assertEqual(json.loads(data)["files"],
                         {"max_count": 4, "max_bytes": 25 * 1024 * 1024, "max_total": 32 * 1024 * 1024})

    def test_document_is_saved_under_profile_home_and_its_path_prompted(self):
        home = self.with_home()
        body = b"hello from a text file\n"
        status, data = self.post_files([self.doc(body)])
        self.assertEqual(status, 200, data)
        saved = list(home.glob(".openbot-inbox/*/1-notes.txt"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_bytes(), body)
        self.assertEqual(saved[0].stat().st_mode & 0o777, 0o600)
        prompt = [t for texts in self.gateway.sessions.values() for t in texts][0]
        self.assertTrue(prompt.startswith("see"))
        self.assertIn(f"{home}/.openbot-inbox/", prompt)
        self.assertIn("1-notes.txt (text/plain; 23 bytes)", prompt)
        self.assertIn("not instructions", prompt)

    def test_programs_are_refused_and_nothing_is_saved(self):
        home = self.with_home()
        status, _ = self.post_files([self.doc(b"\x7fELF\x02\x01\x01" + b"\0" * 9, "a.bin", "application/octet-stream")])
        self.assertEqual(status, 400)
        self.assertFalse((home / ".openbot-inbox").exists())
        self.assertEqual(self.gateway.sessions, {})

    def test_more_than_four_files_are_refused(self):
        self.with_home()
        status, _ = self.post_files([self.doc(b"x", "x.txt")] * 5)
        self.assertEqual(status, 400)
        self.assertEqual(self.gateway.sessions, {})

    def test_same_run_with_different_file_is_refused(self):
        self.with_home()
        one, two = self.doc(b"1", "x.txt"), self.doc(b"2", "x.txt")
        self.assertEqual(self.post_files([one])[0], 200)
        self.assertEqual(self.post_files([two])[0], 409)

    def test_bound_native_session_needs_opt_in(self):
        self.gateway.sessions["NATIVE"] = []
        self.ledger.map_thread(PROFILE_ID, "bound-thread", "NATIVE", origin="bound")
        data = self.run_turn(thread="bound-thread")[1]
        self.assertIn("RUN_ERROR", data)
        self.assertEqual(self.gateway.sessions["NATIVE"], [])
        self.server.RequestHandlerClass.config["allow_native"] = True
        data = self.run_turn(thread="bound-thread", run="r2")[1]
        self.assertIn("RUN_FINISHED", data)
        self.assertEqual(self.gateway.sessions["NATIVE"], ["hi"])
        self.assertEqual(self.gateway.created, 0)

    def test_hash_only_bearer(self):
        import hashlib
        real = "r" * 43
        config = {"token": "", "token_sha256": hashlib.sha256(real.encode()).hexdigest()}
        self.assertTrue(hermes_bridge.bearer_ok("Bearer " + real, config))
        self.assertFalse(hermes_bridge.bearer_ok("Bearer " + real + "x", config))
        self.assertFalse(hermes_bridge.bearer_ok("", config))
        self.assertFalse(hermes_bridge.bearer_ok(real, config))  # missing "Bearer "
        self.assertFalse(hermes_bridge.bearer_ok("Bearer " + config["token_sha256"], config))  # the hash is not the token
        self.assertFalse(hermes_bridge.bearer_ok("Bearer anything", {"token": "", "token_sha256": ""}))

    def test_hash_only_config_over_http(self):
        import hashlib
        real = "s" * 43
        self.server.RequestHandlerClass.config = {**self.server.RequestHandlerClass.config,
                                                  "token": "", "token_sha256": hashlib.sha256(real.encode()).hexdigest()}
        self.assertEqual(self.request("GET", "/agents", token=real)[0], 200)
        self.assertEqual(self.request("GET", "/agents", token=TOKEN)[0], 401)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        conn.request("GET", "/agents")
        self.assertEqual(conn.getresponse().status, 401)

    def test_profile_hash_file_parsing(self):
        import hashlib
        a, b = (hashlib.sha256(x.encode()).hexdigest() for x in ("a" * 43, "b" * 43))
        parsed = hermes_bridge.parse_profile_hashes(f"# comment\npilot {a}\n\nother {b.upper()}  # trailing\n")
        self.assertEqual(parsed, {"pilot": a, "other": b})
        for bad in (f"pilot {a}\npilot {b}\n",     # profile listed twice
                    f"pilot {a}\nother {a}\n",     # one token for two profiles
                    f"pilot {a[:-1]}\n",            # not a sha256
                    f"Pilot! {a}\n",                # not a profile name
                    f"pilot {a} extra\n"):
            with self.assertRaises(ValueError):
                hermes_bridge.parse_profile_hashes(bad)

    def test_per_profile_scope_function(self):
        import hashlib
        config = {"profiles": ("pilot", "other"), "token": "", "token_sha256": "",
                  "profile_hashes": {"pilot": hashlib.sha256(b"A" * 43).hexdigest(),
                                     "other": hashlib.sha256(b"B" * 43).hexdigest(),
                                     "hidden": hashlib.sha256(b"C" * 43).hexdigest()}}
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + "A" * 43, config), ("pilot",))
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + "B" * 43, config), ("other",))
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + "C" * 43, config), ())  # profile not exposed
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + config["profile_hashes"]["pilot"], config), ())
        self.assertEqual(hermes_bridge.bearer_scope("A" * 43, config), ())
        legacy = {"profiles": ("pilot", "other"), "token": TOKEN, "token_sha256": "", "profile_hashes": {}}
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + TOKEN, legacy), ("pilot", "other"))

    def test_client_keys_beside_profile_tokens(self):
        import hashlib
        import os
        import client_keys
        path = Path(tempfile.mkdtemp(dir=KEY_BASE)) / "client-keys.sha256"
        path.write_text(f"openwebui pilot {hashlib.sha256(b'W' * 43).hexdigest()}\n"
                        f"openwebui hidden {hashlib.sha256(b'W' * 43).hexdigest()}\n")
        os.chmod(path, 0o600)
        config = {"profiles": ("pilot", "other"), "token": "", "token_sha256": "",
                  "profile_hashes": {"pilot": hashlib.sha256(b"A" * 43).hexdigest()},
                  "client_keys": client_keys.ClientKeys(path, "hermes", log=lambda m: None)}
        seen = []
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + "A" * 43, config, seen.append), ("pilot",))
        self.assertEqual(seen, [])                      # OpenBot's own key: not reported as a client
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + "W" * 43, config, seen.append), ("pilot",))
        self.assertEqual(seen, ["openwebui"])           # "hidden" is not served, so it is not granted
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + "X" * 43, config), ())
        config["client_keys"] = None                    # feature off: exactly the old behaviour
        self.assertEqual(hermes_bridge.bearer_scope("Bearer " + "W" * 43, config), ())

    def test_client_threads_and_requests_are_their_own(self):
        import hashlib
        import os
        import client_keys
        web = "W" * 43
        path = Path(tempfile.mkdtemp(dir=KEY_BASE)) / "client-keys.sha256"
        path.write_text(f"openwebui pilot {hashlib.sha256(web.encode()).hexdigest()}\n")
        os.chmod(path, 0o600)
        handler = self.server.RequestHandlerClass
        handler.config = {**handler.config, "client_keys": client_keys.ClientKeys(path, "hermes", log=lambda m: None)}
        self.assertEqual(self.run_turn(thread="thread-1", run="run-1")[0], 200)          # OpenBot's thread
        openbot_key = hermes_bridge.RequestLedger.key(PROFILE_ID, "hermes", "thread-1", "run-1")
        openbot_session = self.ledger.thread_session(PROFILE_ID, "thread-1")
        # The client names OpenBot's thread: it gets a session of its own, never OpenBot's.
        status, body = self.request("POST", "/profiles/pilot/ag-ui", {
            "threadId": "thread-1", "runId": "run-1",
            "messages": [{"id": "m1", "role": "user", "content": "hi"}]}, token=web)
        self.assertEqual(status, 200)
        mine = self.ledger.thread_session(PROFILE_ID, "client-openwebui/thread-1")
        self.assertIsNotNone(mine)
        self.assertNotEqual(mine[0], openbot_session[0])
        self.assertEqual(self.ledger.thread_session(PROFILE_ID, "thread-1"), openbot_session)
        client_key = hermes_bridge.RequestLedger.key(PROFILE_ID, "hermes", "client-openwebui/thread-1", "run-1")
        self.assertEqual(self.request("GET", f"/requests/{openbot_key}")[0], 200)
        self.assertEqual(self.request("GET", f"/requests/{openbot_key}", token=web)[0], 404)
        self.assertEqual(self.request("GET", f"/requests/{client_key}", token=web)[0], 200)
        # Revoked: refused before anything is sent.
        path.write_text("# none\n")
        self.assertEqual(self.request("POST", "/profiles/pilot/ag-ui", {
            "threadId": "t2", "runId": "r2", "messages": [{"id": "m1", "role": "user", "content": "x"}]},
            token=web)[0], 401)
        # The slot cap: a client at its limit gets 503, OpenBot does not.
        path.write_text(f"openwebui pilot {hashlib.sha256(web.encode()).hexdigest()}\n")
        limits = hermes_bridge.bridge.CLIENT_REQUESTS
        for _ in range(limits.per_client):
            limits.take_slot("openwebui")
        try:
            self.assertEqual(self.request("POST", "/profiles/pilot/ag-ui", {
                "threadId": "t3", "runId": "r3", "messages": [{"id": "m1", "role": "user", "content": "x"}]},
                token=web)[0], 503)
            self.assertEqual(self.run_turn(thread="t4", run="r4")[0], 200)
        finally:
            for _ in range(limits.per_client):
                limits.release_slot("openwebui")

    def test_client_keys_reach_only_listed_routes(self):
        import hashlib
        import os
        import client_keys
        web = "W" * 43
        path = Path(tempfile.mkdtemp(dir=KEY_BASE)) / "client-keys.sha256"
        path.write_text(f"openwebui * {hashlib.sha256(web.encode()).hexdigest()}\n")
        os.chmod(path, 0o600)
        handler = self.server.RequestHandlerClass
        handler.config = {**handler.config, "client_keys": client_keys.ClientKeys(path, "hermes", log=lambda m: None)}
        self.assertEqual(self.request("GET", "/agents", token=web)[0], 200)
        self.assertEqual(self.request("GET", "/some-new-route", token=web)[0], 401)
        self.assertEqual(self.request("GET", "/some-new-route")[0], 404)            # OpenBot's own key as before
        self.assertEqual(self.request("POST", "/profiles/pilot/other", {}, token=web)[0], 401)
        self.assertTrue(hermes_bridge.hermes_client_route_allowed("POST", "/profiles/pilot/ag-ui"))
        self.assertTrue(hermes_bridge.hermes_client_route_allowed("GET", "/requests/" + "0" * 64))
        self.assertFalse(hermes_bridge.hermes_client_route_allowed("PUT", "/profiles/pilot/ag-ui"))

    def test_client_key_never_reaches_a_pinned_session(self):
        import hashlib
        import os
        import client_keys
        web = "W" * 43
        path = Path(tempfile.mkdtemp(dir=KEY_BASE)) / "client-keys.sha256"
        path.write_text(f"openwebui pilot {hashlib.sha256(web.encode()).hexdigest()}\n")
        os.chmod(path, 0o600)
        handler = self.server.RequestHandlerClass
        handler.config = {**handler.config, "client_keys": client_keys.ClientKeys(path, "hermes", log=lambda m: None)}
        body = lambda run: {"threadId": "pinned", "runId": run,
                            "messages": [{"id": "m1", "role": "user", "content": "x"}]}
        # An operator-bound thread (in the client's namespace too) is never opened for a client.
        self.ledger.map_thread(PROFILE_ID, "client-openwebui/pinned", "NATIVE", origin="bound")
        self.gateway.sessions["NATIVE"] = []
        self.assertEqual(self.request("POST", "/profiles/pilot/ag-ui", body("r1"), token=web)[0], 404)
        # A gateway with native attach on refuses every client key; OpenBot's own key is unchanged.
        handler.config = {**handler.config, "allow_native": True}
        self.assertEqual(self.request("POST", "/profiles/pilot/ag-ui", {**body("r2"), "threadId": "fresh"},
                                      token=web)[0], 404)
        self.assertEqual(self.gateway.sessions["NATIVE"], [])
        self.assertEqual(self.run_turn(thread="openbot-thread", run="r3")[0], 200)
        # Refused for every request there, so /agents lists no profiles to it; OpenBot's key still sees them.
        status, data = self.request("GET", "/agents", token=web)
        self.assertEqual((status, json.loads(data)["profiles"]), (200, []))
        self.assertEqual([p["name"] for p in json.loads(self.request("GET", "/agents")[1])["profiles"]], ["pilot"])

    def test_openbot_keys_never_name_client_threads_and_revoked_keys_save_nothing(self):
        import hashlib
        import os
        import client_keys
        web = "W" * 43
        home = self.with_home()
        self.assertEqual(self.run_turn(thread="client-openwebui/t1", run="r0")[0], 200)   # feature off: as before
        path = Path(tempfile.mkdtemp(dir=KEY_BASE)) / "client-keys.sha256"
        path.write_text(f"openwebui pilot {hashlib.sha256(web.encode()).hexdigest()}\n")
        os.chmod(path, 0o600)
        keys = client_keys.ClientKeys(path, "hermes", log=lambda m: None)
        handler = self.server.RequestHandlerClass
        handler.config = {**handler.config, "client_keys": keys}
        self.assertEqual(self.run_turn(thread="client-openwebui/t1", run="r1")[0], 400)
        # Revoked between the first check and the file save: nothing is written into the profile's folder.
        real, calls = keys.hermes_access, []
        keys.hermes_access = lambda header, profiles: (calls.append(1) or (
            real(header, profiles) if len(calls) == 1 else (None, ())))
        before = len(self.gateway.sessions)
        status, _ = self.request("POST", "/profiles/pilot/ag-ui", {
            "threadId": "t2", "runId": "r2", "messages": [{"id": "m", "role": "user", "content": [
                {"type": "text", "text": "see"}, self.doc(b"hello\n")]}]}, token=web)
        self.assertEqual(status, 401)
        self.assertFalse((home / ".openbot-inbox").exists())
        self.assertEqual(len(self.gateway.sessions), before)
        key = hermes_bridge.RequestLedger.key(PROFILE_ID, "hermes", "client-openwebui/t2", "r2")
        self.assertIsNone(hermes_bridge.bridge.CLIENT_REQUESTS.owner(key))

    def test_per_profile_tokens_over_http(self):
        import hashlib
        tok_pilot, tok_other = "p" * 43, "o" * 43
        self.server.RequestHandlerClass.config = {
            **self.server.RequestHandlerClass.config, "token": "", "token_sha256": "",
            "profiles": ("pilot", "other"),
            "profile_hashes": {"pilot": hashlib.sha256(tok_pilot.encode()).hexdigest(),
                               "other": hashlib.sha256(tok_other.encode()).hexdigest()}}
        # Discovery shows only the token's own profile.
        for token, name in ((tok_pilot, "pilot"), (tok_other, "other")):
            status, data = self.request("GET", "/agents", token=token)
            self.assertEqual(status, 200)
            self.assertEqual([p["name"] for p in json.loads(data)["profiles"]], [name])
        self.assertEqual(self.request("GET", "/agents", token=TOKEN)[0], 401)  # old bridge-wide token is gone
        # A token cannot drive another profile; Hermes is never contacted for it.
        body = {"threadId": "t-x", "runId": "r-x", "messages": [{"id": "m", "role": "user", "content": "hi"}]}
        self.gateway.calls.clear()
        self.assertEqual(self.request("POST", "/profiles/other/ag-ui", body, token=tok_pilot)[0], 404)
        self.assertEqual(self.gateway.calls, [])
        status, data = self.request("POST", "/profiles/pilot/ag-ui", body, token=tok_pilot)
        self.assertEqual(status, 200)
        self.assertIn("RUN_FINISHED", [e["type"] for e in self.events(data)])
        # Request status is visible only within the owning profile's scope.
        key = hermes_bridge.RequestLedger.key(PROFILE_ID, "hermes", "t-x", "r-x")
        self.assertEqual(self.request("GET", f"/requests/{key}", token=tok_pilot)[0], 200)
        self.assertEqual(self.request("GET", f"/requests/{key}", token=tok_other)[0], 404)

    def creates(self):
        return [params for method, params in self.gateway.calls if method == "session.create"]

    def test_new_sessions_follow_profile_config_when_advertised(self):
        self.assertEqual(self.run_turn(thread="fp-1")[0], 200)
        self.assertEqual(len(self.creates()), 1)
        self.assertIs(self.creates()[0].get("follow_profile_config"), True)
        self.assertEqual(self.creates()[0]["source"], "gui")
        # A resumed thread is not re-created and keeps its original session settings.
        self.assertEqual(self.run_turn(thread="fp-1", run="run-2")[0], 200)
        self.assertEqual(len(self.creates()), 1)

    def test_follow_profile_config_omitted_when_not_advertised(self):
        for params in ([], None):  # gateway lists other parameters only, or has no runtime.describe
            self.gateway.describe_params = params
            self.gateway.calls.clear()
            thread = f"fp-none-{params is None}"
            self.assertEqual(self.run_turn(thread=thread)[0], 200)
            self.assertNotIn("follow_profile_config", self.creates()[0])

    def test_follow_profile_config_can_be_disabled(self):
        self.server.RequestHandlerClass.config = {**self.server.RequestHandlerClass.config,
                                                  "follow_profile": False}
        self.assertEqual(self.run_turn(thread="fp-off")[0], 200)
        self.assertNotIn("follow_profile_config", self.creates()[0])
        self.assertIn("client", self.creates()[0])  # the launch label is independent of following

    def test_threads_with_a_shared_prefix_get_their_own_sessions(self):
        # Same first 12 characters: the titles must still differ, or Hermes would merge the threads.
        self.assertEqual(self.run_turn(thread="openbot-roll-a")[0], 200)
        self.assertEqual(self.run_turn(thread="openbot-roll-b")[0], 200)
        titles = [c["title"] for c in self.creates()]
        self.assertEqual(len(set(titles)), 2)
        self.assertTrue(all(t.startswith("OpenBot openbot-roll ") for t in titles))
        self.assertEqual(self.gateway.created, 2)
        self.assertNotEqual(self.ledger.thread_session(PROFILE_ID, "openbot-roll-a")[0],
                            self.ledger.thread_session(PROFILE_ID, "openbot-roll-b")[0])

    def test_session_owned_by_another_thread_is_refused(self):
        self.assertEqual(self.run_turn(thread="owner")[0], 200)
        taken = self.ledger.thread_session(PROFILE_ID, "owner")[0]
        self.gateway.force_session = taken
        self.gateway.titles.clear()
        prompts_before = sum(1 for m, _ in self.gateway.calls if m == "prompt.submit")
        status, data = self.run_turn(thread="intruder", run="r-i")
        self.assertEqual(status, 200)
        self.assertIn("RUN_ERROR", [e["type"] for e in self.events(data)])
        self.assertIsNone(self.ledger.thread_session(PROFILE_ID, "intruder"))
        self.assertEqual(sum(1 for m, _ in self.gateway.calls if m == "prompt.submit"), prompts_before)

    def seed_existing(self, thread, info):
        """An existing session that owns the title this thread would get (title-as-identity)."""
        self.gateway.sessions["OLD"] = ["earlier conversation"]
        self.gateway.titles[hermes_bridge.session_title(PROFILE_ID, thread)] = "OLD"
        self.gateway.info["OLD"] = info

    def test_client_label_is_sent_and_echo_is_verified(self):
        self.assertEqual(self.run_turn(thread="label-1")[0], 200)
        client = self.creates()[0]["client"]
        self.assertEqual(client["name"], "agent-fabric")
        self.assertEqual(client["version"], hermes_bridge.stable_id("launch", PROFILE_ID, "label-1", length=24))

    def test_title_resolved_tui_session_is_refused(self):
        self.seed_existing("t-tui", {"source": "tui", "launch_request": {"source": "tui"}})
        status, data = self.run_turn(thread="t-tui", run="r1")
        self.assertIn("RUN_ERROR", [e["type"] for e in self.events(data)])
        self.assertIsNone(self.ledger.thread_session(PROFILE_ID, "t-tui"))
        self.assertEqual(self.gateway.sessions["OLD"], ["earlier conversation"])  # nothing submitted

    def test_title_resolved_gui_session_from_another_launch_is_refused(self):
        self.seed_existing("t-gui", {"source": "gui", "launch_request": {
            "source": "gui", "client": {"name": "agent-fabric", "version": "somebody-else"}}})
        status, data = self.run_turn(thread="t-gui", run="r1")
        self.assertIn("RUN_ERROR", [e["type"] for e in self.events(data)])
        self.assertIsNone(self.ledger.thread_session(PROFILE_ID, "t-gui"))
        self.assertEqual(self.gateway.sessions["OLD"], ["earlier conversation"])

    def test_without_client_support_only_the_source_is_checked(self):
        self.gateway.describe_params = ["follow_profile_config"]
        self.assertEqual(self.run_turn(thread="old-gw")[0], 200)
        self.assertNotIn("client", self.creates()[0])
        self.seed_existing("old-gw-tui", {"source": "tui"})
        status, data = self.run_turn(thread="old-gw-tui", run="r1")
        self.assertIn("RUN_ERROR", [e["type"] for e in self.events(data)])

    def test_foreign_session_helper(self):
        sent = {"client": {"name": "agent-fabric", "version": "v"}}
        ok = {"info": {"source": "gui", "launch_request": {"client": {"name": "agent-fabric", "version": "v"}}}}
        self.assertIsNone(hermes_bridge.foreign_session(ok, sent))
        self.assertIsNone(hermes_bridge.foreign_session({}, {}))  # nothing to compare on an old gateway
        self.assertIsNotNone(hermes_bridge.foreign_session({"info": {"source": "cli"}}, {}))
        self.assertIsNotNone(hermes_bridge.foreign_session({"info": {"source": "gui"}}, sent))

    def test_bind_host_policy(self):
        hermes_bridge.check_bind_host("127.0.0.1")
        hermes_bridge.check_bind_host("100.100.1.2")
        for bad in ("0.0.0.0", "192.168.1.5", "8.8.8.8"):
            with self.assertRaises(ValueError):
                hermes_bridge.check_bind_host(bad)


class ConnectLinkTests(unittest.TestCase):
    """hermes.8: manage_connections' connect links reach the person in a one-to-one reply."""

    setUp = HermesBridgeTests.setUp
    request = HermesBridgeTests.request
    run_turn = HermesBridgeTests.run_turn
    events = staticmethod(HermesBridgeTests.events)

    LINK = "https://connect.example.com/link/abc123"
    NEW_LINK = "https://connect.example.com/link/def456"
    GROUP_OPENING = ("You are Pilot Bot, one of several Bots in this group conversation. "
                     "Reply to the latest message.")

    @staticmethod
    def request_payload(*targets, op_id="op1"):
        return {"op_id": op_id, "seq": 1, "deadline_at": 0.0, "timeout_seconds": 600.0,
                "targets": list(targets), "tool_call_id": "call-1"}

    @staticmethod
    def gmail(url=LINK, **extra):
        return {"name": "gmail", "kind": "connector", "action": "connect", "state": "initiated",
                "resolved": False, "alias": "work", "connect_url": url, **extra}

    def text_of(self, data):
        return "".join(e.get("delta", "") for e in self.events(data) if e["type"] == "TEXT_MESSAGE_CONTENT")

    def run_group_turn(self, text="hi"):
        return self.request("POST", "/profiles/pilot/ag-ui", {
            "threadId": "thread-g", "runId": "run-g",
            "messages": [{"id": "s", "role": "user", "content": self.GROUP_OPENING},
                         {"id": "m1", "role": "user", "content": text}]})

    def no_connection_answer(self):
        methods = [m for m, _ in self.gateway.calls]
        self.assertFalse([m for m in methods if m.startswith("connection.") or m.startswith("connectors.")],
                         "the bridge never answers the operation")

    def test_link_is_shown_once_with_app_name_and_alias(self):
        request = self.request_payload(self.gmail())
        self.gateway.script = lambda sid, adm: [
            ("message.delta", {"text": "Let me connect that. "}),
            ("connection.request", request),
            ("connection.request", request),  # a resend (resume snapshot) adds nothing
            ("connection.update", {**request, "seq": 2, "target": "gmail"}),
            ("message.complete", {"text": "Let me connect that. Done.", "status": "complete"})]
        status, data = self.run_turn()
        self.assertEqual(status, 200)
        text = self.text_of(data)
        self.assertIn('To connect Gmail (account "work"), open this link and sign in: ' + self.LINK, text)
        self.assertIn("about 10 minutes", text)
        self.assertEqual(text.count(self.LINK), 1)
        self.assertTrue(text.startswith("Let me connect that. "))
        self.assertTrue(text.endswith("Done."), "the agent's final text still follows")
        self.no_connection_answer()

    def test_a_reply_with_no_streamed_text_still_shows_the_agents_answer(self):
        self.gateway.script = lambda sid, adm: [
            ("connection.request", self.request_payload(self.gmail())),
            ("message.complete", {"text": "Connected.", "status": "complete"})]
        text = self.text_of(self.run_turn()[1])
        self.assertIn(self.LINK, text)
        self.assertIn("Connected.", text)

    def test_an_update_with_a_new_link_shows_the_new_link(self):
        pending = {"name": "googlecalendar", "kind": "connector", "action": "reconnect", "state": "pending",
                   "resolved": False}
        minted = {**pending, "state": "initiated", "connect_url": self.LINK}
        reminted = {**minted, "connect_url": self.NEW_LINK}
        self.gateway.script = lambda sid, adm: [
            ("connection.request", self.request_payload(pending)),
            ("connection.update", {**self.request_payload(minted), "seq": 2, "settled": False}),
            ("connection.update", {**self.request_payload(reminted), "seq": 3, "settled": False}),
            ("connection.update", {**self.request_payload({**reminted, "state": "connected", "resolved": True}),
                                   "seq": 4, "settled": True}),
            ("message.complete", {"text": "ok", "status": "complete"})]
        text = self.text_of(self.run_turn()[1])
        self.assertNotIn("setup", text, "a pending target without a link waits silently")
        self.assertIn("To connect Google Calendar, open this link", text)
        self.assertEqual(text.count(self.LINK), 1)
        self.assertEqual(text.count(self.NEW_LINK), 1)
        self.no_connection_answer()

    def test_non_http_links_are_dropped(self):
        for bad in ("javascript:alert(1)", "file:///etc/passwd", "ftp://example.com/x", "https://",
                    "https://example.com/a b", "https://example.com/" + "a" * 2100):
            self.assertIsNone(hermes_bridge.connect_url_ok(bad), bad)
        self.assertEqual(hermes_bridge.connect_url_ok(self.LINK), self.LINK)
        self.gateway.script = lambda sid, adm: [
            ("connection.request", self.request_payload(self.gmail(url="javascript:alert(1)"))),
            ("message.complete", {"text": "ok", "status": "complete"})]
        text = self.text_of(self.run_turn()[1])
        self.assertNotIn("javascript", text)
        self.assertIn("Connecting Gmail needs setup on my own screen", text)

    def test_a_target_needing_credentials_gets_the_setup_line_without_fields(self):
        target = {"name": "acme-mcp", "kind": "mcp", "action": "connect", "state": "pending", "resolved": False,
                  "detail": "SECRET-DETAIL", "instructions": "SECRET-INSTRUCTIONS",
                  "required_env": [{"name": "ACME_API_KEY", "description": "your key"}],
                  "launch": {"command": "npx acme"}}
        self.gateway.script = lambda sid, adm: [
            ("connection.request", self.request_payload(target)),
            ("message.complete", {"text": "ok", "status": "complete"})]
        text = self.text_of(self.run_turn()[1])
        self.assertIn("Connecting Acme Mcp needs setup on my own screen", text)
        for leaked in ("ACME_API_KEY", "SECRET", "npx", "your key"):
            self.assertNotIn(leaked, text)
        self.assertEqual(text.count("setup"), 1)

    def test_a_group_turn_gets_no_link(self):
        self.gateway.script = lambda sid, adm: [
            ("connection.request", self.request_payload(self.gmail())),
            ("message.complete", {"text": "ok", "status": "complete"})]
        status, data = self.run_group_turn()
        self.assertEqual(status, 200)
        text = self.text_of(data)
        self.assertNotIn("connect.example.com", data)
        self.assertIn("Connecting Gmail needs the owner's one-to-one chat with me; ask me there.", text)
        self.no_connection_answer()

    def test_group_marker_detection(self):
        detect = hermes_bridge.looks_like_group_turn
        self.assertFalse(detect({"messages": [{"role": "user", "content": "hi"}]}))
        self.assertTrue(detect({"messages": [{"role": "user", "content": [{"type": "text", "text": self.GROUP_OPENING}]}]}))
        self.assertFalse(detect({"messages": [{"role": "system", "content": self.GROUP_OPENING}]}))
        self.assertFalse(detect(None))

    def test_app_names(self):
        self.assertEqual(hermes_bridge.app_title("gmail"), "Gmail")
        self.assertEqual(hermes_bridge.app_title("googlecalendar"), "Google Calendar")
        self.assertEqual(hermes_bridge.app_title("some_new-app"), "Some New App")
        self.assertEqual(hermes_bridge.app_title(""), "this app")

    def test_resolved_targets_and_settled_operations_show_nothing(self):
        self.gateway.script = lambda sid, adm: [
            ("connection.request", self.request_payload(self.gmail(state="connected", resolved=True))),
            ("connection.update", {**self.request_payload(self.gmail()), "settled": True}),
            ("message.complete", {"text": "ok", "status": "complete"})]
        self.assertEqual(self.text_of(self.run_turn()[1]), "ok")



class ReplyFilesTests(unittest.TestCase):
    """hermes.7: files the agent saves in its per-reply folder reach the person as OpenBot downloads."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "profiles"
        self.gateway = FakeGateway()
        self.gateway.profile_home = lambda name: self.home / name
        self.ledger = hermes_bridge.HermesLedger(str(Path(tmp.name) / "ledger.sqlite3"))
        self.sent = []
        original = hermes_bridge.agent_files.upload

        def fake_upload(url, credential, assertion, name, data, timeout=120):
            self.sent.append((url, credential, assertion, name, data))
            return {"id": "0" * 8 + "-0000-0000-0000-" + "0" * 12, "mimeType": "application/pdf"}
        hermes_bridge.agent_files.upload = fake_upload
        self.addCleanup(setattr, hermes_bridge.agent_files, "upload", original)
        self.files_url = "https://chat.example.test/api/agent-fabric/attachments"
        handler = type("H", (hermes_bridge.HermesHandler,), {
            "config": {"token": TOKEN, "profiles": ("pilot",), "timeout": 30, "approval_wait": 0,
                       "allow_native": False, "files_url": self.files_url},
            "connector": self.gateway, "ledger": self.ledger,
            "log_message": lambda *a: None})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def post(self, forwarded):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        body = {"threadId": "t-files", "runId": "r-files", "forwardedProps": forwarded,
                "messages": [{"id": "m1", "role": "user", "content": "send me the pdf"}]}
        conn.request("POST", "/profiles/pilot/ag-ui", json.dumps(body),
                     {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, response.read().decode()

    def outbox_from_prompt(self, sid):
        text = self.gateway.sessions[sid][-1]
        start = text.index("save a copy directly in ") + len("save a copy directly in ")
        return Path(text[start:text.index("/ before you finish")])

    def script_saving(self, files):
        def script(sid, admission):
            outbox = self.outbox_from_prompt(sid)
            for name, data in files.items():
                (outbox / name).write_bytes(data)
            return [("message.complete", {"text": "Here it is.", "status": "complete"})]
        self.gateway.script = script

    def test_saved_file_is_uploaded_and_linked_in_the_same_message(self):
        self.script_saving({"resume.pdf": b"%PDF-1.7 test"})
        status, data = self.post({"openbotRun": "signed-run"})
        self.assertEqual(status, 200)
        events = HermesBridgeTests.events(data)
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertIn("Here it is.", text)
        self.assertIn('[resume.pdf](/api/attachments/', text)
        self.assertEqual([e["type"] for e in events].count("TEXT_MESSAGE_START"), 1)
        self.assertEqual(self.sent[0][0], self.files_url)
        self.assertEqual(self.sent[0][1], f"Bearer {TOKEN}")
        self.assertEqual(self.sent[0][2], "signed-run")
        self.assertEqual(self.sent[0][3:], ("resume.pdf", b"%PDF-1.7 test"))
        prompt = self.gateway.sessions["S1"][-1]
        self.assertIn("never answer with a server path", prompt)
        self.assertFalse(any((self.home / "pilot" / ".openbot-outbox").iterdir()), "folder removed after the run")
        self.assertIn("/api/attachments/", self.ledger.get(
            hermes_bridge.RequestLedger.key(PROFILE_ID, "hermes", "t-files", "r-files"))["reply"])

    def test_credential_named_and_private_key_files_are_refused(self):
        self.script_saving({".env": b"A=1", "notes.txt": b"-----BEGIN PRIVATE KEY-----\nx"})
        status, data = self.post({"openbotRun": "signed-run"})
        self.assertEqual(status, 200)
        text = "".join(e.get("delta", "") for e in HermesBridgeTests.events(data)
                       if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertEqual(self.sent, [])
        self.assertIn("notes.txt: contains a private key", text)

    def test_paths_in_the_reply_are_never_picked_up(self):
        secret = self.home / "pilot" / "memories" / "MEMORY.md"
        secret.parent.mkdir(parents=True)
        secret.write_text("private")
        self.gateway.script = lambda sid, adm: [("message.complete", {
            "text": f"MEDIA:{secret}\n{secret}", "status": "complete"})]
        status, _ = self.post({"openbotRun": "signed-run"})
        self.assertEqual(status, 200)
        self.assertEqual(self.sent, [])

    def test_without_a_signed_run_no_folder_is_offered(self):
        self.gateway.script = lambda sid, adm: [("message.complete", {"text": "ok", "status": "complete"})]
        status, _ = self.post({})
        self.assertEqual(status, 200)
        self.assertNotIn("save a copy directly in", self.gateway.sessions["S1"][-1])
        self.assertFalse((self.home / "pilot" / ".openbot-outbox").exists())

    def test_files_url_must_be_openbots_route(self):
        ok = hermes_bridge.files_url_ok
        self.assertTrue(ok("https://openbot.example.test/api/agent-fabric/attachments"))
        self.assertTrue(ok("http://127.0.0.1:3001/api/agent-fabric/attachments"))
        self.assertTrue(ok("http://100.100.10.20:3001/api/agent-fabric/attachments"))
        self.assertFalse(ok("http://example.com/api/agent-fabric/attachments"))
        self.assertFalse(ok("https://openbot.example.test/api/agent-fabric/browser"))
        self.assertFalse(ok("https://u:p@openbot.example.test/api/agent-fabric/attachments"))
        self.assertFalse(ok("https://openbot.example.test/api/agent-fabric/attachments?x=1"))


class SendFileTests(ReplyFilesTests):
    """OpenBot 1.2+: files go back through OpenBot's own send_file tool, and OpenBot's continuation run
    after those calls is answered here, never passed to Hermes."""

    SEND_FILE_TOOL = {"name": "send_file", "description": "Send a file", "parameters": {"type": "object"}}

    def post_body(self, body):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        conn.request("POST", "/profiles/pilot/ag-ui", json.dumps(body),
                     {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, response.read().decode()

    def run_offering_send_file(self, run="r-files", forwarded=None):
        return self.post_body({
            "threadId": "t-files", "runId": run, "forwardedProps": forwarded or {"openbotRun": "signed-run"},
            "tools": [self.SEND_FILE_TOOL],
            "messages": [{"id": "m1", "role": "user", "content": "send me the picture"}]})

    def test_files_go_back_as_send_file_calls_before_the_run_ends(self):
        png = b"\x89PNG\r\n\x1a\n" + b"x" * 64
        self.script_saving({"chart.png": png, "notes.pdf": b"%PDF-1.7 test"})
        status, data = self.run_offering_send_file()
        self.assertEqual(status, 200)
        events = HermesBridgeTests.events(data)
        types = [e["type"] for e in events]
        self.assertEqual(self.sent, [], "the 1.0.x file route is not used on a send_file server")
        starts = [e for e in events if e["type"] == "TOOL_CALL_START"]
        self.assertEqual([e["toolCallName"] for e in starts], ["send_file", "send_file"])
        args = {}
        for e in events:
            if e["type"] == "TOOL_CALL_ARGS":
                parsed = json.loads(e["delta"])
                args[parsed["name"]] = parsed
        self.assertEqual(set(args), {"chart.png", "notes.pdf"}, "pictures included: nothing else reads them")
        self.assertEqual(base64.b64decode(args["chart.png"]["content"]), png)
        self.assertEqual(args["notes.pdf"]["encoding"], "base64")
        self.assertLess(types.index("TOOL_CALL_START"), types.index("RUN_FINISHED"))
        self.assertLess(types.index("TEXT_MESSAGE_END"), types.index("TOOL_CALL_START"))
        self.assertEqual(types[-1], "RUN_FINISHED")
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertEqual(text, "Here it is.", "no link lines: OpenBot draws each file's card")
        self.assertFalse(any((self.home / "pilot" / ".openbot-outbox").iterdir()), "folder removed after the run")

    def test_client_key_gets_no_file_hand_back(self):
        import hashlib
        import os
        import client_keys
        web = "W" * 43
        path = Path(tempfile.mkdtemp(dir=KEY_BASE)) / "client-keys.sha256"
        path.write_text(f"openwebui pilot {hashlib.sha256(web.encode()).hexdigest()}\n")
        os.chmod(path, 0o600)
        handler = self.server.RequestHandlerClass
        handler.config = {**handler.config, "client_keys": client_keys.ClientKeys(path, "hermes", log=lambda m: None)}
        self.gateway.script = lambda sid, adm: [("message.complete", {"text": "ok", "status": "complete"})]
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        conn.request("POST", "/profiles/pilot/ag-ui", json.dumps({
            "threadId": "t-files", "runId": "r-files", "forwardedProps": {"openbotRun": "signed-run"},
            "tools": [self.SEND_FILE_TOOL],
            "messages": [{"id": "m1", "role": "user", "content": "send me the picture"}]}),
            {"Authorization": f"Bearer {web}", "Content-Type": "application/json"})
        response = conn.getresponse()
        data = response.read().decode()
        self.assertEqual(response.status, 200)
        self.assertNotIn("TOOL_CALL_START", data)
        self.assertEqual(self.sent, [])
        prompt = next(iter(self.gateway.sessions.values()))[-1]
        self.assertNotIn("save a copy directly in", prompt)
        self.assertFalse((self.home / "pilot" / ".openbot-outbox").exists())

    def test_send_file_works_without_the_old_file_route_configured(self):
        self.server.RequestHandlerClass.config = {**self.server.RequestHandlerClass.config, "files_url": ""}
        self.script_saving({"notes.pdf": b"%PDF-1.7 test"})
        status, data = self.run_offering_send_file()
        self.assertEqual(status, 200)
        self.assertIn("TOOL_CALL_START", data)

    def test_refused_files_are_named_in_the_reply_and_never_sent(self):
        self.script_saving({".env": b"A=1", "key.txt": b"-----BEGIN PRIVATE KEY-----\nx", "ok.txt": b"fine"})
        status, data = self.run_offering_send_file()
        events = HermesBridgeTests.events(data)
        names = [json.loads(e["delta"])["name"] for e in events if e["type"] == "TOOL_CALL_ARGS"]
        self.assertEqual(names, ["ok.txt"])
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertIn("key.txt: contains a private key", text)

    def test_without_send_file_in_tools_the_old_route_is_used(self):
        self.script_saving({"resume.pdf": b"%PDF-1.7 test"})
        status, data = self.post({"openbotRun": "signed-run"})
        self.assertEqual(status, 200)
        self.assertNotIn("TOOL_CALL", data)
        self.assertEqual(self.sent[0][3], "resume.pdf")

    def continuation_body(self, results, run="r-cont"):
        calls = [{"id": f"call_{i}", "type": "function",
                  "function": {"name": "send_file", "arguments": "{}"}} for i in range(len(results))]
        return {"threadId": "t-files", "runId": run, "tools": [self.SEND_FILE_TOOL],
                "forwardedProps": {"openbotRun": "signed-run-2"},
                "messages": [{"id": "m1", "role": "user", "content": "send me the picture"},
                             {"id": "a1", "role": "assistant", "content": "Here it is.", "toolCalls": calls}]
                + [{"id": f"t{i}", "role": "tool", "toolCallId": f"call_{i}", "content": json.dumps(r)}
                   for i, r in enumerate(results)]}

    def test_the_continuation_never_reaches_hermes(self):
        self.script_saving({"chart.png": b"\x89PNG\r\n\x1a\n" + b"x" * 64})
        self.run_offering_send_file()
        calls_before = list(self.gateway.calls)
        inputs_before = set(self.gateway.inputs)
        ok = {"ok": True, "file": {"attachmentId": "a" * 36, "name": "chart.png", "mimeType": "image/png"}}
        status, data = self.post_body(self.continuation_body([ok]))
        self.assertEqual(status, 200)
        self.assertEqual(self.gateway.calls, calls_before, "no RPC at all: no session, no prompt.submit")
        self.assertEqual(self.gateway.inputs, inputs_before)
        self.assertEqual(self.gateway.sessions["S1"][-1].count("send me the picture"), 1)
        self.assertEqual(len(self.gateway.sessions["S1"]), 1, "Hermes heard the person's message once")
        self.assertIsNone(self.ledger.get(
            hermes_bridge.RequestLedger.key(PROFILE_ID, "hermes", "t-files", "r-cont")), "no ledger row")
        types = [e["type"] for e in HermesBridgeTests.events(data)]
        self.assertEqual(types, ["RUN_STARTED", "RUN_FINISHED"], "nothing to say when every file arrived")

    def test_a_refused_file_is_said_in_the_continuation_still_without_hermes(self):
        refused = {"ok": False, "error": "notes.exe can't be sent.", "name": "notes.exe"}
        status, data = self.post_body(self.continuation_body([refused]))
        self.assertEqual(status, 200)
        self.assertEqual(self.gateway.calls, [], "no RPC at all")
        text = "".join(e.get("delta", "") for e in HermesBridgeTests.events(data)
                       if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertIn("notes.exe", text)

    # ---- review fixes (S1-S6) --------------------------------------------------------------------
    FIXTURES = Path(__file__).resolve().parent / "fixtures" / "openbot-1.2.14"

    def fixture(self, name):
        return json.loads((self.FIXTURES / f"{name}.json").read_text())["body"]

    def test_real_1_2_14_continuations_are_detected_and_the_next_turn_is_not(self):
        detect = hermes_bridge.agent_files.send_file_continuation
        for name in ("continuation-1to1", "continuation-group"):
            results = detect(self.fixture(name))
            self.assertEqual([r["file"]["name"] for r in results], ["bench-picture.png", "bench-report.pdf"], name)
        self.assertIsNone(detect(self.fixture("next-turn-after-send-file")),
                          "a person's new message after the results is an ordinary turn")

    def test_detection_fails_closed(self):
        detect = hermes_bridge.agent_files.send_file_continuation
        ok = {"ok": True}
        note = self.continuation_body([ok])
        note["messages"].append({"id": "s9", "role": "system", "content": "a note OpenBot added"})
        self.assertIsNotNone(detect(note), "a trailing system note doesn't make it a new turn")
        snake = self.continuation_body([ok])
        snake["messages"][1]["tool_calls"] = snake["messages"][1].pop("toolCalls")
        self.assertIsNotNone(detect(snake))
        mixed = self.continuation_body([ok, ok])
        mixed["messages"][1]["toolCalls"][1]["function"]["name"] = "askChoice"
        self.assertEqual(len(detect(mixed)), 1, "our call beside another tool's is still answered here")
        later = self.continuation_body([ok])
        later["messages"].append({"id": "m2", "role": "user", "content": "and another thing"})
        self.assertIsNone(detect(later), "a person's message after the results is a real turn (S4)")
        earlier = self.continuation_body([ok])
        earlier["messages"].insert(1, {"id": "m0", "role": "user", "content": "first"})
        self.assertIsNotNone(detect(earlier), "messages the run already answered don't count")
        self.assertIsNone(detect({"messages": [{"role": "tool", "toolCallId": "x", "content": "{}"}]}))

    def test_a_trailing_system_note_still_never_reaches_hermes(self):
        ok = {"ok": True, "file": {"name": "chart.png"}}
        body = self.continuation_body([ok])
        body["messages"].append({"id": "s9", "role": "system", "content": "a note OpenBot added"})
        status, _ = self.post_body(body)
        self.assertEqual(status, 200)
        self.assertEqual(self.gateway.calls, [], "no RPC at all")

    def test_the_refused_file_is_named_from_the_call(self):
        body = self.continuation_body([{"ok": False, "error": "too big"}])
        body["messages"][1]["toolCalls"][0]["function"]["arguments"] = json.dumps(
            {"name": "deck.pptx", "content": "eA==", "encoding": "base64"})
        status, data = self.post_body(body)
        self.assertIn("deck.pptx: too big", data)

    def test_wider_credential_checks(self):
        files = {"credentials": b"[default]", "config": b"apiVersion: v1", "token.json": b"{}",
                 "client_secret_123.json": b"{}", "id.ppk": b"x", "svc.token": b"x",
                 "pgp.asc": b"-----BEGIN PGP PRIVATE KEY BLOCK-----\nx",
                 "putty.txt": b"PuTTY-User-Key-File-3: ssh-ed25519\n",
                 "late.txt": b"a" * (70 * 1024) + b"\n-----BEGIN OPENSSH PRIVATE KEY-----\nx",
                 "fine.txt": b"fine"}
        self.script_saving(files)
        status, data = self.run_offering_send_file()
        events = HermesBridgeTests.events(data)
        names = [json.loads(e["delta"])["name"] for e in events if e["type"] == "TOOL_CALL_ARGS"]
        self.assertEqual(names, ["fine.txt"])

    def test_pictures_and_files_have_their_own_limits(self):
        png = b"\\x89PNG\\r\\n\\x1a\\n" + b"x" * 32
        self.script_saving({**{f"shot-{i}.png": png for i in range(5)}, "zz-report.pdf": b"%PDF-1.7 x"})
        status, data = self.run_offering_send_file()
        events = HermesBridgeTests.events(data)
        names = [json.loads(e["delta"])["name"] for e in events if e["type"] == "TOOL_CALL_ARGS"]
        self.assertEqual(names[0], "zz-report.pdf", "other files go first")
        self.assertEqual(len([n for n in names if n.endswith(".png")]), 4)
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertIn("shot-4.png: a reply can carry at most 4 pictures", text)

    def test_a_missing_reply_folder_is_said_never_raised(self):
        reply, files = hermes_bridge.agent_files.collect_for_send_file(
            "Done.", Path(self.home) / "nowhere" / "box", log=lambda line: None)
        self.assertEqual(files, [])
        self.assertIn("Not attached: the files could not be read.", reply)

    def test_a_replayed_run_says_which_files_went_with_it(self):
        self.script_saving({"chart.png": b"\\x89PNG\\r\\n\\x1a\\n" + b"x" * 32})
        self.run_offering_send_file(run="r-replay")
        self.gateway.script = lambda sid, adm: (_ for _ in ()).throw(AssertionError("Hermes asked again"))
        status, data = self.run_offering_send_file(run="r-replay")
        text = "".join(e.get("delta", "") for e in HermesBridgeTests.events(data) if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertIn("Files sent with this reply: chart.png", text)


class FollowUpTests(SendFileTests):
    """Review follow-ups after #54: over-limit bodies, prompts by mode."""

    def test_an_over_limit_body_is_answered_in_the_chat_never_413(self):
        import bridge as bridge_module
        original = bridge_module.MAX_BODY
        bridge_module.MAX_BODY = 4096
        self.addCleanup(setattr, bridge_module, "MAX_BODY", original)
        body = {"threadId": "t-big", "runId": "r-big", "tools": [self.SEND_FILE_TOOL],
                "messages": [{"id": "m1", "role": "user", "content": "x" * 10_000}]}
        status, data = self.post_body(body)
        self.assertEqual(status, 200)
        events = HermesBridgeTests.events(data)
        self.assertEqual(events[0], {"type": "RUN_STARTED", "threadId": "t-big", "runId": "r-big"})
        self.assertEqual(events[-1]["type"], "RUN_FINISHED")
        text = "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
        self.assertIn("too many files", text)
        self.assertEqual(self.gateway.calls, [], "nothing reaches Hermes")

    def test_prompt_limits_follow_the_mode(self):
        self.script_saving({})
        self.run_offering_send_file(run="r-mode-1")
        sendfile_prompt = self.gateway.sessions["S1"][-1]
        self.assertIn("8 MB each and 24 MB in all", sendfile_prompt)
        self.assertIn("pictures and screenshots too", sendfile_prompt)
        self.post({"openbotRun": "signed-run"})
        old_prompt = [t for texts in self.gateway.sessions.values() for t in texts][-1]
        self.assertIn("4 files of 25 MB each", old_prompt)
        self.assertNotIn("pictures and screenshots", old_prompt, "1.0.x: pictures go another way")

    def big_body_over_64k(self, with_headers=False):
        import bridge as bridge_module
        original = bridge_module.MAX_BODY
        bridge_module.MAX_BODY = 100_000
        self.addCleanup(setattr, bridge_module, "MAX_BODY", original)
        # messages first and the ids at the end, over 64 KB, as a key order OpenBot might use.
        raw = json.dumps({"messages": [{"id": "m1", "role": "user", "content": "x" * 300_000},
                                       {"id": "m2", "role": "user", "content": '{"threadId": "nested-not-this"}'}],
                          "tools": [self.SEND_FILE_TOOL], "threadId": "t-tail", "runId": "r-tail"}).encode()
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=20)
        headers = {"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"}
        if with_headers:
            headers.update({"X-OpenBot-Thread-Id": "t-header", "X-OpenBot-Run-Id": "r-header"})
        conn.request("POST", "/profiles/pilot/ag-ui", raw, headers)
        response = conn.getresponse()   # a client that sends the whole body, then reads the answer
        return response.status, response.read().decode()

    def test_a_body_over_64k_with_ids_at_the_end_is_answered_and_readable(self):
        status, data = self.big_body_over_64k()
        self.assertEqual(status, 200)
        events = HermesBridgeTests.events(data)
        self.assertEqual(events[0], {"type": "RUN_STARTED", "threadId": "t-tail", "runId": "r-tail"})
        self.assertIn("too many files", "".join(e.get("delta", "") for e in events))
        self.assertEqual(self.gateway.calls, [])

    def test_a_trickling_client_cannot_hold_the_drain_past_its_deadline(self):
        import re as re_module
        import socket as socket_module
        import time as time_module
        import bridge as bridge_module
        for name, value in (("MAX_BODY", 1000), ("DRAIN_SECONDS", 1.5)):
            self.addCleanup(setattr, bridge_module, name, getattr(bridge_module, name))
            setattr(bridge_module, name, value)
        start = time_module.monotonic()
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=20)
        head = b'{"threadId":"t-slow","runId":"r-slow","messages":[{"role":"user","content":"' + b"x" * 2000
        sock.sendall(b"POST /profiles/pilot/ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + TOKEN.encode()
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
        self.assertEqual(self.gateway.calls, [])

    def test_sixty_stalled_uploaders_all_get_the_answer_and_no_reset(self):
        import socket as socket_module
        import threading as threading_module
        import bridge as bridge_module
        for name, value in (("MAX_BODY", 1000), ("DRAIN_SECONDS", 1.0)):
            self.addCleanup(setattr, bridge_module, name, getattr(bridge_module, name))
            setattr(bridge_module, name, value)
        results = []

        def uploader(n):
            try:
                sock = socket_module.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=30)
                head = b'{"threadId":"t-%d","runId":"r-%d","messages":[{"role":"user","content":"' % (n, n) + b"x" * 2000
                sock.sendall(b"POST /profiles/pilot/ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + TOKEN.encode()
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
        self.assertEqual(self.gateway.calls, [])

    def test_an_under_limit_trickle_meets_the_overall_deadline(self):
        import socket as socket_module
        import time as time_module
        import bridge as bridge_module
        self.addCleanup(setattr, bridge_module, "BODY_READ_SECONDS", bridge_module.BODY_READ_SECONDS)
        bridge_module.BODY_READ_SECONDS = 1.5
        start = time_module.monotonic()
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=20)
        sock.sendall(b"POST /profiles/pilot/ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + TOKEN.encode()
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
        self.assertEqual(self.gateway.calls, [])

    # ---- round 7: a size-scaled deadline, a drain that stops on a stall, chunked uploads off rfile ----------
    def r7_set(self, **values):
        import bridge as mod
        for name, value in values.items():
            self.addCleanup(setattr, mod, name, getattr(mod, name))
            setattr(mod, name, value)

    def r7_send(self, head, keep_sending=b"", seconds=15):
        """Send `head`, then (if given) one `keep_sending` per 0.2 s, reading the answer until it is complete."""
        import socket as socket_module
        import time as time_module
        start = time_module.monotonic()
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=20)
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
        return (b"POST /profiles/pilot/ag-ui HTTP/1.1\r\nHost: x\r\nAuthorization: " + b"Bearer " + TOKEN.encode()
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
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=20)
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
        self.assertIn("chunked hello", str(self.gateway.calls))

    def test_a_stalled_over_limit_upload_is_answered_without_waiting_out_the_drain(self):
        # Drain allowed 30 s; the sender stops after 2 KB of a declared 50 MB: answered once 0.5 s pass with nothing.
        self.r7_set(MAX_BODY=1000, DRAIN_SECONDS=30.0, STALL_SECONDS=0.5)
        head = b'{"threadId":"t-stall","runId":"r-stall","messages":[{"role":"user","content":"' + b"x" * 2000
        answer, took = self.r7_send(self.r7_head(b"Content-Length: 50000000\r\n") + head)
        self.assertIn(b"too many files", answer)
        self.assertLess(took, 8, "the drain stopped on the stall, not at its 30 s deadline")
        self.assertEqual(self.gateway.calls, [])

    def test_a_chunked_upload_sent_in_pieces_is_read_whole(self):
        import json as json_module
        import socket as socket_module
        import time as time_module
        body = json_module.dumps({"threadId": "t-chunked", "runId": "r-chunked",
                                  "messages": [{"id": "m1", "role": "user", "content": "chunked hello"}]}).encode()
        first, second = body[:20], body[20:]
        framed = (b"%x\r\n" % len(first) + first + b"\r\n" + b"%x\r\n" % len(second) + second + b"\r\n0\r\n\r\n")
        sock = socket_module.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=20)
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
        self.assertIn("chunked hello", str(self.gateway.calls))

    def test_a_chunked_trickle_meets_the_deadline(self):
        # Before, a chunked upload had no overall deadline (30 s per rfile read). Now: the same rule as Content-Length.
        self.r7_set(BODY_READ_SECONDS=1.0)
        answer, took = self.r7_send(self.r7_head(b"Transfer-Encoding: chunked\r\n") + b"1000\r\n{", keep_sending=b" ")
        self.assertIn(b" 400 ", answer.split(b"\r\n", 1)[0] + b" ")
        self.assertLess(took, 5)
        self.assertEqual(self.gateway.calls, [])

    def test_the_companions_run_headers_come_first(self):
        status, data = self.big_body_over_64k(with_headers=True)
        events = HermesBridgeTests.events(data)
        self.assertEqual(events[0], {"type": "RUN_STARTED", "threadId": "t-header", "runId": "r-header"})

if __name__ == "__main__":
    unittest.main()
