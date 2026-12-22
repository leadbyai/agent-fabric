"""install.sh's pinned hashes match the repo, and its source-dir hash checks pass on the repo's own files.

A module changed without updating install.sh's table made the installer refuse a reviewed source dir
("transcript_reply.py SHA256 mismatch") only at install time. These tests catch that in the suite.
"""
import getpass
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "install.sh"
ZERO = "0" * 64


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pinned() -> dict[str, str]:
    """BRIDGE_SHA256, LEDGER_SHA256, MODEL_SHA256 and every EXTRA_SHA256 entry, by file name."""
    text = INSTALLER.read_text()
    table = {name: re.search(rf'^{var}="([0-9a-f]{{64}})"', text, re.M).group(1)
             for name, var in (("bridge.py", "BRIDGE_SHA256"), ("request_ledger.py", "LEDGER_SHA256"),
                               ("model_control.py", "MODEL_SHA256"))}
    block = re.search(r"^declare -A EXTRA_SHA256=\((.*?)^\)", text, re.M | re.S).group(1)
    table.update(re.findall(r'\[([a-z_]+\.py)\]="([0-9a-f]{64})"', block))
    modules = re.search(r"^EXTRA_MODULES=\((.*?)\)", text, re.M).group(1).split()
    assert sorted(modules) == sorted(set(table) - {"bridge.py", "request_ledger.py", "model_control.py"}), "EXTRA_MODULES and EXTRA_SHA256 differ"
    return table


class PinnedHashes(unittest.TestCase):
    def test_every_pinned_module_hash_is_the_repo_file(self):
        for name, digest in pinned().items():
            with self.subTest(module=name):
                self.assertEqual(digest, sha256(ROOT / name),
                                 f"install.sh pins {name} at {digest[:8]}; update its table with the module")


@unittest.skipUnless(shutil.which("bash") and shutil.which("sha256sum"), "needs bash and sha256sum")
class SourceDirChecks(unittest.TestCase):
    """Run install.sh itself up to and including its hash checks and compile step, in a temp root.

    Only paths and root-only steps are changed in the copy: the EUID check, the managed directories,
    the Herdr binary and ownership. The option parsing and hash checks run as written."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = self.tmp / "src"
        self.src.mkdir()
        for name in ["bridge.py", "request_ledger.py", *pinned()]:
            shutil.copy(ROOT / name, self.src / name)
        self.token = self.tmp / "bridge.token"
        self.token.write_text("x" * 40)
        (self.tmp / "roots").mkdir()
        herdr = self.tmp / "herdr"
        herdr.write_text("#!/bin/sh\n")
        herdr.chmod(0o755)
        text = INSTALLER.read_text()
        swaps = [
            ('[[ $EUID -eq 0 ]] || die "Run with sudo"', ":"),
            ('APP_BASE="/opt/openbot-herdr-bridge"', f'APP_BASE="{self.tmp}/opt"'),
            ('CONF_BASE="/etc/openbot-herdr-bridge"', f'CONF_BASE="{self.tmp}/etc"'),
            ('STATE_BASE="/var/lib/openbot-herdr-gateway"', f'STATE_BASE="{self.tmp}/state"'),
            ('UNIT_DIR="/etc/systemd/system"', f'UNIT_DIR="{self.tmp}/systemd"'),
            ('HERDR_EXEC="$RUN_HOME/.local/bin/herdr"', f'HERDR_EXEC="{herdr}"'),
            ('-o "$RUN_USER" -g "$(id -gn "$RUN_USER")" ', ""),
            ('  || die "Gateway code did not compile"\n', '  || die "Gateway code did not compile"\necho HASH_CHECKS_PASSED; exit 0\n'),
        ]
        for old, new in swaps:
            self.assertIn(old, text, f"install.sh changed; update this test's swap for: {old[:50]}")
            text = text.replace(old, new)
        self.script = self.tmp / "install.sh"
        self.script.write_text(text)

    def run_installer(self, *extra):
        for name in ("opt", "etc", "state"):
            shutil.rmtree(self.tmp / name, ignore_errors=True)
        args = ["bash", str(self.script), "--user", getpass.getuser(), "--sessions", "auto",
                "--deny-sessions", "careintel,GBlox", "--roots", str(self.tmp / "roots"),
                "--port", "8766", "--bind", "127.0.0.1", "--busy-wait-seconds", "600",
                "--recovery-seconds", "600", "--artifact-mode", "inline",
                "--discovery-token-sha256", "1" * 64, "--verify-token-file", str(self.token),
                "--token-file", str(self.token), "--route-token-sha256", "probe/w1:p1=" + "2" * 64,
                "--source-dir", str(self.src),
                "--expect-bridge-sha256", sha256(self.src / "bridge.py"),
                "--expect-ledger-sha256", sha256(self.src / "request_ledger.py"),
                "--openbot-browser-url", "http://127.0.0.1:3001/api/agent-fabric/browser", *extra]
        env = dict(os.environ, PATH=os.environ.get("PATH", "/usr/bin:/bin"))
        return subprocess.run(args, capture_output=True, text=True, timeout=120, env=env)

    def test_the_repo_files_pass_the_installers_own_checks(self):
        done = self.run_installer()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertIn("HASH_CHECKS_PASSED", done.stdout)

    def test_a_changed_module_is_refused(self):
        with (self.src / "transcript_reply.py").open("a") as handle:
            handle.write("\n# changed\n")
        done = self.run_installer()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("transcript_reply.py SHA256 mismatch", done.stderr + done.stdout)

    def test_expect_extra_overrides_the_table_and_is_checked(self):
        with (self.src / "transcript_reply.py").open("a") as handle:
            handle.write("\n# reviewed variant\n")
        variant = sha256(self.src / "transcript_reply.py")
        done = self.run_installer("--expect-extra-sha256", f"transcript_reply.py={variant}")
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        wrong = self.run_installer("--expect-extra-sha256", f"transcript_reply.py={ZERO}")
        self.assertIn("transcript_reply.py SHA256 mismatch", wrong.stderr + wrong.stdout)
        unknown = self.run_installer("--expect-extra-sha256", f"nope.py={variant}")
        self.assertIn("unknown module", unknown.stderr + unknown.stdout)


@unittest.skipUnless(shutil.which("bash") and shutil.which("sha256sum") and shutil.which("python3"),
                     "needs bash, sha256sum and python3")
class NamedInstance(unittest.TestCase):
    """--instance NAME installs a second gateway beside the default one and never touches the default.

    The whole installer runs, to the end, in a temp root: the same path swaps as above, plus stub
    systemctl and curl on PATH that record their calls (curl answers the health check)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = self.tmp / "src"
        self.src.mkdir()
        for name in ["bridge.py", "request_ledger.py", *pinned()]:
            shutil.copy(ROOT / name, self.src / name)
        (self.tmp / "roots").mkdir()
        (self.tmp / "systemd").mkdir()
        herdr = self.tmp / "herdr"
        herdr.write_text("#!/bin/sh\n")
        herdr.chmod(0o755)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        self.calls = self.tmp / "calls.log"
        for tool, body in (("systemctl", "exit 0"), ("curl", "echo '{\"ok\": true}'; exit 0")):
            stub = bin_dir / tool
            stub.write_text(f'#!/bin/sh\necho "{tool} $*" >> "{self.calls}"\n{body}\n')
            stub.chmod(0o755)
        self.path = f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}"
        text = INSTALLER.read_text()
        swaps = [
            ('[[ $EUID -eq 0 ]] || die "Run with sudo"', ":"),
            ('APP_BASE="/opt/openbot-herdr-bridge"', f'APP_BASE="{self.tmp}/opt"'),
            ('CONF_BASE="/etc/openbot-herdr-bridge"', f'CONF_BASE="{self.tmp}/etc"'),
            ('STATE_BASE="/var/lib/openbot-herdr-gateway"', f'STATE_BASE="{self.tmp}/state"'),
            ('UNIT_DIR="/etc/systemd/system"', f'UNIT_DIR="{self.tmp}/systemd"'),
            ('HERDR_EXEC="$RUN_HOME/.local/bin/herdr"', f'HERDR_EXEC="{herdr}"'),
            ('-o "$RUN_USER" -g "$(id -gn "$RUN_USER")" ', ""),
            ('  ip -o -4 addr show', '  printf "x x x 100.100.1.2/32\\n"'),
        ]
        for old, new in swaps:
            self.assertIn(old, text, f"install.sh changed; update this test's swap for: {old[:50]}")
            text = text.replace(old, new)
        self.script = self.tmp / "install.sh"
        self.script.write_text(text)

    def install(self, *extra, port="8766", bind="127.0.0.1", route="probe/w1:p1=" + "2" * 64):
        args = ["bash", str(self.script), "--user", getpass.getuser(), "--sessions", route.split("/")[0],
                "--roots", str(self.tmp / "roots"), "--port", port, "--bind", bind,
                "--busy-wait-seconds", "600", "--recovery-seconds", "600",
                "--route-token-sha256", route, "--route-tokens-only", "--source-dir", str(self.src),
                "--expect-bridge-sha256", sha256(self.src / "bridge.py"),
                "--expect-ledger-sha256", sha256(self.src / "request_ledger.py"), *extra]
        return subprocess.run(args, capture_output=True, text=True, timeout=120,
                              env=dict(os.environ, PATH=self.path))

    def snapshot(self, *roots):
        """Every file under the given roots, with its bytes and mode."""
        found = {}
        for root in roots:
            for path in sorted(root.rglob("*")) if root.is_dir() else ([root] if root.exists() else []):
                if path.is_file():
                    found[str(path.relative_to(self.tmp))] = (path.read_bytes(), path.stat().st_mode)
        return found

    def test_an_instance_leaves_the_default_gateway_byte_for_byte(self):
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        default = [self.tmp / "opt", self.tmp / "etc", self.tmp / "state",
                   self.tmp / "systemd" / "openbot-herdr-gateway.service"]
        before = self.snapshot(*default)
        self.assertIn("systemd/openbot-herdr-gateway.service", before)
        self.calls.write_text("")

        done = self.install("--instance", "vex", port="18794", bind="100.100.1.2",
                            route="website-ops/w7:p1=" + "3" * 64)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertEqual(self.snapshot(*default), before, "the default gateway's files changed")
        unit = (self.tmp / "systemd" / "openbot-herdr-gateway-vex.service").read_text()
        self.assertIn(f"ExecStart=/usr/bin/python3 {self.tmp}/opt-vex/bridge.py", unit)
        self.assertIn(f"EnvironmentFile={self.tmp}/etc-vex/config.env", unit)
        self.assertIn(f"LoadCredential=route-tokens.sha256:{self.tmp}/etc-vex/route-tokens.sha256", unit)
        self.assertIn("StateDirectory=state-vex", unit)
        self.assertIn("Description=OpenBot multi-agent Herdr gateway (vex)", unit)
        config = (self.tmp / "etc-vex" / "config.env").read_text()
        self.assertIn("HERDR_SESSIONS=website-ops\n", config)
        self.assertIn("OPENBOT_BRIDGE_PORT=18794\n", config)
        self.assertIn(f"OPENBOT_BRIDGE_LEDGER_PATH={self.tmp}/state-vex/requests.sqlite3", config)
        self.assertIn("website-ops/w7:p1 " + "3" * 64, (self.tmp / "etc-vex" / "route-tokens.sha256").read_text())
        self.assertTrue((self.tmp / "opt-vex" / "bridge.py").is_file())
        calls = self.calls.read_text().splitlines()
        self.assertIn("systemctl enable openbot-herdr-gateway-vex.service", calls)
        self.assertIn("systemctl restart openbot-herdr-gateway-vex.service", calls)
        self.assertFalse([c for c in calls if "openbot-herdr-gateway.service" in c], calls)

    def test_reinstalling_an_instance_keeps_the_default_and_its_own_port(self):
        self.assertEqual(self.install().returncode, 0)
        args = dict(port="18794", bind="100.100.1.2", route="website-ops/w7:p1=" + "3" * 64)
        self.assertEqual(self.install("--instance", "vex", **args).returncode, 0)
        again = self.install("--instance", "vex", **args)
        self.assertEqual(again.returncode, 0, again.stderr + again.stdout)

    def test_a_port_another_gateway_uses_is_refused(self):
        self.assertEqual(self.install().returncode, 0)
        clash = self.install("--instance", "vex", route="website-ops/w7:p1=" + "3" * 64)
        self.assertNotEqual(clash.returncode, 0)
        self.assertIn("already used by the gateway configured in", clash.stderr)
        self.assertFalse((self.tmp / "systemd" / "openbot-herdr-gateway-vex.service").exists())

    def test_instance_names_are_checked(self):
        for bad in ("Vex", "-vex", "vex/x", "v" * 32, "vex x"):
            with self.subTest(bad):
                done = self.install("--instance", bad)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("--instance must be", done.stderr)

    def test_without_an_instance_the_default_paths_and_unit_are_unchanged(self):
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        self.assertTrue((self.tmp / "systemd" / "openbot-herdr-gateway.service").is_file())
        self.assertIn("StateDirectory=state\n", (self.tmp / "systemd" / "openbot-herdr-gateway.service").read_text())
        self.assertIn("systemctl restart openbot-herdr-gateway.service", self.calls.read_text())


if __name__ == "__main__":
    unittest.main()
