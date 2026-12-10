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
        self.assertEqual(keys[h(WEB)], ("openwebui", frozenset({"lbai/*", "3WM/w1:p2"}), frozenset()))
        self.assertEqual(keys[h(OTHER)], ("monitor", frozenset({"discovery"}), frozenset()))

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
        client, scope = k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", "DISC")
        self.assertEqual(client, "openwebui")
        self.assertEqual(scope, frozenset({("lbai", "*"), ("3WM", "w1:p2")}))
        self.assertTrue(client_keys.route_in_scope(scope, "lbai", "w9:p9"))   # any pane in lbai, new ones too
        self.assertTrue(client_keys.route_in_scope(scope, "3WM", "w1:p2"))
        self.assertFalse(client_keys.route_in_scope(scope, "3WM", "w1:p3"))
        self.assertFalse(client_keys.route_in_scope(scope, "careintel", "w1:p1"))
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "GET", "/agents", "ALL", "DISC"), ("monitor", "DISC"))
        # A gateway line without a discovery credential: a discovery-only key grants nothing.
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "GET", "/agents", "ALL", None), ("monitor", None))
        self.assertEqual(k.herdr_access("Bearer " + "X" * 43, "GET", "/agents", "ALL", "DISC"), (None, None))
        self.assertEqual(k.herdr_access(WEB, "GET", "/agents", "ALL", "DISC"), (None, None))                   # no "Bearer "
        self.assertEqual(k.herdr_access("Bearer " + h(WEB), "GET", "/agents", "ALL", "DISC"), (None, None))    # hash is not the key

    def test_star_is_whole_gateway(self):
        self.write(f"openwebui * {h(WEB)}\n")
        self.assertEqual(self.keys().herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None), ("openwebui", "ALL"))

    def test_hermes_access(self):
        self.write(f"openwebui atlas {h(WEB)}\nopenwebui ghost {h(WEB)}\nall * {h(OTHER)}\n")
        k = self.keys("hermes")
        self.assertEqual(k.hermes_access("Bearer " + WEB, "GET", "/agents", ("default", "atlas", "zeus")), ("openwebui", ("atlas",)))
        self.assertEqual(k.hermes_access("Bearer " + OTHER, "GET", "/agents", ("default", "atlas")), ("all", ("default", "atlas")))
        self.assertEqual(k.hermes_access("Bearer " + WEB, "GET", "/agents", ("zeus",)), ("openwebui", ()))  # only unserved profiles

    def test_revoke_and_add_without_restart(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None)[0], "openwebui")
        self.write(f"monitor lbai/* {h(OTHER)}\n")
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None), (None, None))
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "GET", "/agents", "ALL", None)[0], "monitor")

    def test_fail_closed_when_file_breaks_or_goes(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        self.write("this is not valid\n")
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None), (None, None))
        self.assertTrue(any("disabled" in m for m in self.logs))
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None)[0], "openwebui")
        self.write(f"openwebui lbai/* {h(WEB)}\n", mode=0o622)   # group/other-writable
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None), (None, None))
        self.path.unlink()
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None), (None, None))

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

    def test_client_keys_list_and_prompt_only(self):
        self.write(f"openwebui * {h(WEB)}\nops lbai/w1:p4 {h(OTHER)} model\n")
        k = self.keys()
        route = "/sessions/lbai/agents/w1:p4"
        ok = lambda token, method, path: k.herdr_access("Bearer " + token, method, path, "ALL", "DISC")
        for method, path in (("GET", "/agents"), ("GET", "/attention"), ("GET", "/requests/" + "a" * 64),
                             ("POST", route + "/ag-ui"), ("POST", route + "/ag-ui/")):
            with self.subTest(method=method, path=path):
                self.assertEqual(ok(WEB, method, path), ("openwebui", "ALL"))
        # Not without the model permission, not the legacy single-agent routes, not anything unknown.
        for method, path in (("GET", route + "/model"), ("PUT", route + "/model"), ("POST", route + "/model"), ("GET", "/agent"),
                             ("POST", "/ag-ui"), ("GET", "/requests/x"), ("DELETE", "/agents"),
                             ("POST", "/agents"), ("GET", "/anything-new")):
            with self.subTest(method=method, path=path):
                self.assertEqual(ok(WEB, method, path), ("openwebui", None))
        # A line that grants model may read and switch that agent's model.
        self.assertEqual(ok(OTHER, "GET", route + "/model"), ("ops", frozenset({("lbai", "w1:p4")})))
        self.assertEqual(ok(OTHER, "PUT", route + "/model"), ("ops", frozenset({("lbai", "w1:p4")})))
        self.assertEqual(ok(OTHER, "POST", "/ag-ui"), ("ops", None))

    def test_hermes_list_and_prompt_only(self):
        self.write(f"openwebui atlas {h(WEB)}\n")
        k = self.keys("hermes")
        served = ("default", "atlas")
        self.assertEqual(k.hermes_access("Bearer " + WEB, "POST", "/profiles/atlas/ag-ui", served), ("openwebui", ("atlas",)))
        self.assertEqual(k.hermes_access("Bearer " + WEB, "GET", "/requests/" + "b" * 64, served), ("openwebui", ("atlas",)))
        for method, path in (("GET", "/profiles/atlas/ag-ui"), ("POST", "/agents"), ("GET", "/health-admin")):
            with self.subTest(method=method, path=path):
                self.assertEqual(k.hermes_access("Bearer " + WEB, method, path, served), ("openwebui", ()))

    def test_model_permission_parsing(self):
        keys = client_keys.parse(f"ops lbai/w1:p4 {h(WEB)} model\nops lbai/* {h(WEB)}\n", "herdr")
        self.assertEqual(keys[h(WEB)][2], frozenset({"model"}))
        for text, kind in ((f"ops lbai/* {h(WEB)} admin", "herdr"), (f"ops atlas {h(WEB)} model", "hermes"),
                           (f"ops lbai/* {h(WEB)} model extra", "herdr")):
            with self.subTest(text=text), self.assertRaises(ValueError):
                client_keys.parse(text, kind)

    def test_ownership_checked_on_every_reload(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None)[1], frozenset({("lbai", "*")}))
        # The directory becomes writable by others: refused at the next request, until fixed.
        os.chmod(self.path.parent, 0o777)
        self.addCleanup(os.chmod, self.path.parent, 0o700)
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None), (None, None))
        self.assertTrue(any("directory" in m for m in self.logs))
        os.chmod(self.path.parent, 0o700)
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None)[0], "openwebui")
        # Swapped for a symlink (even to a good file): refused.
        real = Path(self.tmp.name) / "real.sha256"
        real.write_text(f"openwebui lbai/* {h(WEB)}\n"); os.chmod(real, 0o600)
        self.path.unlink(); self.path.symlink_to(real)
        self.assertEqual(k.herdr_access("Bearer " + WEB, "GET", "/agents", "ALL", None), (None, None))
        self.assertTrue(any("symlink" in m for m in self.logs))

    def test_from_env_is_off_unless_set(self):
        old = os.environ.pop(client_keys.ENV_VAR, None)
        self.addCleanup(lambda: old is None or os.environ.__setitem__(client_keys.ENV_VAR, old))
        self.assertIsNone(client_keys.from_env("herdr"))


if __name__ == "__main__":
    unittest.main()
