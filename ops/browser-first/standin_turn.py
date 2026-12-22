"""One patched Hermes adapter, end to end, with a stand-in Hermes and a stand-in OpenBot (nothing real touched).

Usage: python3 standin_turn.py <adapter dir>      prints one JSON object with what happened

The stand-in Hermes plays an agent: it reads the prompt it was given, runs the command lines the prompt names
(real subprocesses), and answers. The stand-in OpenBot serves the browser route and the 1.0.x file route, and
checks the run and the credential as OpenBot does.
"""
import asyncio
import base64
import contextlib
import http.client
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

TOKEN = "Z" * 48
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
GROUP = "You are Ada, one of several Bots in this group conversation with Bo. Answer only your own part.\n\nHi"


def signed(**run) -> str:
    return base64.urlsafe_b64encode(json.dumps(run).encode()).decode().rstrip("=") + ".c2ln"


RUN = signed(botId="agent_a", depth=0, initiator={"kind": "person"})


def serve(handler) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class OpenBot(BaseHTTPRequestHandler):
    calls: list = []
    refuse = False

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        browser = self.path.endswith("/browser")
        self.calls.append({"route": self.path.rsplit("/", 1)[-1], "action": body.get("action"),
                           "agent": self.headers.get("User-Agent"), "run_ok": body.get("run") == RUN,
                           "credential_ok": self.headers.get("x-agent-fabric-credential") == "Bearer " + TOKEN})
        if not self.calls[-1]["run_ok"] or not self.calls[-1]["credential_ok"]:
            status, answer = 401, {"error": "Not authorised."}
        elif browser and OpenBot.refuse:
            status, answer = 403, {"error": "Browser access is limited to your own one-to-one chat with this Bot."}
        elif browser and body["action"] == "screenshot":
            status, answer = 200, {"image": base64.b64encode(PNG).decode(), "url": "https://example.com/"}
        elif browser:
            status, answer = 200, {"title": "Example", "url": "https://example.com/", "text": "Hello from the page"}
        else:
            status, answer = 200, {"id": "00000000-0000-0000-0000-000000000000", "mimeType": "image/png"}
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class Hermes:
    """The connector the adapter talks to: one profile gateway whose agent does what the prompt says."""

    def __init__(self, home: Path):
        self.home, self.prompts, self.ran, self.turn_files, self.sessions = home, [], [], [], 0

    def discover(self, name):
        return SimpleNamespace(state="ready", reason_code=None, endpoint=SimpleNamespace(
            profile_id=str(self.home / name), instance_id="run-1", control_home=None))

    def profile_home(self, name):
        (self.home / name).mkdir(parents=True, exist_ok=True)
        return self.home / name

    def image_cache(self, name=None):
        return self.home

    @contextlib.asynccontextmanager
    async def _connect(self):
        yield Client(self)

    def connect(self, endpoint):
        return self._connect()

    def agent(self, prompt: str) -> None:
        commands = [c for c in re.findall(r"`(python3 [^`]*openbot_browser_cli\.py [^`]*)`", prompt)]
        for command in commands:
            argv = shlex.split(command.replace("<url>", "https://example.com/"))
            turn = Path(argv[2])
            if turn not in self.turn_files:
                self.turn_files.append(turn)
                self.on_disk = turn.read_text()
                self.mode = oct(turn.stat().st_mode & 0o777)
            done = subprocess.run([sys.executable, *argv[1:]], capture_output=True, text=True, timeout=60)
            self.ran.append({"action": argv[3], "exit": done.returncode, "out": done.stdout + done.stderr})


class Client:
    def __init__(self, hermes):
        self.hermes, self.events = hermes, asyncio.Queue()

    async def rpc(self, method, **params):
        if method == "profiles.list":
            return {"install_id": "i", "profiles": [{"name": "pilot", "display_name": "Pilot"}]}
        if method == "runtime.describe":
            return {"session_create": {"parameters": ["model", "follow_profile_config", "request_id", "client"]}}
        if method == "session.create":
            launch = {"source": params.get("source"),
                      "launch_request": {k: v for k, v in params.items() if k != "request_id"}}
            self.hermes.sessions += 1
            sid = f"S{self.hermes.sessions}"
            return {"stored_session_id": sid, "session_id": "live-" + sid, "info": launch}
        if method == "session.resume":
            return {"stored_session_id": params["session_id"], "subscription_id": "sub"}
        if method == "prompt.submit":
            self.hermes.prompts.append(params["text"])
            await asyncio.to_thread(self.hermes.agent, params["text"])
            await self.events.put({"method": "event", "params": {
                "session_id": params["session_id"], "type": "message.complete", "admission_id": "A1",
                "payload": {"text": "Done.", "status": "complete"}}})
            return {"admission_id": "A1"}
        return {"status": "ok"}


def main() -> None:
    adapter = Path(sys.argv[1]).resolve()
    out: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        openbot = serve(OpenBot)
        base = f"http://127.0.0.1:{openbot.server_port}/api/agent-fabric"
        os.environ.update(OPENBOT_BROWSER_CALLBACK_URL=base + "/browser", AGENT_FILES_INCLUDE_IMAGES="1",
                          OPENBOT_BROWSER_OFF_BOTS="agent_off")
        sys.path.insert(0, str(adapter))
        import hermes_bridge
        hermes = Hermes(Path(tmp) / "profiles")
        config = {"token": TOKEN, "profiles": ("pilot", "other"), "timeout": 60, "approval_wait": 0,
                  "allow_native": False, "files_url": base + "/attachments", "browser_profiles": frozenset({"pilot"})}
        handler = type("H", (hermes_bridge.HermesHandler,), {
            "config": config, "connector": hermes, "ledger": hermes_bridge.HermesLedger(str(Path(tmp) / "l.sqlite3"))})
        server = serve(handler)

        def ask(path, body, token=TOKEN):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=60)
            conn.request("POST", path, json.dumps(body), {"Authorization": f"Bearer {token}",
                                                          "Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, response.read().decode()

        def turn(name, thread, run=RUN, text="Look at the example page", message_id="m1", **extra):
            hermes.prompts, hermes.ran, hermes.turn_files, OpenBot.calls[:] = [], [], [], []
            status, stream = ask(f"/profiles/{name}/ag-ui", {
                "threadId": thread, "runId": "r-" + thread, "forwardedProps": {"openbotRun": run} if run else {},
                "messages": [{"id": message_id, "role": "user", "content": text}], **extra})
            events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
            return {"status": status, "answered": len(hermes.prompts), "hint": bool(hermes.prompts) and "OpenBot browser" in hermes.prompts[0],
                    "ran": hermes.ran, "calls": list(OpenBot.calls), "types": [e["type"] for e in events],
                    "reply": "".join(e.get("delta", "") for e in events if e["type"] == "TEXT_MESSAGE_CONTENT"),
                    "sent": [json.loads(e["delta"])["name"] for e in events if e["type"] == "TOOL_CALL_ARGS"],
                    "stream_leaks": TOKEN in stream or RUN in stream,
                    "prompt_leaks": any(TOKEN in p or RUN in p for p in hermes.prompts)}

        journal = io.StringIO()
        with contextlib.redirect_stderr(journal):
            out["person"] = turn("pilot", "t1")
            out["person"]["prompt"] = hermes.prompts[0]
            out["person"]["on_disk"], out["person"]["mode"] = hermes.on_disk, hermes.mode
            out["person"]["turn_file_left"] = hermes.turn_files[0].exists()
            out["person"]["turns_left"] = len(hermes_bridge.herdr_browser._TURNS)
            key = json.loads(hermes.on_disk)["endpoint"].rsplit("/", 1)[-1]
            out["after"] = ask(f"/openbot-browser/{key}", {"action": "read"})
            out["unknown_key"] = ask("/openbot-browser/" + "A" * 43, {"action": "read"})
            out["send_file"] = turn("pilot", "t2", tools=[{"name": "send_file", "description": "Send a file",
                                                           "parameters": {"type": "object"}}])
            out["group"] = turn("pilot", "t3", text=GROUP)
            out["group_id"] = turn("pilot", "t4", message_id="group-user:1:agent_a")
            out["not_listed"] = turn("other", "t5")
            out["no_run"] = turn("pilot", "t6", run=None)
            out["off_bot"] = turn("pilot", "t7", run=signed(botId="agent_off", initiator={"kind": "person"}))
            out["routine"] = turn("pilot", "t8", run=signed(botId="agent_a", initiator={"kind": "routine"}))
            OpenBot.refuse = True
            out["refused"] = turn("pilot", "t9")
        log = journal.getvalue()
        out["journal"] = {"key": key in log, "credential": TOKEN in log, "run": RUN in log,
                          "browser_lines": log.count("/openbot-browser/...")}
        server.shutdown()
        openbot.shutdown()
    print(json.dumps(out))


if __name__ == "__main__":
    main()
