"""The installers' client-key folder checks, run without root: the owner rule is the caller's uid."""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import client_keys  # noqa: E402


def functions(script: str) -> str:
    text = (ROOT / script).read_text()
    start = text.index("private_group_folder() {")
    end = text.index("\n}\n", text.index("check_key_folders() {")) + 3
    return text[start:end]


class InstallerFolderChecks(unittest.TestCase):
    def setUp(self):
        st = os.stat("/tmp")
        if not (st.st_uid == 0 and st.st_mode & 0o1000):
            self.skipTest("needs a root-owned sticky /tmp")
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        (self.base / "keys").mkdir(mode=0o700)
        self.file = self.base / "keys" / "client-keys.sha256"
        self.file.write_text("")

    def check(self, script: str, path: Path) -> subprocess.CompletedProcess:
        body = ('die() { printf "DIE: %s\\n" "$*"; exit 1; }\n' + functions(script)
                + f'\ncheck_key_folders "$1" "0|{os.getuid()}" && echo PASS\n')
        return subprocess.run(["bash", "-c", body, "check", str(path)], capture_output=True, text=True,
                              timeout=30)

    def test_both_installers(self):
        for script in ("install.sh", "install-hermes.sh"):
            with self.subTest(script=script):
                self.assertIn("PASS", self.check(script, self.file).stdout)
                os.chmod(self.base / "keys", 0o707)                       # other-writable: refused
                self.assertIn("writable by others", self.check(script, self.file).stdout)
                os.chmod(self.base / "keys", 0o770)                       # group: only a private group
                ok = client_keys.private_group(os.stat(self.base / "keys"))
                self.assertEqual("PASS" in self.check(script, self.file).stdout, ok)
                os.chmod(self.base / "keys", 0o700)
                link = self.base / "link"
                if not link.exists():
                    link.symlink_to(self.base / "keys")
                self.assertIn("not a symlink", self.check(script, link / "client-keys.sha256").stdout)
                os.chmod(self.base / "keys", 0o1700)                      # sticky key folder: refused
                self.assertIn("must not be a sticky folder", self.check(script, self.file).stdout)
                os.chmod(self.base / "keys", 0o700)
                # A key file directly in a sticky folder (like /tmp itself) is refused.
                self.assertNotIn("PASS", self.check(script, Path("/tmp/client-keys.sha256")).stdout)

    def test_herdr_installer_refuses_private_tmp_paths(self):
        text = (ROOT / "install.sh").read_text()
        self.assertTrue(re.search(r'"\$CLIENT_KEYS_FILE" != /tmp/\*.*"\$CLIENT_KEYS_FILE" != /var/tmp/\*', text))
        self.assertIn('[[ -r "$CLIENT_KEYS_FILE" ]]', (ROOT / "install-hermes.sh").read_text())


if __name__ == "__main__":
    unittest.main()
