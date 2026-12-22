"""The OpenBot browser before a headless one, as a narrow patch to an INSTALLED gateway or Hermes adapter.

Usage: python3 -I browser_first_patch.py <install dir> [--check]

Which one it is follows from the files there:

  Herdr gateway (herdr_browser.py + bridge.py, no hermes_bridge.py)
    herdr_browser.py  replaced whole, only when the installed one is a known version. New: the wording (the
                      OpenBot browser before Playwright or any headless browser), no word about it on a turn
                      OpenBot would refuse (group chat, routine, hand-off, a Bot in OPENBOT_BROWSER_OFF_BOTS),
                      and a User-Agent on every call (some edge proxies refuse urllib's default one).
    bridge.py         one exact-text edit: hands the turn's messages over, so a group turn is recognised.

  Hermes adapter (hermes_bridge.py, no herdr_browser.py)
    herdr_browser.py, openbot_browser_cli.py   added: the same module and command line the Herdr gateways use.
    hermes_bridge.py  exact-text edits: a /openbot-browser/<key> route, a browser.json in the turn's private
                      reply folder, the prompt line, and the end of the turn. The run OpenBot signed and the
                      credential it presented stay in the adapter's memory; the agent only sees a random key
                      that dies with the turn, and the journal never shows even that.
    Off until OPENBOT_BROWSER_PROFILES names the profiles (comma-separated) and OPENBOT_BROWSER_CALLBACK_URL
    names OpenBot's browser route. Needs OPENBOT_FILES_URL (it uses the reply folder), a profile whose
    terminal runs on the adapter's own machine, and, on OpenBot 1.0.x, AGENT_FILES_INCLUDE_IMAGES=1, or the
    screenshot is not attached.

Independent of the strip, send_file and kept-files narrow patches: either order gives the same file. (An
adapter whose agent_files.py is older than AGENT_FILES_INCLUDE_IMAGES takes the send_file patch first.)
Exact-text edits only; refuses (exit 1, nothing written) if any anchor is missing or appears twice, or a file
is not the expected one. Run again on a patched install: "already patched", exit 0, nothing written.
--check prints what it would do and writes nothing. Restarts nothing.
"""
import hashlib
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
MODULE_SHA = "1f597efb4e4ab12f44ce2a5ba42b7144c16f0043ea7b9d2ddd565ae21eb5a5f5"
CLI_SHA = "f095971783a6f8810a1091c93d8dd5a92177a0bec4a737e67d8b4732410eddf5"
# herdr_browser.py as installed on Herdr gateways: without and with the User-Agent.
KNOWN_MODULES = {"495258749d16f5a67d1c9aabaa885705adf9dadf5ad660b7d3b2d15679939ecb",
                 "c2fd95f826bbfc608d7e270a7f60e1244a3bf6c9f05aab09984b5743f5367573"}

HERDR_OLD = "outbox, self.gateway_address())"
HERDR_NEW = 'outbox, self.gateway_address(), body.get("messages"))'

IMPORT = ("import bridge\n", "import bridge\nimport herdr_browser\n")
CONSTANTS = ('SESSION_SOURCE = "gui"\n', '''# The OpenBot browser, per turn (herdr_browser.py): the agent's command line posts to /openbot-browser/<key>,
# authorised by that turn's own random key, held only in this process and in the turn's private folder.
BROWSER_ROUTE = re.compile(r"/openbot-browser/([A-Za-z0-9_-]{40,64})\\Z")
BROWSER_CLI = Path(__file__).resolve().parent / "openbot_browser_cli.py"
SESSION_SOURCE = "gui"
''')
CONFIG = ('        "files_url": os.environ.get("OPENBOT_FILES_URL", "").strip(),\n',
          '''        "files_url": os.environ.get("OPENBOT_FILES_URL", "").strip(),
        # Which profiles get the OpenBot browser on their turns (empty: none).
        "browser_profiles": frozenset(p.strip() for p in
                                      os.environ.get("OPENBOT_BROWSER_PROFILES", "").split(",") if p.strip()),
''')
POST = ("    def do_POST(self) -> None:\n        scope = self.scope()\n", '''    browser_turn = None

    def browser_hint(self, name: str, folder: Path, body: dict) -> str:
        """Start this turn's OpenBot browser and say how to use it; "" when this turn has none."""
        if name not in self.config.get("browser_profiles", ()):
            return ""
        host, port = self.server.server_address[:2]
        host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else f"[{host}]" if ":" in host else host
        try:
            self.browser_turn = herdr_browser.open_turn(
                body.get("forwardedProps"), self.headers.get("Authorization"), folder,
                f"http://{host}:{port}", body.get("messages"))
        except OSError as exc:
            self.log_message("OpenBot browser unavailable for this request (%s)", type(exc).__name__)
        if self.browser_turn is None:
            return ""
        return "\\n\\n" + herdr_browser.prompt_hint(self.browser_turn, self.browser_turn.as_posix(), BROWSER_CLI).strip()

    def close_browser(self) -> None:
        """The browser ends with the reply, and its turn file is never a download."""
        turn, self.browser_turn = self.browser_turn, None
        herdr_browser.close_turn(turn)

    def after_browser(self, finish):
        """`finish` (which collects the reply folder), once the browser and its turn file are gone."""
        def ended(reply: str) -> str:
            self.close_browser()
            return finish(reply)
        return ended

    def browser_call(self, key: str) -> None:
        """POST /openbot-browser/<key>: one browser action for the agent's current turn."""
        self.requestline = "POST /openbot-browser/..."  # what the journal shows: never the key
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= 8192:
                raise ValueError("bad length")
            call = json.loads(self.rfile.read(length))
        except ValueError:
            self.json_response(400, {"error": "Invalid browser request."})
            return
        status, result = herdr_browser.call(key, call)
        self.json_response(status, result)

    def do_POST(self) -> None:
        browser = BROWSER_ROUTE.fullmatch(urlsplit(self.path).path)
        if browser:
            # Authorised by the turn's own random key, never by a bearer token: an unknown key is 404.
            self.browser_call(browser.group(1))
            return
        scope = self.scope()
''')
CHECKS = ("    os.umask(0o077)\n    HermesHandler.config = config\n", '''    if config["browser_profiles"]:
        if not herdr_browser.enabled():
            sys.exit("OPENBOT_BROWSER_PROFILES needs OPENBOT_BROWSER_CALLBACK_URL set to OpenBot's browser route")
        if not config["files_url"]:
            sys.exit("OPENBOT_BROWSER_PROFILES needs OPENBOT_FILES_URL (the browser uses the reply folder)")
        if not config["browser_profiles"] <= set(config["profiles"]):
            sys.exit("OPENBOT_BROWSER_PROFILES names profiles that are not in HERMES_PROFILES")
    os.umask(0o077)
    HermesHandler.config = config
''')
READY = ("""          f"| auth={'per-profile' if config['profile_hashes'] else 'bridge-wide'}", flush=True)\n""",
         """          f"| auth={'per-profile' if config['profile_hashes'] else 'bridge-wide'} "
          f"| browser={','.join(sorted(config['browser_profiles'])) or 'off'}", flush=True)\n""")


FOLDER = re.compile(r"( +prompt \+= reply_files_prompt\((\w+)(?:, [^()\n]*)?\)\n)")


def folder_edits(call: str, box: str) -> tuple[tuple[str, str], ...]:
    """The three places that name the turn's reply folder: `outbox` or `reply_box`, depending on the line.
    `call` is the whole prompt line as it stands: the send_file patch adds an argument to it."""
    indent = call[:len(call) - len(call.lstrip())]
    return (
        (call, f"{call}{indent}prompt += self.browser_hint(name, {box}, body)\n"),
        # A line above finish(), not inside it: the send_file patch matches the lines from `def finish` on.
        (f"        def finish(reply: str) -> str:\n            if {box} is None:\n",
         f"        @self.after_browser\n        def finish(reply: str) -> str:\n            if {box} is None:\n"),
        (f"        finally:\n            if {box} is not None:\n                shutil.rmtree({box}, ignore_errors=True)\n",
         f"        finally:\n            self.close_browser()\n            if {box} is not None:\n"
         f"                shutil.rmtree({box}, ignore_errors=True)\n"),
    )


class Refused(Exception):
    pass


def once(text: str, old: str, new: str, what: str) -> str:
    count = text.count(old)
    if count != 1:
        raise Refused(f"{what}: anchor found {count} times")
    return text.replace(old, new, 1)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def patch_hermes(s: str) -> str:
    found = FOLDER.findall(s)
    if len(found) != 1:
        raise Refused(f"hermes_bridge.py reply folder: anchor found {len(found)} times")
    for old, new in (IMPORT, CONSTANTS, CONFIG, POST, *folder_edits(*found[0]), CHECKS, READY):
        s = once(s, old, new, f"hermes_bridge.py {old.strip().splitlines()[0][:60]}")
    return s


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    d = pathlib.Path(sys.argv[1])
    check = "--check" in sys.argv[2:]
    module, cli = (HERE / "herdr_browser.py").read_bytes(), (HERE / "openbot_browser_cli.py").read_bytes()
    if sha(module) != MODULE_SHA or sha(cli) != CLI_SHA:
        print("refused: the bundled herdr_browser.py or openbot_browser_cli.py is not the reviewed file")
        return 1
    hermes = (d / "hermes_bridge.py").exists()
    target = d / ("hermes_bridge.py" if hermes else "bridge.py")
    try:
        old = target.read_text()
        installed = {n: (d / n).read_bytes() if (d / n).exists() else None
                     for n in ("herdr_browser.py", "openbot_browser_cli.py")}
        if installed == {"herdr_browser.py": module, "openbot_browser_cli.py": cli} and (
                POST[1] in old if hermes else HERDR_NEW in old):
            print("already patched")
            return 0
        if hermes:
            if any(installed.values()):
                raise Refused("browser files are already there but this adapter is not patched")
            if "AGENT_FILES_INCLUDE_IMAGES" not in (d / "agent_files.py").read_text():
                raise Refused("this agent_files.py can't attach a screenshot; apply the send_file narrow patch first")
            new = patch_hermes(old)
        else:
            if sha(installed["herdr_browser.py"] or b"") not in KNOWN_MODULES:
                raise Refused("herdr_browser.py is not a known version")
            if installed["openbot_browser_cli.py"] != cli:
                raise Refused("openbot_browser_cli.py is not the known version")
            new = once(old, HERDR_OLD, HERDR_NEW, "bridge.py open_turn")
        compile(new, target.name, "exec")
        compile(module, "herdr_browser.py", "exec")
    except (Refused, OSError, SyntaxError, UnicodeDecodeError) as exc:
        print(f"refused: {exc}")
        return 1
    print(f"ok {'hermes adapter' if hermes else 'herdr gateway'} {target.name}={sha(old.encode())[:8]}->"
          f"{sha(new.encode())[:8]} herdr_browser={sha(installed['herdr_browser.py'])[:8] if installed['herdr_browser.py'] else '+'}"
          f"->{MODULE_SHA[:8]}" + (" (check only)" if check else ""))
    if not check:
        (d / "herdr_browser.py").write_bytes(module)
        if hermes:
            (d / "openbot_browser_cli.py").write_bytes(cli)
            (d / "openbot_browser_cli.py").chmod(0o755)
        target.write_text(new)
    return 0


if __name__ == "__main__":
    sys.exit(main())
