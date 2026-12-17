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


def _key_base():
    """A folder chain the key-file checks accept: /tmp when it is root-owned and sticky (then each
    test's own 0700 folder below it), whatever TMPDIR is."""
    try:
        st = os.stat("/tmp")
        return "/tmp" if st.st_uid == 0 and st.st_mode & 0o1000 else None
    except OSError:
        return None


KEY_BASE = _key_base()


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
        self.tmp = tempfile.TemporaryDirectory(dir=KEY_BASE)
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "client-keys.sha256"
        self.logs = []

    def write(self, text, mode=0o600):
        self.path.write_text(text)
        os.chmod(self.path, mode)
        # Force a different mtime so the change is noticed even on coarse clocks.
        st = self.path.stat()
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000 + int(time.time_ns() % 1000)))

    def keys(self, kind="herdr", gateway=None, **kw):
        kw.setdefault("owners", {os.geteuid()})  # the test files are ours, not root's
        return client_keys.ClientKeys(self.path, kind, gateway, log=self.logs.append, **kw)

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
            client_keys.ClientKeys(Path(self.tmp.name) / "missing", "herdr", owners={os.geteuid()})

    # -- follow-ups after review (M3, M4, L1, L2, L3)

    def test_symlink_is_refused_even_after_start(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        evil = Path(self.tmp.name) / "evil"
        evil.write_text(f"openwebui * {h(OTHER)}\n")
        os.chmod(evil, 0o600)
        self.path.unlink()
        self.path.symlink_to(evil)
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "ALL", None), (None, None))
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))
        self.assertTrue(any("disabled" in m for m in self.logs))

    def test_owner_and_folder_checks(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        with self.assertRaises(PermissionError):
            self.keys(owners={os.geteuid() + 1})           # file and folder must have an allowed owner
        self.assertEqual(client_keys.default_owners("herdr"), frozenset({0}))
        self.assertEqual(client_keys.default_owners("hermes"), frozenset({0, os.geteuid()}))
        k = self.keys()
        os.chmod(self.tmp.name, 0o707)                      # folder becomes other-writable
        self.addCleanup(os.chmod, self.tmp.name, 0o700)
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))
        os.chmod(self.tmp.name, 0o700)
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")

    def test_not_a_regular_file_or_too_big(self):
        self.write("x" * (client_keys.MAX_FILE_BYTES + 1))
        with self.assertRaises(ValueError):
            self.keys()
        self.path.unlink()
        os.mkfifo(self.path, 0o600)
        with self.assertRaises(PermissionError):
            self.keys()

    def test_same_size_edit_keeping_mtime_is_noticed(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        st = self.path.stat()
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")
        with open(self.path, "r+") as f:                    # same size, then the old mtime put back
            f.write(f"openwebui lbai/* {h(OTHER)}\n")
        os.utime(self.path, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(self.path.stat().st_size, st.st_size)
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))
        self.assertEqual(k.herdr_access("Bearer " + OTHER, "ALL", None)[0], "openwebui")

    def test_empty_key_is_never_accepted(self):
        empty = hashlib.sha256(b"").hexdigest()
        with self.assertRaises(ValueError):
            client_keys.parse(f"openwebui lbai/* {empty}\n", "herdr")
        self.assertIsNone(client_keys.bearer_digest("Bearer "))
        self.assertIsNone(client_keys.bearer_digest("Bearer    "))

    def test_missing_or_bad_file_at_start_disables_client_keys_only(self):
        old = os.environ.get(client_keys.ENV_VAR)
        self.addCleanup(lambda: os.environ.__setitem__(client_keys.ENV_VAR, old) if old is not None
                        else os.environ.pop(client_keys.ENV_VAR, None))
        os.environ[client_keys.ENV_VAR] = str(self.path)    # not created yet
        k = client_keys.from_env("hermes", log=self.logs.append)
        self.assertIsNotNone(k)
        self.assertTrue(any("CLIENT KEYS DISABLED" in m for m in self.logs))
        self.assertEqual(k.hermes_access("Bearer " + WEB, ("atlas",)), (None, ()))
        self.write(f"openwebui atlas {h(WEB)}\n")          # fixed later: back without a restart
        self.assertEqual(k.hermes_access("Bearer " + WEB, ("atlas",)), ("openwebui", ("atlas",)))
        for bad in ("relative/path", "/etc/a b", "/etc/x;y", "/etc/../tmp/x"):
            os.environ[client_keys.ENV_VAR] = bad
            with self.subTest(path=bad), self.assertRaises(ValueError):
                client_keys.from_env("herdr")

    def test_model_switch_is_opt_in_per_key(self):
        self.write(f"openwebui lbai/* {h(WEB)}\nops 3WM/w1:p2 {h(OTHER)} model-switch\n")
        k = self.keys()
        self.assertEqual(k.herdr_grant("Bearer " + WEB, "ALL", None), ("openwebui", frozenset({("lbai", "*")}), False))
        self.assertEqual(k.herdr_grant("Bearer " + OTHER, "ALL", None), ("ops", frozenset({("3WM", "w1:p2")}), True))
        for bad in (f"ops lbai/* {h(WEB)} model", f"ops model-switch {h(WEB)}"):
            with self.subTest(text=bad), self.assertRaises(ValueError):
                client_keys.parse(bad, "hermes" if "lbai" not in bad else "herdr")

    def test_issue_helper(self):
        import io
        out, err = io.StringIO(), io.StringIO()
        self.assertEqual(client_keys.issue(["openwebui", "lbai/*", "3WM/w1:p2"], out, err), 0)
        key = err.getvalue().splitlines()[0].rsplit(" ", 1)[1]
        body = out.getvalue()                                  # stdout: the file lines and nothing else
        self.assertNotIn(key, body)
        parsed = client_keys.parse(body, "herdr")
        self.assertEqual(parsed[h(key)], ("openwebui", frozenset({"lbai/*", "3WM/w1:p2"})))
        out = io.StringIO()
        self.assertEqual(client_keys.issue(["openwebui", "not a scope!"], out, io.StringIO()), 2)
        self.assertEqual(out.getvalue(), "")

    def test_group_write_only_for_the_owners_private_group(self):
        inner = Path(self.tmp.name) / "inner"
        inner.mkdir(mode=0o700)
        self.path = inner / "client-keys.sha256"
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        os.chmod(inner, 0o770)                                 # umask 002 style
        if client_keys.private_group(os.stat(inner)):
            self.assertEqual(self.keys().herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")
        else:
            with self.assertRaises(PermissionError):
                self.keys()
        os.chmod(inner, 0o707)                                 # other-writable: never
        with self.assertRaises(PermissionError):
            self.keys()

    def test_private_group_rules(self):
        import grp
        import pwd
        from types import SimpleNamespace
        from unittest.mock import patch
        me = pwd.getpwuid(os.geteuid())
        st = SimpleNamespace(st_uid=me.pw_uid, st_gid=me.pw_gid)
        self.assertFalse(client_keys.private_group(SimpleNamespace(st_uid=0, st_gid=0)))   # never gid 0
        mine = grp.struct_group((me.pw_name, "x", me.pw_gid, []))
        twin = grp.struct_group(("twin", "x", me.pw_gid, []))                              # groupadd -o
        with patch.object(grp, "getgrgid", lambda gid: mine), patch.object(grp, "getgrall", lambda: [mine]), \
                patch.object(pwd, "getpwall", lambda: [me]):
            self.assertTrue(client_keys.private_group(st))
        with patch.object(grp, "getgrgid", lambda gid: mine), patch.object(grp, "getgrall", lambda: [mine, twin]), \
                patch.object(pwd, "getpwall", lambda: [me]):
            self.assertFalse(client_keys.private_group(st))
        member = grp.struct_group(("twin", "x", me.pw_gid, ["someone"]))
        with patch.object(grp, "getgrgid", lambda gid: mine), patch.object(grp, "getgrall", lambda: [mine, member]), \
                patch.object(pwd, "getpwall", lambda: [me]):
            self.assertFalse(client_keys.private_group(st))

    def test_any_reload_failure_switches_keys_off(self):
        from unittest.mock import patch
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        k = self.keys()
        self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")
        self.write(f"openwebui lbai/* {h(WEB)}\n# revoked soon\n")
        with patch.object(client_keys, "parse", side_effect=RuntimeError("unexpected")):
            self.assertEqual(k.herdr_access("Bearer " + WEB, "ALL", None), (None, None))
        self.assertTrue(any("disabled" in m for m in self.logs))

    def test_bad_run_limit_setting_never_stops_a_gateway(self):
        old = os.environ.get(client_keys.RUN_SECONDS_ENV)
        self.addCleanup(lambda: os.environ.__setitem__(client_keys.RUN_SECONDS_ENV, old) if old is not None
                        else os.environ.pop(client_keys.RUN_SECONDS_ENV, None))
        os.environ[client_keys.RUN_SECONDS_ENV] = "nonsense"
        logs = []
        self.assertEqual(client_keys.run_seconds_or_default(logs.append), 1800)
        self.assertTrue(logs and "BAD" in logs[0])
        os.environ[client_keys.RUN_SECONDS_ENV] = "900"
        self.assertEqual(client_keys.run_seconds_or_default(logs.append), 900)

    def test_client_run_limit_setting(self):
        old = os.environ.get(client_keys.RUN_SECONDS_ENV)
        self.addCleanup(lambda: os.environ.__setitem__(client_keys.RUN_SECONDS_ENV, old) if old is not None
                        else os.environ.pop(client_keys.RUN_SECONDS_ENV, None))
        os.environ.pop(client_keys.RUN_SECONDS_ENV, None)
        self.assertEqual(client_keys.run_seconds(), 1800)
        os.environ[client_keys.RUN_SECONDS_ENV] = "600"
        self.assertEqual(client_keys.run_seconds(), 600)
        for bad in ("59", "7201", "x", "-5"):
            os.environ[client_keys.RUN_SECONDS_ENV] = bad
            with self.subTest(value=bad), self.assertRaises(ValueError):
                client_keys.run_seconds()

    def test_search_only_folder_still_loads(self):
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        os.chmod(self.tmp.name, 0o711)
        self.addCleanup(os.chmod, self.tmp.name, 0o700)
        self.assertEqual(self.keys().herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")

    def test_folders_above_are_checked(self):
        inner = Path(self.tmp.name) / "inner"
        inner.mkdir(mode=0o700)
        self.path = inner / "client-keys.sha256"
        self.write(f"openwebui lbai/* {h(WEB)}\n")
        self.assertEqual(self.keys().herdr_access("Bearer " + WEB, "ALL", None)[0], "openwebui")
        os.chmod(self.tmp.name, 0o707)                         # an other-writable folder above
        self.addCleanup(os.chmod, self.tmp.name, 0o700)
        with self.assertRaises(PermissionError):
            self.keys()
        os.chmod(self.tmp.name, 0o700)
        link = Path(self.tmp.name) / "link"
        link.symlink_to(inner)                                 # a symlinked folder on the way
        self.path = link / "client-keys.sha256"
        with self.assertRaises(PermissionError):
            self.keys()


class ClientRequestsTests(unittest.TestCase):
    def test_caps_and_ownership(self):
        r = client_keys.ClientRequests(per_client=2, all_clients=3, remember=2)
        self.assertTrue(r.take_slot("a"))
        self.assertTrue(r.take_slot("a"))
        self.assertFalse(r.take_slot("a"))                 # per client
        self.assertTrue(r.take_slot("b"))
        self.assertFalse(r.take_slot("c"))                 # all clients together
        r.release_slot("a")
        self.assertTrue(r.take_slot("c"))
        r.record("k1", "a")
        self.assertTrue(r.visible("k1", "a"))
        self.assertFalse(r.visible("k1", "b"))
        self.assertTrue(r.visible("k1", None))             # the gateway's own keys: unchanged
        self.assertFalse(r.visible("openbot-key", "a"))    # never started by a client
        r.record("b1", "b")
        r.record("k2", "a")
        r.record("k3", "a")
        self.assertIsNone(r.owner("k1"))                   # bounded memory, per client
        self.assertEqual(r.owner("b1"), "b")               # another client's ids are never pushed out
        self.assertTrue(client_keys.is_client_thread("client-openwebui/t1"))
        self.assertFalse(client_keys.is_client_thread("t1"))
        self.assertEqual(client_keys.client_thread_id("openwebui", "t1"), "client-openwebui/t1")

    def test_from_env_is_off_unless_set(self):
        old = os.environ.pop(client_keys.ENV_VAR, None)
        self.addCleanup(lambda: old is None or os.environ.__setitem__(client_keys.ENV_VAR, old))
        self.assertIsNone(client_keys.from_env("herdr"))


if __name__ == "__main__":
    unittest.main()
