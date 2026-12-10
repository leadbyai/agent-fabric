"""Offline tests for client_keys.py (named, separately revocable keys for other apps)."""

import hashlib
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import client_keys  # noqa: E402


def h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


WEB = "W" * 43
OTHER = "O" * 43


class ParseTests(unittest.TestCase):
    def test_herdr_scopes(self):
        keys = client_keys.parse(
            f"# comment\nopenwebui lbai/* {h(WEB)}\nopenwebui 3WM/w1:p2 {h(WEB).upper()}  # same key, more scope\n"
            f"monitor discovery {h(OTHER)}\n", "herdr")
        self.assertEqual(keys[h(WEB)], ("openwebui", frozenset({"lbai/*", "3WM/w1:p2"})))
        self.assertEqual(keys[h(OTHER)], ("monitor", frozenset({"discovery"})))

    def test_hermes_scopes(self):
        keys = client_keys.parse(f"openwebui atlas {h(WEB)}\nopenwebui * {h(OTHER)}\n", "hermes")
        self.assertEqual(keys[h(WEB)][1], frozenset({"atlas"}))
        self.assertEqual(keys[h(OTHER)][1], frozenset({"*"}))

    def test_rejects_bad_lines(self):
        bad_herdr = [
            f"openwebui lbai {h(WEB)}",            # session without pane
            f"openwebui lbai/w1 {h(WEB)}",         # not a pane id
            f"openwebui atlas {h(WEB)}",           # a profile name is not a Herdr scope
            f"OpenWebUI lbai/* {h(WEB)}",          # client names are lowercase
            "openwebui lbai/* deadbeef",           # not a sha256
            f"openwebui lbai/* {h(WEB)} extra",
            f"a lbai/* {h(WEB)}\nb lbai/* {h(WEB)}",  # one key, two clients
        ]
        for text in bad_herdr:
            with self.subTest(text=text), self.assertRaises(ValueError):
                client_keys.parse(text, "herdr")
        # ("discovery" is a legal Hermes profile name, so it is not refused there.)
        for text in (f"openwebui lbai/* {h(WEB)}", f"openwebui Atlas {h(WEB)}"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                client_keys.parse(text, "hermes")


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "client-keys.sha256"
        self.logs = []

    def write(self, text, mode=0o600):
        self.path.write_text(text)
        os.chmod(self.path, mode)
        # Force a different mtime so the change is noticed even on coarse clocks.
        st = self.path.stat()
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000 + int(time.time_ns() % 1000)))

    def keys(self, kind="herdr", gateway=None):
        return client_keys.ClientKeys(self.path, kind, gateway, log=self.logs.append)

    def test_herdr_access(self):
        self.write(f"openwebui lbai/* {h(WEB)}\nopenwebui 3WM/w1:p2 {h(WEB)}\nmonitor discovery {h(OTHER)}\n")
        k = self.keys()
        client, scope = k.herdr_access("Bearer " + WEB, "ALL", "DISC")
        self.assertEqual(client, "openwebui")
        self.assertEqual(scope, frozenset({("lbai", "*"), ("3WM", "w1:p2")}))
        self.assertTrue(client_keys.route_in_scope(scope, "lbai", "w9:p9"))   # any pane in lbai, new ones too
        self.assertTrue(client_keys.route_in_scope(scope, "3WM", "w1:p2"))
        self.assertFalse(client_keys.route_in_scope(scope, "3WM", "w1:p3"))
        self.assertFalse(client_keys.route_in_scope(scope, "careintel", "w1:p1"))
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "ALL", "DISC"), ("monitor", "DISC"))
        # A gateway line without a discovery credential: a discovery-only key grants nothing.
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "ALL", None), (None, None))
        self.assertEqual(k.herdr_access("Bearer " + "X" * 43, "ALL", "DISC"), (None, None))
        self.assertEqual(k.herdr_access(WEB, "ALL", "DISC"), (None, None))                   # no "Bearer "
        self.assertEqual(k.herdr_access("Bearer " + h(WEB), "ALL", "DISC"), (None, None))    # hash is not the key

    def test_star_is_whole_gateway(self):
        self.write(f"openwebui * {h(WEB)}\n")
        self.assertEqual(self.keys().herdr_access("Bearer " + WEB, "ALL", None), ("openwebui", "ALL"))

    def test_hermes_access(self):
        self.write(f"openwebui atlas {h(WEB)}\nopenwebui ghost {h(WEB)}\nall * {h(OTHER)}\n")
        k = self.keys("hermes")
        self.assertEqual(k.hermes_access("Bearer " + WEB, ("default", "atlas", "zeus")), ("openwebui", ("atlas",)))
        self.assertEqual(k.hermes_access("Bearer " + OTHER, ("default", "atlas")), ("all", ("default", "atlas")))
        self.assertEqual(k.hermes_access("Bearer " + WEB, ("zeus",)), (None, ()))  # only unserved profiles

    def test_revoke_and_add_without_restart(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")
        self.write(f"monitor lbai/* {h(OTHER)}\n")
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "ALL", None)[0], "monitor")

    def test_fail_closed_when_file_breaks_or_goes(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        self.write("this is not valid\n")
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))
        self.assertTrue(any("disabled" in m for m in self.logs))
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")
        self.write(f"openwebui lbai/* {h(WEB)}\n", mode=0o622)   # group/other-writable
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))
        self.path.unlink()
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))

    def test_start_refuses_bad_file_and_gateway_key_reuse(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n", mode=0o666)
        with self.assertRaises(PermissionError):
            self.keys()
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        with self.assertRaises(ValueError):
            self.keys(gateway=client_keys.digests_of(tokens=[WEB]))
        with self.assertRaises(ValueError):
            self.keys(gateway=client_keys.digests_of(hashes=[h(WEB).upper()]))
        with self.assertRaises(FileNotFoundError):
            client_keys.ClientKeys(Path(self.tmp.name) / "missing", "herdr")

    def test_from_env_is_off_unless_set(self):
        old = os.environ.pop(client_keys.ENV_VAR, None)
        self.addCleanup(lambda: old is None or os.environ.__setitem__(client_keys.ENV_VAR, old))
        self.assertIsNone(client_keys.from_env("herdr"))


if __name__ == "__main__":
    unittest.main()
