"""The OpenBot browser before a headless one, as a narrow patch to an INSTALLED gateway or Hermes adapter.

Usage: python3 -I browser_first_patch.py <install dir> [--check | --undo]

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

On a Hermes adapter the last of the four steps, after strip, send_file and kept-files (ops/safe-patch/README.md); on a
Herdr gateway the first one, for the two gateway versions that no combined installer replaces whole. Only known files,
whole or not at all, a real copy of each old one beside it. Exact-text edits only; it refuses if any anchor is missing or
appears twice. Exit 0: done, undone or already patched. 1: refused, nothing changed. 2: usage. Restarts nothing.
"""
import pathlib
import re
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "safe-patch"))
import safe_patch
from safe_patch import Refused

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


def once(text: str, old: str, new: str, what: str) -> str:
    count = text.count(old)
    if count != 1:
        raise Refused(f"{what}: anchor found {count} times")
    return text.replace(old, new, 1)


def patch_hermes(s: str) -> str:
    found = FOLDER.findall(s)
    if len(found) != 1:
        raise Refused(f"hermes_bridge.py reply folder: anchor found {len(found)} times")
    for old, new in (IMPORT, CONSTANTS, CONFIG, POST, *folder_edits(*found[0]), CHECKS, READY):
        s = once(s, old, new, f"hermes_bridge.py {old.strip().splitlines()[0][:60]}")
    return s


def make(name: str, old: bytes | None) -> bytes:
    if name == "hermes_bridge.py":
        return patch_hermes(old.decode()).encode()
    if name == "bridge.py":
        return once(old.decode(), HERDR_OLD, HERDR_NEW, "bridge.py open_turn").encode()
    return (HERE / name).read_bytes()


if __name__ == "__main__":
    sys.exit(safe_patch.main(sys.argv, "browser-first", make, __doc__))
