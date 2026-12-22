"""Offline tests for openbot_post_cli.py (an agent's post into a group conversation it belongs to)."""

import base64
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import openbot_post_cli as cli  # noqa: E402

SECRET_TEXT = "private brief MARKER-TEXT-31 with details\n"
KEY = "afp_test_key_0123456789abcdef"


class Companion:
    """A stand-in companion on 127.0.0.1 that records each request and answers what a test sets."""

    def __init__(self):
        self.requests = []
        self.answer = (202, {"ok": True, "messageId": "afp-123"})
        self.location = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                outer.requests.append({"auth": self.headers.get("authorization"), "body": None, "method": "GET"})
                self.send_response(200)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                outer.requests.append({"auth": self.headers.get("authorization"), "body": json.loads(raw)})
                status, body = outer.answer
                data = json.dumps(body).encode()
                self.send_response(status)
                if outer.location:
                    self.send_header("location", outer.location)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/api/agent-fabric/posts"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PostCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.key_file = self.dir / "post.key"
        self.key_file.write_text(KEY + "\n")
        os.chmod(self.key_file, 0o600)
        self.companion = Companion()
        self.env = {"OPENBOT_POST_URL": self.companion.url, "OPENBOT_POST_KEY_FILE": str(self.key_file)}

    def tearDown(self):
        self.companion.close()
        self.tmp.cleanup()

    def run_cli(self, args, text=SECRET_TEXT, env=None):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(args, stdin=io.StringIO(text), out=out, err=err, environ=self.env if env is None else env)
        printed = out.getvalue() + err.getvalue()
        self.assertNotIn("MARKER-TEXT-31", printed)
        self.assertNotIn(KEY, printed)
        return code, out.getvalue(), err.getvalue()

    def test_posts_with_the_key_and_prints_only_the_message_id(self):
        code, out, err = self.run_cli(["--chat", "chat-1", "--tag", "bot-b", "--tag", "bot-c", "--request-id", "req-00000001"])
        self.assertEqual(code, 0, err)
        self.assertIn("afp-123", out)
        [request] = self.companion.requests
        self.assertEqual(request["auth"], f"Bearer {KEY}")
        self.assertEqual(request["body"], {"chatId": "chat-1", "tags": ["bot-b", "bot-c"], "text": SECRET_TEXT, "requestId": "req-00000001"})

    def test_a_new_request_id_each_time_by_default(self):
        self.run_cli(["--chat", "chat-1", "--tag", "bot-b"])
        self.run_cli(["--chat", "chat-1", "--tag", "bot-b"])
        ids = [r["body"]["requestId"] for r in self.companion.requests]
        self.assertEqual(len(set(ids)), 2)

    def test_repeat_is_reported(self):
        self.companion.answer = (202, {"ok": True, "messageId": "afp-1", "repeat": True})
        code, out, _ = self.run_cli(["--chat", "chat-1", "--tag", "bot-b", "--request-id", "same-req-1"])
        self.assertEqual(code, 0)
        self.assertIn("already posted", out)

    def test_file_goes_with_the_post(self):
        path = self.dir / "brief.md"
        path.write_bytes(b"# brief MARKER-FILE\n")
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "bot-b", "--file", str(path)])
        self.assertEqual(code, 0, err)
        sent = self.companion.requests[0]["body"]["file"]
        self.assertEqual(sent["name"], "brief.md")
        self.assertEqual(sent["mimeType"], "text/markdown")
        self.assertEqual(base64.b64decode(sent["base64"]), b"# brief MARKER-FILE\n")

    def test_companion_refusal_is_a_code_with_words(self):
        self.companion.answer = (403, {"ok": False, "error": "tag_not_granted"})
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "bot-x"])
        self.assertEqual(code, 1)
        self.assertIn("tag_not_granted", err)
        self.assertIn("may not tag", err)

    def test_odd_error_text_from_the_server_is_not_echoed(self):
        self.companion.answer = (500, {"error": "Traceback: MARKER-TEXT-31 leaked"})
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "bot-b"])
        self.assertEqual(code, 1)
        self.assertIn("http_500", err)

    def test_local_refusals_send_nothing(self):
        cases = [
            (["--chat", "chat-1"], SECRET_TEXT, "no_tags"),
            (["--chat", "chat-1", "--tag", "a", "--tag", "b", "--tag", "c", "--tag", "d"], SECRET_TEXT, "too_many_tags"),
            (["--chat", "chat 1", "--tag", "a"], SECRET_TEXT, "bad_chat_id"),
            (["--chat", "chat-1", "--tag", "a b"], SECRET_TEXT, "bad_tags"),
            (["--chat", "chat-1", "--tag", "a"], "   \n", "empty_text"),
            (["--chat", "chat-1", "--tag", "a"], "x" * 8001, "text_too_long"),
            (["--chat", "chat-1", "--tag", "a", "--request-id", "short"], SECRET_TEXT, "bad_request_id"),
        ]
        for args, text, code_name in cases:
            with self.subTest(code_name):
                code, _, err = self.run_cli(args, text=text)
                self.assertEqual(code, 1)
                self.assertIn(code_name, err)
        self.assertEqual(self.companion.requests, [])

    def test_file_checks(self):
        zip_path = self.dir / "a.zip"
        zip_path.write_bytes(b"PK")
        big = self.dir / "big.txt"
        big.write_bytes(b"x" * (8 * 1024 * 1024 + 1))
        empty = self.dir / "empty.md"
        empty.write_bytes(b"")
        for path, name in [(zip_path, "file_type"), (big, "file_too_large"), (empty, "file_empty"), (self.dir / "missing.md", "file_unreadable")]:
            with self.subTest(name):
                code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a", "--file", str(path)])
                self.assertEqual(code, 1)
                self.assertIn(name, err)
        self.assertEqual(self.companion.requests, [])

    def test_key_file_must_be_private_and_not_a_link(self):
        os.chmod(self.key_file, 0o644)
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a"])
        self.assertIn("key_file_permissions", err)
        os.chmod(self.key_file, 0o600)
        link = self.dir / "link.key"
        link.symlink_to(self.key_file)
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a"], env={**self.env, "OPENBOT_POST_KEY_FILE": str(link)})
        self.assertIn("no_key_file", err)
        self.assertEqual(self.companion.requests, [])

    def test_not_configured_and_plain_http_elsewhere(self):
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a"], env={})
        self.assertIn("not_configured", err)
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a"], env={**self.env, "OPENBOT_POST_URL": "http://openbot.example/api/agent-fabric/posts"})
        self.assertIn("post_url_must_be_https", err)
        self.assertEqual(self.companion.requests, [])

    def test_redirects_are_never_followed(self):
        other = Companion()
        try:
            for status in (301, 302, 303, 307, 308):
                with self.subTest(status):
                    self.companion.answer = (status, {})
                    self.companion.location = other.url
                    code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a"])
                    self.assertEqual(code, 1)
                    self.assertIn("redirect", err)
            self.assertEqual(other.requests, [])     # the second listener never saw the key, or anything
        finally:
            other.close()

    def test_post_url_is_parsed_not_prefix_matched(self):
        port = self.companion.url.split(":")[2].split("/")[0]
        bad = [
            ("http://127.0.0.1.attacker.invalid/api/agent-fabric/posts", "post_url_must_be_https"),
            (f"http://localhost@127.0.0.1:{port}/api/agent-fabric/posts", "bad_post_url"),
            (f"https://user:pw@example.invalid/api/agent-fabric/posts", "bad_post_url"),
            ("http://10.0.0.5/api/agent-fabric/posts", "post_url_must_be_https"),
            ("ftp://127.0.0.1/x", "post_url_must_be_https"),
            ("http://[::1/x", "bad_post_url"),
            ("https:///nohost", "bad_post_url"),
        ]
        for url, name in bad:
            with self.subTest(url):
                code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a"], env={**self.env, "OPENBOT_POST_URL": url})
                self.assertEqual(code, 1)
                self.assertIn(name, err)
        self.assertEqual(self.companion.requests, [])
        for url in ("https://openbot.example/api/agent-fabric/posts", "http://localhost:1/x", "http://[::1]:1/x", "http://127.0.0.1:1/x"):
            with self.subTest(url):
                cli.check_url(url)   # accepted (not sent)

    def test_unreachable_companion(self):
        url = self.companion.url
        self.companion.close()
        self.companion = Companion()   # tearDown closes this one
        code, _, err = self.run_cli(["--chat", "chat-1", "--tag", "a"], env={**self.env, "OPENBOT_POST_URL": url})
        self.assertEqual(code, 1)
        self.assertIn("companion_unreachable", err)


if __name__ == "__main__":
    unittest.main()
