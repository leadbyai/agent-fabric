"""Files the companion keeps for a person (kept_files.py): links, route, fetch, limits."""
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import kept_files  # noqa: E402

ID1 = "11111111-1111-4111-8111-111111111111"
ID2 = "22222222-2222-4222-8222-222222222222"
FILES = "http://companion:3300/api/agent-fabric/files"


class Answer:
    def __init__(self, data: bytes, mime="application/zip", length=True):
        self._data = io.BytesIO(data)
        self.headers = {"content-type": mime, **({"content-length": str(len(data))} if length else {})}

    def read(self, n=-1):
        return self._data.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_for(store, seen):
    def opener(request, timeout=None):
        body = json.loads(request.data)
        seen.append((request.full_url, request.headers.get("X-agent-fabric-credential"), body))
        item = store.get(body["attachmentId"])
        if item is None:
            raise urllib.error.HTTPError(request.full_url, 404, "not found", {}, None)
        if isinstance(item, Exception):
            raise item
        return item
    return opener


class Links(unittest.TestCase):
    def test_links_from_text_each_once_at_most_four(self):
        text = (f"see [plans.zip (1 MB)](/api/lbai/bigfiles/{ID1}/plans%20v2.zip) and again "
                f"/api/lbai/bigfiles/{ID1}/plans%20v2.zip and [s](/api/lbai/bigfiles/{ID2}/song.mp3)")
        self.assertEqual(kept_files.links(text), [(ID1, "plans v2.zip"), (ID2, "song.mp3")])
        many = " ".join(f"/api/lbai/bigfiles/{i:08x}-0000-4000-8000-000000000000/a.zip" for i in range(9))
        self.assertEqual(len(kept_files.links(many)), kept_files.MAX_FILES)

    def test_names_are_the_last_part_only(self):
        self.assertEqual(kept_files.links(f"/api/lbai/bigfiles/{ID1}/..%2F..%2Fetc%2Fpasswd"), [(ID1, "passwd")])

    def test_other_links_are_not_kept_files(self):
        for t in ("/api/attachments/" + ID1, f"/api/lbai/bigfiles/not-a-uuid/a.zip", "https://x.example/a.zip", ""):
            self.assertEqual(kept_files.links(t), [])


class Route(unittest.TestCase):
    def test_explicit_route_and_siblings(self):
        with mock.patch.dict(os.environ, {"OPENBOT_KEPT_FILES_URL": FILES}):
            self.assertEqual(kept_files.files_route(None), FILES)
        with mock.patch.dict(os.environ, {"OPENBOT_KEPT_FILES_URL": "http://x.example.com/api/agent-fabric/files"}):
            self.assertIsNone(kept_files.files_route(None))  # plain http to a public name: no
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(kept_files.files_route("http://companion:3300/api/agent-fabric/browser"), FILES)
            self.assertEqual(kept_files.files_route(None, "http://10.0.0.5:3300/api/agent-fabric/attachments"),
                             "http://10.0.0.5:3300/api/agent-fabric/files")
            self.assertEqual(kept_files.files_route("https://bot.example.com/api/agent-fabric/browser"),
                             "https://bot.example.com/api/agent-fabric/files")
            self.assertIsNone(kept_files.files_route(None, None))
            self.assertIsNone(kept_files.files_route("http://user:pw@companion:3300/api/agent-fabric/browser"))
            self.assertIsNone(kept_files.files_route("http://companion:3300/other"))


class Fetch(unittest.TestCase):
    PROPS = {"openbotRun": "signed.run"}

    def test_fetches_with_the_run_and_credential(self):
        seen = []
        files, notes = kept_files.fetch_linked(
            f"[a](/api/lbai/bigfiles/{ID1}/a.zip)", self.PROPS, "Bearer gw", FILES,
            opener=opener_for({ID1: Answer(b"PK\x03\x04")}, seen))
        self.assertEqual(files, [("a.zip", "application/zip", b"PK\x03\x04")])
        self.assertEqual(notes, [])
        self.assertEqual(seen, [(FILES, "Bearer gw", {"run": "signed.run", "attachmentId": ID1})])

    def test_another_conversations_file_is_a_note_not_a_file(self):
        files, notes = kept_files.fetch_linked(
            f"/api/lbai/bigfiles/{ID1}/a.zip", self.PROPS, "Bearer gw", FILES, opener=opener_for({}, []))
        self.assertEqual(files, [])
        self.assertEqual(notes, ["a.zip: not in this conversation"])
        self.assertIn("a.zip: not in this conversation", kept_files.note_text(notes))

    def test_nothing_without_route_run_or_credential(self):
        seen = []
        o = opener_for({ID1: Answer(b"x")}, seen)
        text = f"/api/lbai/bigfiles/{ID1}/a.zip"
        for args in ((text, {}, "Bearer gw", FILES), (text, self.PROPS, None, FILES), (text, self.PROPS, "Bearer gw", None),
                     ("no links here", self.PROPS, "Bearer gw", FILES)):
            self.assertEqual(kept_files.fetch_linked(*args, opener=o), ([], []))
        self.assertEqual(seen, [])

    def test_size_limits(self):
        big = Answer(b"x" * 10, length=False)
        with mock.patch.object(kept_files, "MAX_FILE_BYTES", 5):
            files, notes = kept_files.fetch_linked(f"/api/lbai/bigfiles/{ID1}/a.zip", self.PROPS, "Bearer gw", FILES,
                                                   opener=opener_for({ID1: big}, []))
        self.assertEqual(files, [])
        self.assertEqual(notes, ["a.zip: over 25 MB"])
        with mock.patch.object(kept_files, "MAX_TOTAL_BYTES", 5):
            files, notes = kept_files.fetch_linked(
                f"/api/lbai/bigfiles/{ID1}/a.zip /api/lbai/bigfiles/{ID2}/b.zip", self.PROPS, "Bearer gw", FILES,
                opener=opener_for({ID1: Answer(b"abc"), ID2: Answer(b"abc")}, []))
        self.assertEqual([f[0] for f in files], ["a.zip"])
        self.assertEqual(notes, ["b.zip: the turn's files would pass 32 MB"])

    def test_room_limits_how_many_are_fetched(self):
        seen = []
        kept_files.fetch_linked(f"/api/lbai/bigfiles/{ID1}/a.zip /api/lbai/bigfiles/{ID2}/b.zip", self.PROPS, "Bearer gw",
                                FILES, room=1, opener=opener_for({ID1: Answer(b"a"), ID2: Answer(b"b")}, seen))
        self.assertEqual(len(seen), 1)

    def test_unreachable_and_odd_types(self):
        files, notes = kept_files.fetch_linked(f"/api/lbai/bigfiles/{ID1}/a.zip", self.PROPS, "Bearer gw", FILES,
                                               opener=opener_for({ID1: urllib.error.URLError("down")}, []))
        self.assertEqual(notes, ["a.zip: could not reach the file store"])
        files, _ = kept_files.fetch_linked(f"/api/lbai/bigfiles/{ID1}/a.zip", self.PROPS, "Bearer gw", FILES,
                                           opener=opener_for({ID1: Answer(b"a", mime="text/html; x=<y>")}, []))
        self.assertEqual(files[0][1], "text/html")
        files, _ = kept_files.fetch_linked(f"/api/lbai/bigfiles/{ID1}/a.zip", self.PROPS, "Bearer gw", FILES,
                                           opener=opener_for({ID1: Answer(b"a", mime="bad type")}, []))
        self.assertEqual(files[0][1], "application/octet-stream")


if __name__ == "__main__":
    unittest.main()
