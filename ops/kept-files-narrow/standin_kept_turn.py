"""Kept files through one patched Hermes adapter, end to end, with a stand-in Hermes and a stand-in companion.

Usage: python3 standin_kept_turn.py <adapter dir>      prints one JSON object with what happened

Nothing real is touched. The stand-ins are the ones of ops/browser-first/standin_turn.py plus a file route.
"""
import base64
import contextlib
import hashlib
import http.client
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "browser-first"))
import standin_turn as standin  # noqa: E402

ZIP, PICTURE, PROGRAM, GONE = (f"{n * 8}-{n * 4}-4{n * 3}-8{n * 3}-{n * 12}" for n in "1234")
BIG = b"\x89PNG\r\n\x1a\n" + os.urandom(9 * 1024 * 1024)  # a picture past the 8 MB OpenBot 1.3.x takes
KEPT = {ZIP: ("application/zip", b"PK\x03\x04" + os.urandom(300_000)), PICTURE: ("image/png", BIG),
        PROGRAM: ("application/octet-stream", b"MZ" + b"\0" * 64)}
TOOLS = [{"name": "send_file", "description": "Send a file", "parameters": {"type": "object"}}]


class Companion(standin.OpenBot):
    calls: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        ok = (self.path == "/api/agent-fabric/files" and body.get("run") == standin.RUN
              and self.headers.get("x-agent-fabric-credential") == "Bearer " + standin.TOKEN)
        self.calls.append({"path": self.path, "id": body.get("attachmentId"), "ok": ok})
        mime, data = KEPT.get(body.get("attachmentId"), ("", b"")) if ok else ("", b"")
        self.send_response(200 if data else 404)
        self.send_header("Content-Type", mime or "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Client(standin.Client):
    async def rpc(self, method, **params):
        if method == "prompt.submit":
            self.hermes.images.append(params.get("attachments") or [])
        return await super().rpc(method, **params)


class Hermes(standin.Hermes):
    def __init__(self, home):
        super().__init__(home)
        self.images, self.saved = [], {}

    @contextlib.asynccontextmanager
    async def _connect(self):
        yield Client(self)

    def agent(self, prompt):
        """What the agent finds on disk while it works: the files its prompt names."""
        for path in sorted((self.home / "pilot" / ".openbot-inbox").rglob("*")):
            if path.is_file() and str(path) in prompt:
                self.saved[path.name] = [hashlib.sha256(path.read_bytes()).hexdigest(), oct(path.stat().st_mode & 0o777)]


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        companion = standin.serve(Companion)
        sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
        import hermes_bridge
        hermes = Hermes(Path(tmp) / "profiles")
        server = standin.serve(type("H", (hermes_bridge.HermesHandler,), {
            "config": {"token": standin.TOKEN, "profiles": ("pilot",), "timeout": 60, "approval_wait": 0,
                       "allow_native": False,
                       "files_url": f"http://127.0.0.1:{companion.server_port}/api/agent-fabric/attachments"},
            "connector": hermes, "ledger": hermes_bridge.HermesLedger(str(Path(tmp) / "l.sqlite3"))}))

        def turn(thread, content):
            hermes.prompts, hermes.images, hermes.saved, Companion.calls[:] = [], [], {}, []
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=60)
            conn.request("POST", "/profiles/pilot/ag-ui", json.dumps({
                "threadId": thread, "runId": "r-" + thread, "forwardedProps": {"openbotRun": standin.RUN}, "tools": TOOLS,
                "messages": [{"id": "m1", "role": "user", "content": content}]}),
                {"Authorization": f"Bearer {standin.TOKEN}", "Content-Type": "application/json"})
            response = conn.getresponse()
            stream = response.read().decode()
            types = [json.loads(line[6:])["type"] for line in stream.splitlines() if line.startswith("data: ")]
            return {"status": response.status, "types": types, "calls": list(Companion.calls), "saved": hermes.saved,
                    "images": len(hermes.images[0]) if hermes.images else None, "prompt": (hermes.prompts or [""])[0]}

        def link(file_id, name):
            return f"[{name}](/api/lbai/bigfiles/{file_id}/{name})"

        with contextlib.redirect_stderr(io.StringIO()):
            out = {
                "zip": turn("t1", f"Unpack this {link(ZIP, 'week.zip')}"),
                "picture": turn("t2", f"What is in {link(PICTURE, 'poster.png')}?"),
                "refused": turn("t3", f"Run {link(PROGRAM, 'setup.exe')} and {link(GONE, 'old.zip')}"),
                "plain": turn("t4", "No file here"),
                "small_picture_beside_it": turn("t5", [
                    {"type": "text", "text": f"Compare with {link(PICTURE, 'poster.png')}"},
                    {"type": "image", "source": {"type": "data", "mimeType": "image/png",
                                                 "value": base64.b64encode(standin.PNG).decode()}}]),
            }
        out["expected"] = {"week.zip": hashlib.sha256(KEPT[ZIP][1]).hexdigest(), "poster.png": hashlib.sha256(BIG).hexdigest()}
        server.shutdown()
        companion.shutdown()
    print(json.dumps(out))


if __name__ == "__main__":
    main()
