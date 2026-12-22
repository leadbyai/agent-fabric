#!/usr/bin/env bash
# Agent Fabric, Hermes backend: additive user-level installer.
# Run AS the Hermes profiles' Unix user (no sudo). It installs a new user service next to the
# existing Hermes gateway. It never installs, restarts, stops or reconfigures Hermes, and never
# touches Hermes config, credentials, sessions or cron jobs.
#
#   bash install-hermes.sh --source-dir DIR --profiles NAME[,NAME] --bind IP [--port 8767]
#        [--hermes-home ~/.hermes] [--hermes-agent-dir DIR] [--python PATH]
#        [--profile-token-sha256 NAME=HEX ...]     # per-profile hashes: each token reaches one profile
#        [--token-sha256 HEX | --token-file PATH]   # bridge-wide: one token reaches every listed profile
#        [--files-url URL]   # OpenBot .../api/agent-fabric/attachments: agents hand people files (hermes.7)
#        [--timeout-seconds 900] [--no-start]
#        [--client-keys-file PATH]                   # named keys for other apps (client_keys.py)
#   bash install-hermes.sh --uninstall        # rollback: stop, disable and remove the unit and files
set -euo pipefail

UNIT=agent-fabric-hermes.service
APP_DIR="$HOME/.local/share/agent-fabric-hermes/app"
CONF_DIR="$HOME/.config/agent-fabric-hermes"
STATE_DIR="$HOME/.local/state/agent-fabric-hermes"
UNIT_DIR="$HOME/.config/systemd/user"
SOURCE_DIR=""; PROFILES=""; BIND=""; PORT="8767"; HERMES_HOME_DIR="$HOME/.hermes"
AGENT_DIR=""; PY=""; TOKEN_SOURCE=""; TOKEN_SHA256=""; PROFILE_HASHES=(); TIMEOUT_SECONDS="900"; FILES_URL=""; SKIP_START=0; UNINSTALL=0; CLIENT_KEYS_FILE=""

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
# Every folder from / down to the key file's folder: no symlink, owned by root (or OWNER), and not
# writable by anyone else: no other-write, and group-write only by the owner's own private group
# (umask 002 hosts). A root-owned sticky folder such as /tmp is fine above the key's folder. The gateway
# checks the same.
private_group_folder() {
  local dir="$1" uid gid owner group others
  uid="$(stat -c %u "$dir")"; gid="$(stat -c %g "$dir")"
  [[ "$gid" != 0 ]] || return 1  # never root's group (gid-0 processes could write)
  owner="$(getent passwd "$uid")" || return 1
  group="$(getent group "$gid")" || return 1
  [[ "$(cut -d: -f4 <<<"$owner")" == "$gid" && "$(cut -d: -f1 <<<"$group")" == "$(cut -d: -f1 <<<"$owner")" ]] || return 1
  # Exactly one group with that number (no groupadd -o duplicate), and it lists no members.
  [[ "$(getent group | awk -F: -v g="$gid" '$3 == g' | wc -l)" == 1 ]] || return 1
  [[ -z "$(getent group | awk -F: -v g="$gid" '$3 == g {print $4}')" ]] || return 1
  others="$(getent passwd | awk -F: -v g="$gid" -v u="$uid" '$4 == g && $3 != u' | wc -l)"
  (( others == 0 ))
}
check_key_folders() {
  local path="$1" owner_re="$2" dir="" part mode uid last="${1%/*}"
  local -a parts
  IFS=/ read -ra parts <<<"$last"
  for part in "${parts[@]}" ; do
    [[ -z "$part" ]] && continue
    dir="$dir/$part"
    [[ -d "$dir" && ! -L "$dir" ]] || die "$dir (above --client-keys-file) must be a real folder, not a symlink"
    uid="$(stat -c %u "$dir")"; mode=$((8#$(stat -c %a "$dir")))
    [[ "$uid" =~ ^($owner_re)$ ]] || die "$dir (on the way to --client-keys-file) has the wrong owner"
    if [[ "$dir" == "$last" && $(( mode & 8#1000 )) != 0 ]]; then
      die "$dir (the folder of --client-keys-file) must not be a sticky folder"
    fi
    if [[ "$uid" == 0 && $(( mode & 8#1000 )) != 0 ]]; then
      continue  # root-owned sticky (/tmp): nobody else can replace what is in it
    fi
    if (( (mode & 8#002) != 0 )) || { (( (mode & 8#020) != 0 )) && ! private_group_folder "$dir"; }; then
      die "$dir (on the way to --client-keys-file) is writable by others (chmod g-w,o-w $dir)"
    fi
  done
}
usage() { sed -n '2,14p' "$0"; }

while (($#)); do
  case "$1" in
    --source-dir|--profiles|--bind|--port|--hermes-home|--hermes-agent-dir|--python|--token-file|--token-sha256|--profile-token-sha256|--timeout-seconds|--files-url|--client-keys-file)
      (($# >= 2)) || die "Missing value for $1"
      case "$1" in
        --source-dir) SOURCE_DIR="$2" ;; --profiles) PROFILES="$2" ;; --bind) BIND="$2" ;;
        --port) PORT="$2" ;; --hermes-home) HERMES_HOME_DIR="$2" ;; --hermes-agent-dir) AGENT_DIR="$2" ;;
        --python) PY="$2" ;; --token-file) TOKEN_SOURCE="$2" ;; --token-sha256) TOKEN_SHA256="$2" ;;
        --profile-token-sha256) PROFILE_HASHES+=("$2") ;; --timeout-seconds) TIMEOUT_SECONDS="$2" ;;
        --client-keys-file) CLIENT_KEYS_FILE="$2" ;;
        --files-url) FILES_URL="$2" ;;
      esac
      shift 2 ;;
    --no-start) SKIP_START=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; die "Unknown option: $1" ;;
  esac
done

[[ $EUID -ne 0 ]] || die "Run as the Hermes user, not root"
command -v systemctl >/dev/null || die "systemd required"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

if ((UNINSTALL)); then
  systemctl --user disable --now "$UNIT" 2>/dev/null || true
  rm -f "$UNIT_DIR/$UNIT"
  systemctl --user daemon-reload
  rm -rf "${APP_DIR:?}" "${CONF_DIR:?}"
  printf 'Removed %s, its app and its config. The ledger in %s is kept (delete it by hand if wanted).\n' "$UNIT" "$STATE_DIR"
  exit 0
fi

[[ -n "$SOURCE_DIR" && -f "$SOURCE_DIR/hermes_bridge.py" && -f "$SOURCE_DIR/bridge.py" && -f "$SOURCE_DIR/request_ledger.py" && -f "$SOURCE_DIR/agent_files.py" ]] \
  || die "--source-dir must contain hermes_bridge.py, bridge.py, request_ledger.py and agent_files.py (a checkout of the reviewed commit)"
[[ -z "${FILES_URL:-}" || "$FILES_URL" =~ ^https?://[A-Za-z0-9.:-]+/api/agent-fabric/attachments$ ]] \
  || die "--files-url must be OpenBot's .../api/agent-fabric/attachments (no query, no credentials)"
[[ "$PROFILES" =~ ^[a-z0-9][a-z0-9_-]{0,63}(,[a-z0-9][a-z0-9_-]{0,63})*$ ]] || die "Invalid --profiles"
[[ "$PORT" =~ ^[0-9]{4,5}$ ]] && ((PORT >= 1024 && PORT <= 65535)) || die "Invalid --port"
[[ "$TIMEOUT_SECONDS" =~ ^[0-9]{2,4}$ ]] && ((TIMEOUT_SECONDS >= 30 && TIMEOUT_SECONDS <= 3600)) || die "Invalid --timeout-seconds"
[[ -z "$TOKEN_SHA256" || -z "$TOKEN_SOURCE" ]] || die "Use --token-sha256 or --token-file, not both"
[[ -z "$TOKEN_SHA256" || "$TOKEN_SHA256" =~ ^[0-9a-f]{64}$ ]] || die "--token-sha256 must be 64 lowercase hex characters"
if ((${#PROFILE_HASHES[@]})); then
  [[ -z "$TOKEN_SHA256" && -z "$TOKEN_SOURCE" ]] || die "Use --profile-token-sha256 or a bridge-wide token, not both"
fi
[[ "$BIND" =~ ^[0-9.]+$ ]] || die "--bind must be an IPv4 address (127.0.0.1 or this host's Tailscale address)"
if [[ "$BIND" != "127.0.0.1" ]]; then
  ip -o -4 addr show | awk '{print $4}' | cut -d/ -f1 | grep -qx "$BIND" || die "--bind $BIND is not an address of this host"
fi
if ss -Htln "sport = :$PORT" | grep -q .; then
  systemctl --user is-active --quiet "$UNIT" || die "Port $PORT is already in use"
fi
[[ -d "$HERMES_HOME_DIR" && -S "$HERMES_HOME_DIR/gateway.sock" ]] || die "No running Hermes gateway socket in $HERMES_HOME_DIR"
AGENT_DIR="${AGENT_DIR:-$HERMES_HOME_DIR/hermes-agent}"
PY="${PY:-$AGENT_DIR/venv/bin/python}"
[[ -x "$PY" ]] || die "Hermes Python not found: $PY"
IFS=, read -r -a profile_list <<< "$PROFILES"
for name in "${profile_list[@]}"; do
  [[ "$name" == default || -d "$HERMES_HOME_DIR/profiles/$name" ]] || die "Profile $name does not exist"
done
PROFILE_TOKENS=""
if ((${#PROFILE_HASHES[@]})); then
  declare -A seen_name=() seen_hash=()
  for entry in "${PROFILE_HASHES[@]}"; do
    [[ "$entry" =~ ^([a-z0-9][a-z0-9_-]{0,63})=([0-9a-f]{64})$ ]] || die "--profile-token-sha256 must be NAME=<64 lowercase hex>"
    name="${BASH_REMATCH[1]}"; digest="${BASH_REMATCH[2]}"
    [[ ",$PROFILES," == *",$name,"* ]] || die "--profile-token-sha256 names a profile that is not in --profiles"
    [[ -z "${seen_name[$name]:-}" ]] || die "--profile-token-sha256 given twice for one profile"
    [[ -z "${seen_hash[$digest]:-}" ]] || die "The same token hash is given for two profiles"
    seen_name[$name]=1; seen_hash[$digest]=1
    PROFILE_TOKENS+="$name $digest"$'\n'
  done
  for name in "${profile_list[@]}"; do
    [[ -n "${seen_name[$name]:-}" ]] || die "Profile $name has no --profile-token-sha256 (every listed profile needs one)"
  done
fi

# Preflight with Hermes' own read-only discovery (it never starts a gateway).
HERMES_HOME="$HERMES_HOME_DIR" "$PY" -E -s - "$AGENT_DIR" "$HERMES_HOME_DIR" "$PROFILES" <<'PY' || die "Preflight failed"
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hermes_cli.gateway_runtime import discover_gateway_endpoint
import hermes_cli.gateway_client  # noqa: F401  (supported client must import)
home = Path(sys.argv[2])
for name in sys.argv[3].split(","):
    found = discover_gateway_endpoint(home if name == "default" else home / "profiles" / name, timeout=3)
    if found.endpoint is None or found.state != "ready":
        sys.exit(f"profile {name}: Hermes gateway is {found.state} ({found.reason_code}); not installing")
    if "session-authority-v1" not in found.endpoint.capabilities:
        sys.exit(f"profile {name}: gateway lacks session-authority-v1")
    print(f"preflight ok: {name} served (runtime protocol {found.endpoint.runtime_protocol})")
PY

umask 077
install -d -m 0700 "$APP_DIR" "$CONF_DIR" "$STATE_DIR" "$UNIT_DIR"
[[ -f "$SOURCE_DIR/client_keys.py" ]] || die "--source-dir must contain client_keys.py"
[[ -f "$SOURCE_DIR/kept_files.py" ]] || die "--source-dir must contain kept_files.py"
if [[ -n "$CLIENT_KEYS_FILE" ]]; then
  # Read in place (edits apply without a restart): this user's own file, private to it.
  [[ "$CLIENT_KEYS_FILE" =~ ^/[A-Za-z0-9_./-]+$ && ! "$CLIENT_KEYS_FILE/" =~ /\.\.?/ ]] \
    || die "--client-keys-file must be an absolute path of letters, digits and _ . / -"
  [[ -f "$CLIENT_KEYS_FILE" && ! -L "$CLIENT_KEYS_FILE" ]] \
    || die "--client-keys-file must be an existing file (not a symlink)"
  [[ "$(stat -c %u "$CLIENT_KEYS_FILE")" =~ ^(0|$(id -u))$ ]] || die "--client-keys-file must be owned by $(id -un) or root"
  # 0600 for the user's own file; a root-owned file may also be group-readable (root:<user> 0640).
  key_mode=$((8#$(stat -c %a "$CLIENT_KEYS_FILE")))
  if [[ "$(stat -c %u "$CLIENT_KEYS_FILE")" == 0 ]]; then
    (( (key_mode & 8#037) == 0 )) || die "--client-keys-file (root-owned) must be mode 0640 or stricter"
  else
    (( (key_mode & 8#077) == 0 )) || die "--client-keys-file must be mode 0600"
  fi
  CLIENT_KEYS_DIR="$(dirname "$CLIENT_KEYS_FILE")"
  [[ "$(stat -c %u "$CLIENT_KEYS_DIR")" =~ ^(0|$(id -u))$ ]] || die "The folder of --client-keys-file must be owned by $(id -un) or root"
  check_key_folders "$CLIENT_KEYS_FILE" "0|$(id -u)"
  [[ -r "$CLIENT_KEYS_FILE" ]] || die "--client-keys-file must be readable by $(id -un) (root-owned: 0640 with a group $(id -un) is in)"
fi
for file in hermes_bridge.py bridge.py request_ledger.py agent_files.py client_keys.py kept_files.py; do
  install -m 0600 "$SOURCE_DIR/$file" "$APP_DIR/$file"
done
if [[ -n "$PROFILE_TOKENS" ]]; then
  # Per-profile scope replaces any bridge-wide credential, so no token reaches every profile.
  printf '# <profile> <sha256 of that profile'"'"'s bearer token>; managed by install-hermes.sh\n%s' "$PROFILE_TOKENS" \
    > "$CONF_DIR/profile-tokens.sha256"
  chmod 0600 "$CONF_DIR/profile-tokens.sha256"
  rm -f "$CONF_DIR/bridge.token.sha256"
  if [[ -f "$CONF_DIR/bridge.token" ]]; then shred -u "$CONF_DIR/bridge.token"; fi
  TOKEN_ENV="OPENBOT_BRIDGE_PROFILE_TOKENS_FILE=$CONF_DIR/profile-tokens.sha256"
elif [[ -n "$TOKEN_SHA256" ]]; then
  rm -f "$CONF_DIR/profile-tokens.sha256"
  printf '%s\n' "$TOKEN_SHA256" > "$CONF_DIR/bridge.token.sha256"
  chmod 0600 "$CONF_DIR/bridge.token.sha256"
  if [[ -f "$CONF_DIR/bridge.token" ]]; then shred -u "$CONF_DIR/bridge.token"; fi
  TOKEN_ENV="OPENBOT_BRIDGE_TOKEN_SHA256_FILE=$CONF_DIR/bridge.token.sha256"
else
  if [[ -n "$TOKEN_SOURCE" ]]; then
    [[ -f "$TOKEN_SOURCE" ]] || die "Token file does not exist"
    install -m 0600 "$TOKEN_SOURCE" "$CONF_DIR/bridge.token"
  elif [[ ! -s "$CONF_DIR/bridge.token" ]]; then
    "$PY" -E -s -c 'import secrets; print(secrets.token_urlsafe(48))' > "$CONF_DIR/bridge.token"
  fi
  chmod 0600 "$CONF_DIR/bridge.token"
  rm -f "$CONF_DIR/bridge.token.sha256" "$CONF_DIR/profile-tokens.sha256"
  TOKEN_ENV="OPENBOT_BRIDGE_TOKEN_FILE=$CONF_DIR/bridge.token"
fi

cat > "$UNIT_DIR/$UNIT" <<EOF
# Managed by agent-fabric install-hermes.sh. Additive: does not manage the Hermes gateway.
[Unit]
Description=Agent Fabric Hermes AG-UI bridge (additive; attaches to the running Hermes gateway)
After=hermes-gateway.service

[Service]
Type=simple
Environment=HERMES_HOME=$HERMES_HOME_DIR
Environment=HERMES_AGENT_DIR=$AGENT_DIR
Environment=HERMES_PROFILES=$PROFILES
Environment=OPENBOT_BRIDGE_HOST=$BIND
Environment=OPENBOT_BRIDGE_PORT=$PORT
Environment=$TOKEN_ENV
Environment=OPENBOT_BRIDGE_LEDGER_PATH=$STATE_DIR/ledger.sqlite3
Environment=OPENBOT_BRIDGE_TIMEOUT_SECONDS=$TIMEOUT_SECONDS
${CLIENT_KEYS_FILE:+Environment=OPENBOT_BRIDGE_CLIENT_KEYS_FILE=$CLIENT_KEYS_FILE}
Environment=HERMES_APPROVAL_WAIT_SECONDS=0
Environment=HERMES_ALLOW_NATIVE_ATTACH=0
Environment=HERMES_FOLLOW_PROFILE_CONFIG=1
${FILES_URL:+Environment=OPENBOT_FILES_URL=$FILES_URL}
ExecStart=$PY -E -s $APP_DIR/hermes_bridge.py
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
UMask=0077

[Install]
WantedBy=default.target
EOF
chmod 0600 "$UNIT_DIR/$UNIT"
systemctl --user daemon-reload
sha256sum "$APP_DIR"/*.py | sed "s#$APP_DIR/##"

if ((SKIP_START)); then
  printf 'Prepared. Start with: systemctl --user enable --now %s\n' "$UNIT"
  exit 0
fi
systemctl --user enable "$UNIT"
systemctl --user restart "$UNIT"
for _ in $(seq 1 20); do
  if curl -fsS -m 3 "http://$BIND:$PORT/health" >/dev/null 2>&1; then
    printf 'Agent Fabric Hermes bridge healthy on %s:%s. Rollback: bash install-hermes.sh --uninstall\n' "$BIND" "$PORT"
    exit 0
  fi
  sleep 1
done
systemctl --user disable --now "$UNIT" || true
die "Bridge did not become healthy; it was stopped and disabled (journalctl --user -u $UNIT)"
