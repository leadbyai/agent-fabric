#!/usr/bin/env bash
# Versioned installer for a side-by-side Herdr -> OpenBot gateway.
# Does NOT modify any existing Herdr session or openbot-herdr-pilot.service.
set -euo pipefail

RELEASE_VERSION="v0.7.0-rc4"
RELEASE_URL="https://raw.githubusercontent.com/leadbyai/agent-fabric/${RELEASE_VERSION}"
BRIDGE_SHA256="e762ad23d99fea1fb358d9c7ba95e35b453e96394b88a512e826ae481d3330bc"
LEDGER_SHA256="c3a940080d419f264d7067e02b9747d1dd2838327b3985c629daa6ec11738790"
MODEL_SHA256="3a97e9ff84c9662091851e481fc79da00e6c805fc20bb3465928b1f0a686ed52"
# OpenBot activity line and browser (activity_line.py, herdr_browser.py, openbot_browser_cli.py), and the
# reply fallback from the agent's own transcript (transcript_reply.py), and files an agent hands back
# through OpenBot (agent_files.py), and answering a pane's question from the owner's chat when switched
# on (question_answer.py, off by default).
EXTRA_MODULES=(activity_line.py agent_files.py herdr_browser.py openbot_browser_cli.py transcript_reply.py client_keys.py question_answer.py kept_files.py)
declare -A EXTRA_SHA256=(
  [activity_line.py]="63bfe3b211fe42794e6bf84780b82f6760a045f0be6969fbb6a61f39b69e549f"
  [agent_files.py]="ce99604e69d5a8b63587632c4a7e4010e4e6302ac0908f18ccecb40d73386a22"
  [herdr_browser.py]="c2fd95f826bbfc608d7e270a7f60e1244a3bf6c9f05aab09984b5743f5367573"
  [openbot_browser_cli.py]="f095971783a6f8810a1091c93d8dd5a92177a0bec4a737e67d8b4732410eddf5"
  [transcript_reply.py]="7f53fcdcde9be851f8b0e4f21f7118a7212d343c015d335c38fd62abc559c0bc"
  [client_keys.py]="96b64f1b93d0d4efd1033dfd7807aa1c830b8c4ad93cfc75bffeed82017ffe28"
  [question_answer.py]="ed8a6c558db5edc770cb763d0bf907a66ad04ebc8db3278c0a90ac90ebd6b7f4"
  [kept_files.py]="5b26008676d02b2d2a1218b101c674209de744317853f16b66c1a27c5f87e29e"
)
RUN_USER=""
HERDR_SESSIONS=""
UPLOAD_ROOTS=""
LEGACY_TARGET=""
LEGACY_WORKDIR=""
TOKEN_SOURCE=""
GATEWAY_PORT="8766"
BUSY_WAIT_SECONDS="0"
RECOVERY_SECONDS="0"
SOURCE_DIR=""
PUBLIC_ORIGIN=""
ARTIFACT_MODE="inline"
SKIP_START=0
BIND_HOST="127.0.0.1"
TOKEN_SHA256=""
ROUTE_HASHES=()
ROUTE_TOKENS_ONLY=0
EXPECT_BRIDGE_SHA256=""
EXPECT_LEDGER_SHA256=""
EXPECT_EXTRA=()
DENY_SESSIONS=""
DISCOVERY_SHA256=""
VERIFY_TOKEN_FILE=""
OPENBOT_BROWSER_URL=""
CLIENT_KEYS_FILE=""
INSTANCE=""

usage() {
  printf 'Usage: sudo bash install.sh --user USER --sessions NAME[,NAME] --roots DIR[:DIR] [--artifact-mode inline|signed_url --public-origin https://AGENT-HOST] [--legacy-target NAME --legacy-workdir DIR] [--token-file PATH] [--port 8766] [--busy-wait-seconds 600] [--recovery-seconds 600] [--source-dir DIR [--expect-bridge-sha256 HEX] [--expect-ledger-sha256 HEX] [--expect-extra-sha256 MODULE.py=HEX ...]] [--bind 127.0.0.1|TAILSCALE-IP] [--token-file PATH | --token-sha256 HEX] [--route-token-sha256 SESSION/PANE=HEX ... [--route-tokens-only]] [--sessions auto --deny-sessions NAME[,NAME]] [--discovery-token-sha256 HEX] [--openbot-browser-url https://OPENBOT-HOST/api/agent-fabric/browser] [--client-keys-file /etc/agent-fabric/client-keys/herdr.sha256] [--instance NAME] [--no-start]\n'
}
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

# Backend choice. herdr (default) is the unchanged Herdr gateway install below.
#   --backend hermes  delegates to install-hermes.sh (run as the Hermes user, no sudo); every other
#                     option is passed through unchanged.
#   --backend both    runs the Herdr install, then install-hermes.sh as --user with the options
#                     given as --hermes-<option> (e.g. --hermes-profiles NAME --hermes-bind IP).
BACKEND="herdr"
HERMES_ARGS=()
REST_ARGS=()
while (($#)); do
  case "$1" in
    --backend) (($# >= 2)) || die "Missing value for --backend"; BACKEND="$2"; shift 2 ;;
    --hermes-no-start|--hermes-uninstall) HERMES_ARGS+=("--${1#--hermes-}"); shift ;;
    --hermes-*) (($# >= 2)) || die "Missing value for $1"; HERMES_ARGS+=("--${1#--hermes-}" "$2"); shift 2 ;;
    *) REST_ARGS+=("$1"); shift ;;
  esac
done
set -- ${REST_ARGS[@]+"${REST_ARGS[@]}"}
HERMES_INSTALLER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/install-hermes.sh"
case "$BACKEND" in
  herdr) ((${#HERMES_ARGS[@]} == 0)) || die "--hermes-* options need --backend both" ;;
  hermes)
    [[ -f "$HERMES_INSTALLER" ]] || die "install-hermes.sh not found next to install.sh"
    exec bash "$HERMES_INSTALLER" "$@" ;;
  both) [[ -f "$HERMES_INSTALLER" ]] || die "install-hermes.sh not found next to install.sh" ;;
  *) die "--backend must be herdr, hermes or both" ;;
esac

while (($#)); do
  case "$1" in
    --user|--sessions|--roots|--legacy-target|--legacy-workdir|--token-file|--port|--busy-wait-seconds|--recovery-seconds|--source-dir|--public-origin|--artifact-mode|--bind|--token-sha256|--route-token-sha256|--expect-bridge-sha256|--expect-ledger-sha256|--expect-extra-sha256|--deny-sessions|--discovery-token-sha256|--verify-token-file|--openbot-browser-url|--client-keys-file|--instance)
      (($# >= 2)) || die "Missing value for $1"
      case "$1" in
        --user) RUN_USER="$2" ;;
        --sessions) HERDR_SESSIONS="$2" ;;
        --roots) UPLOAD_ROOTS="$2" ;;
        --legacy-target) LEGACY_TARGET="$2" ;;
        --legacy-workdir) LEGACY_WORKDIR="$2" ;;
        --token-file) TOKEN_SOURCE="$2" ;;
        --port) GATEWAY_PORT="$2" ;;
        --busy-wait-seconds) BUSY_WAIT_SECONDS="$2" ;;
        --openbot-browser-url) OPENBOT_BROWSER_URL="$2" ;;
        --client-keys-file) CLIENT_KEYS_FILE="$2" ;;
        --recovery-seconds) RECOVERY_SECONDS="$2" ;;
        --source-dir) SOURCE_DIR="$2" ;;
        --public-origin) PUBLIC_ORIGIN="$2" ;;
        --artifact-mode) ARTIFACT_MODE="$2" ;;
        --bind) BIND_HOST="$2" ;;
        --token-sha256) TOKEN_SHA256="$2" ;;
        --route-token-sha256) ROUTE_HASHES+=("$2") ;;
        --expect-bridge-sha256) EXPECT_BRIDGE_SHA256="$2" ;;
        --expect-ledger-sha256) EXPECT_LEDGER_SHA256="$2" ;;
        --expect-extra-sha256) EXPECT_EXTRA+=("$2") ;;
        --deny-sessions) DENY_SESSIONS="$2" ;;
        --discovery-token-sha256) DISCOVERY_SHA256="$2" ;;
        --verify-token-file) VERIFY_TOKEN_FILE="$2" ;;
        --instance) INSTANCE="$2" ;;
      esac
      shift 2 ;;
    --no-start) SKIP_START=1; shift ;;
    --route-tokens-only) ROUTE_TOKENS_ONLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage; die "Unknown option: $1" ;;
  esac
done

[[ $EUID -eq 0 ]] || die "Run with sudo"
[[ "$RUN_USER" =~ ^[a-z_][a-z0-9_-]*$ ]] || die "Specify a valid --user"
id -u "$RUN_USER" >/dev/null 2>&1 || die "User $RUN_USER does not exist"
[[ "$GATEWAY_PORT" =~ ^[0-9]{4,5}$ ]] || die "Invalid port"
# A named instance is a second gateway beside the default one (for example for another user's Herdr):
# its own unit, code, config and state paths, so installing it never touches the default gateway.
[[ -z "$INSTANCE" || "$INSTANCE" =~ ^[a-z][a-z0-9-]{0,30}$ ]] || die "--instance must be lowercase letters, digits and dashes (at most 31), starting with a letter"
((GATEWAY_PORT >= 1024 && GATEWAY_PORT <= 65535)) || die "Invalid port"
[[ "$BUSY_WAIT_SECONDS" =~ ^[0-9]{1,4}$ ]] || die "Invalid busy wait"
[[ "$RECOVERY_SECONDS" =~ ^[0-9]{1,4}$ ]] || die "Invalid recovery wait"
((BUSY_WAIT_SECONDS <= 3600 && RECOVERY_SECONDS <= 3600)) || die "Waits must be at most 3600 seconds"
[[ "$HERDR_SESSIONS" =~ ^[A-Za-z0-9_-]+(,[A-Za-z0-9_-]+)*$ ]] || die "Invalid --sessions"
if [[ -n "$CLIENT_KEYS_FILE" ]]; then
  # Named keys for apps other than OpenBot (client_keys.py). Read in place, so edits apply without a
  # restart: root-owned, not group/other-writable, and readable by the gateway's user.
  [[ "$CLIENT_KEYS_FILE" =~ ^/[A-Za-z0-9_./-]+$ && ! "$CLIENT_KEYS_FILE/" =~ /\.\.?/ ]] \
    || die "--client-keys-file must be an absolute path of letters, digits and _ . / -"
  [[ -f "$CLIENT_KEYS_FILE" && ! -L "$CLIENT_KEYS_FILE" ]] \
    || die "--client-keys-file must be an existing file (not a symlink)"
  [[ "$(stat -c %u "$CLIENT_KEYS_FILE")" == 0 ]] || die "--client-keys-file must be owned by root"
  (( (8#$(stat -c %a "$CLIENT_KEYS_FILE") & 8#022) == 0 )) || die "--client-keys-file must not be group/other-writable"
  # Its folder too: the gateway re-checks both at every load and refuses anything else.
  CLIENT_KEYS_DIR="$(dirname "$CLIENT_KEYS_FILE")"
  [[ "$(stat -c %u "$CLIENT_KEYS_DIR")" == 0 ]] || die "The folder of --client-keys-file must be owned by root"
  # The gateway runs with PrivateTmp=true: a key file under /tmp or /var/tmp would be invisible to it.
  [[ "$CLIENT_KEYS_FILE" != /tmp/* && "$CLIENT_KEYS_FILE" != /var/tmp/* ]] \
    || die "--client-keys-file must not be under /tmp or /var/tmp (the gateway has its own private /tmp)"
  check_key_folders "$CLIENT_KEYS_FILE" "0"
  runuser -u "$RUN_USER" -- test -r "$CLIENT_KEYS_FILE" || die "--client-keys-file must be readable by $RUN_USER"
fi
[[ -z "$DENY_SESSIONS" || "$DENY_SESSIONS" =~ ^[A-Za-z0-9_-]+(,[A-Za-z0-9_-]+)*$ ]] || die "Invalid --deny-sessions"
if [[ "$HERDR_SESSIONS" == auto ]]; then
  [[ -z "$LEGACY_TARGET" ]] || die "--legacy-target cannot be combined with --sessions auto"
fi
[[ -z "$DISCOVERY_SHA256" || "$DISCOVERY_SHA256" =~ ^[0-9a-f]{64}$ ]] || die "--discovery-token-sha256 must be 64 lowercase hex characters"
[[ -z "$VERIFY_TOKEN_FILE" || ( -f "$VERIFY_TOKEN_FILE" && -s "$VERIFY_TOKEN_FILE" ) ]] || die "--verify-token-file must be a non-empty file"
if [[ "$HERDR_SESSIONS" == auto || -n "$DISCOVERY_SHA256" ]]; then
  [[ -n "$VERIFY_TOKEN_FILE" ]] || die "--sessions auto / --discovery-token-sha256 need --verify-token-file (a token the new gateway must accept for GET /agents)"
fi
[[ -n "$UPLOAD_ROOTS" && "$UPLOAD_ROOTS" =~ ^[A-Za-z0-9_./,:-]+$ ]] || die "Invalid --roots"
[[ -z "$LEGACY_TARGET" || "$LEGACY_TARGET" =~ ^([a-z][a-z0-9_-]{0,31}|w[0-9A-Za-z]+:p[0-9A-Za-z]+)$ ]] || die "Invalid legacy target"
[[ -z "$LEGACY_WORKDIR" || "$LEGACY_WORKDIR" =~ ^[A-Za-z0-9_./-]+$ ]] || die "Invalid legacy workdir"
[[ -z "$LEGACY_TARGET" || -n "$LEGACY_WORKDIR" ]] || die "Specify --legacy-workdir with --legacy-target"
[[ -z "$LEGACY_WORKDIR" || -n "$LEGACY_TARGET" ]] || die "Specify --legacy-target with --legacy-workdir"
[[ -z "$TOKEN_SOURCE" || -f "$TOKEN_SOURCE" ]] || die "Token file does not exist"
[[ -z "$PUBLIC_ORIGIN" || "$PUBLIC_ORIGIN" =~ ^https://[A-Za-z0-9.-]+(:[0-9]{2,5})?$ ]] || die "--public-origin must be a bare HTTPS origin"
[[ "$ARTIFACT_MODE" = "inline" || "$ARTIFACT_MODE" = "signed_url" ]] || die "--artifact-mode must be inline or signed_url"
[[ "$ARTIFACT_MODE" != "signed_url" || -n "$PUBLIC_ORIGIN" ]] || die "signed_url mode requires --public-origin"
command -v curl >/dev/null || die "curl required"
command -v systemctl >/dev/null || die "systemd required"
# Bind: loopback (behind a private tunnel) or this host's own Tailscale (100.64.0.0/10) address.
if [[ "$BIND_HOST" != "127.0.0.1" ]]; then
  [[ "$BIND_HOST" =~ ^100\.([0-9]{1,3})\.[0-9]{1,3}\.[0-9]{1,3}$ ]] && (( BASH_REMATCH[1] >= 64 && BASH_REMATCH[1] <= 127 )) \
    || die "--bind must be 127.0.0.1 or a Tailscale 100.64.0.0/10 address"
  ip -o -4 addr show | awk '{print $4}' | cut -d/ -f1 | grep -qx "$BIND_HOST" || die "--bind $BIND_HOST is not an address of this host"
fi
APP_BASE="/opt/openbot-herdr-bridge"
CONF_BASE="/etc/openbot-herdr-bridge"
STATE_BASE="/var/lib/openbot-herdr-gateway"
UNIT_DIR="/etc/systemd/system"
SERVICE_NAME="openbot-herdr-gateway${INSTANCE:+-$INSTANCE}"
APP_DIR="$APP_BASE${INSTANCE:+-$INSTANCE}"
CONF_DIR="$CONF_BASE${INSTANCE:+-$INSTANCE}"
STATE_DIR="$STATE_BASE${INSTANCE:+-$INSTANCE}"
ARTIFACT_DIR="$STATE_DIR/artifacts"
UNIT_FILE="$UNIT_DIR/$SERVICE_NAME.service"
# Two gateways on one address and port would fight for it: refuse a port another installed instance uses.
for other in "$CONF_BASE"/config.env "$CONF_BASE"-*/config.env; do
  [[ -f "$other" && "$other" != "$CONF_DIR/config.env" ]] || continue
  other_port="$(sed -n 's/^OPENBOT_BRIDGE_PORT=//p' "$other" | tail -n 1)"
  other_host="$(sed -n 's/^OPENBOT_BRIDGE_HOST=//p' "$other" | tail -n 1)"
  if [[ "$other_port" == "$GATEWAY_PORT" && ( "$other_host" == "$BIND_HOST" || "$other_host" == 0.0.0.0 || "$BIND_HOST" == 0.0.0.0 ) ]]; then
    die "Port $GATEWAY_PORT on $BIND_HOST is already used by the gateway configured in $other"
  fi
done
# Credentials: the bridge-wide token file (default), a bridge-wide SHA-256, or per-agent SHA-256s.
[[ -z "$TOKEN_SHA256" || "$TOKEN_SHA256" =~ ^[0-9a-f]{64}$ ]] || die "--token-sha256 must be 64 lowercase hex characters"
# One bridge-wide credential at most (--token-file or --token-sha256); route tokens may sit beside it.
(( (${#TOKEN_SOURCE} > 0) + (${#TOKEN_SHA256} > 0) <= 1 )) || die "Use --token-file or --token-sha256, not both"
# Route tokens alone used to replace the bridge-wide token and shred its file. Never do that silently:
# an existing bridge token stays unless the operator passes --route-tokens-only to drop it on purpose.
if ((${#ROUTE_HASHES[@]})) && [[ -z "$TOKEN_SOURCE" && -z "$TOKEN_SHA256" ]]; then
  if [[ -f "$CONF_DIR/bridge.token" ]] && ((ROUTE_TOKENS_ONLY == 0)); then
    die "--route-token-sha256 without --token-file would remove the existing bridge-wide token. Pass --token-file $CONF_DIR/bridge.token to keep it beside the route tokens, or --route-tokens-only to drop it"
  fi
fi
ROUTE_TOKENS=""
if ((${#ROUTE_HASHES[@]})); then
  declare -A seen_route=() seen_hash=()
  for entry in "${ROUTE_HASHES[@]}"; do
    [[ "$entry" =~ ^([A-Za-z0-9][A-Za-z0-9_-]{0,63})/(w[0-9A-Za-z]+:p[0-9A-Za-z]+)=([0-9a-f]{64})$ ]] \
      || die "--route-token-sha256 must be SESSION/PANE=<64 lowercase hex>"
    route="${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"; digest="${BASH_REMATCH[3]}"
    [[ "$HERDR_SESSIONS" == auto || ",$HERDR_SESSIONS," == *",${BASH_REMATCH[1]},"* ]] || die "--route-token-sha256 names a session that is not in --sessions"
    [[ ",$DENY_SESSIONS," != *",${BASH_REMATCH[1]},"* ]] || die "--route-token-sha256 names a denied session"
    [[ -z "${seen_route[$route]:-}" ]] || die "--route-token-sha256 given twice for one route"
    [[ -z "${seen_hash[$digest]:-}" ]] || die "The same token hash is given for two routes"
    [[ "$digest" != "$DISCOVERY_SHA256" ]] || die "The discovery token must differ from every agent token"
    seen_route[$route]=1; seen_hash[$digest]=1
    ROUTE_TOKENS+="$route $digest"$'\n'
  done
fi
[[ -z "$EXPECT_BRIDGE_SHA256" || "$EXPECT_BRIDGE_SHA256" =~ ^[0-9a-f]{64}$ ]] || die "--expect-bridge-sha256 must be 64 lowercase hex characters"
[[ -z "$EXPECT_BRIDGE_SHA256" || -n "$SOURCE_DIR" ]] || die "--expect-bridge-sha256 needs --source-dir"
[[ -n "$EXPECT_BRIDGE_SHA256" ]] && BRIDGE_SHA256="$EXPECT_BRIDGE_SHA256"
# A reviewed request_ledger.py other than the release's (e.g. the fixed file-handle build b1359fbc...).
[[ -z "$EXPECT_LEDGER_SHA256" || "$EXPECT_LEDGER_SHA256" =~ ^[0-9a-f]{64}$ ]] || die "--expect-ledger-sha256 must be 64 lowercase hex characters"
[[ -z "$EXPECT_LEDGER_SHA256" || -n "$SOURCE_DIR" ]] || die "--expect-ledger-sha256 needs --source-dir"
[[ -n "$EXPECT_LEDGER_SHA256" ]] && LEDGER_SHA256="$EXPECT_LEDGER_SHA256"
# A reviewed module other than this installer's table (MODULE=<sha256>), from --source-dir only.
for entry in "${EXPECT_EXTRA[@]}"; do
  [[ "$entry" =~ ^([a-z_]+\.py)=([0-9a-f]{64})$ ]] || die "--expect-extra-sha256 must be MODULE.py=<64 lowercase hex>"
  [[ -n "${EXTRA_SHA256[${BASH_REMATCH[1]}]:-}" ]] || die "--expect-extra-sha256 names an unknown module: ${BASH_REMATCH[1]}"
  [[ -n "$SOURCE_DIR" ]] || die "--expect-extra-sha256 needs --source-dir"
  EXTRA_SHA256[${BASH_REMATCH[1]}]="${BASH_REMATCH[2]}"
done
[[ -z "$DISCOVERY_SHA256" || "$DISCOVERY_SHA256" != "$TOKEN_SHA256" ]] || die "The discovery token must differ from the bridge-wide token"
[[ -z "$OPENBOT_BROWSER_URL" || "$OPENBOT_BROWSER_URL" =~ ^(https://[A-Za-z0-9.-]+(:[0-9]+)?|http://(127\.0\.0\.1|100\.[0-9.]+|10\.[0-9.]+|192\.168\.[0-9.]+)(:[0-9]+)?)/[A-Za-z0-9/_.-]*$ ]] \
  || die "--openbot-browser-url must be OpenBot's https browser route (or http to a private address)"

IFS=: read -r -a root_list <<< "$UPLOAD_ROOTS"
for path in "${root_list[@]}"; do
  [[ "$path" = /* && -d "$path" ]] || die "Upload root must be an existing absolute directory: $path"
done
if [[ -n "$LEGACY_WORKDIR" ]]; then
  [[ "$LEGACY_WORKDIR" = /* && -d "$LEGACY_WORKDIR" ]] || die "Legacy workdir must exist"
fi

RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
[[ -d "$RUN_HOME" ]] || die "No home directory for $RUN_USER"
HERDR_EXEC="$RUN_HOME/.local/bin/herdr"
[[ -x "$HERDR_EXEC" ]] || die "Herdr binary not executable at $HERDR_EXEC"
if [[ -n "$SOURCE_DIR" ]]; then
  [[ -f "$SOURCE_DIR/bridge.py" ]] || die "Missing bridge.py in source directory"
  [[ -f "$SOURCE_DIR/request_ledger.py" ]] || die "Missing request_ledger.py in source directory"
  [[ -f "$SOURCE_DIR/model_control.py" ]] || die "Missing model_control.py in source directory"
  for module in "${EXTRA_MODULES[@]}"; do
    [[ -f "$SOURCE_DIR/$module" ]] || die "Missing $module in source directory"
  done
fi

[[ ! -L "$APP_DIR" && ! -L "$CONF_DIR" && ! -L "$STATE_DIR" && ! -L "$UNIT_FILE" ]] || die "Managed destination cannot be a symlink"
if [[ -f "$UNIT_FILE" ]] && ! grep -q 'Managed by openbot-herdr-bridge installer' "$UNIT_FILE"; then
  die "Unmanaged service already exists at $UNIT_FILE"
fi
if [[ -d "$APP_DIR" && ! -f "$APP_DIR/bridge.py" ]]; then
  die "Unexpected contents at $APP_DIR; refusing to overwrite"
fi

install -d -m 0755 "$APP_DIR"
install -d -m 0700 "$CONF_DIR"
install -d -o "$RUN_USER" -g "$(id -gn "$RUN_USER")" -m 0700 "$STATE_DIR"
install -d -o "$RUN_USER" -g "$(id -gn "$RUN_USER")" -m 0700 "$ARTIFACT_DIR"
TEMP_FILE="$(mktemp "$APP_DIR/.bridge.py.XXXXXX")"
TEMP_LEDGER="$(mktemp "$APP_DIR/.request_ledger.py.XXXXXX")"
TEMP_MODEL="$(mktemp "$APP_DIR/.model_control.py.XXXXXX")"
TEMP_EXTRA="$(mktemp -d "$APP_DIR/.extra.XXXXXX")"
trap 'test ! -e "$TEMP_FILE" || rm -f -- "$TEMP_FILE"; test ! -e "$TEMP_LEDGER" || rm -f -- "$TEMP_LEDGER"; test ! -e "$TEMP_MODEL" || rm -f -- "$TEMP_MODEL"; test ! -e "$TEMP_EXTRA" || rm -rf -- "$TEMP_EXTRA"' EXIT
if [[ -n "$SOURCE_DIR" ]]; then
  cp -- "$SOURCE_DIR/bridge.py" "$TEMP_FILE"
  cp -- "$SOURCE_DIR/request_ledger.py" "$TEMP_LEDGER"
  cp -- "$SOURCE_DIR/model_control.py" "$TEMP_MODEL"
  for module in "${EXTRA_MODULES[@]}"; do cp -- "$SOURCE_DIR/$module" "$TEMP_EXTRA/$module"; done
else
  command -v curl >/dev/null || die "curl required"
  curl --proto '=https' --tlsv1.2 -fsSL --retry 3 --max-time 30 \
    "$RELEASE_URL/bridge.py" -o "$TEMP_FILE"
  curl --proto '=https' --tlsv1.2 -fsSL --retry 3 --max-time 30 \
    "$RELEASE_URL/request_ledger.py" -o "$TEMP_LEDGER"
  curl --proto '=https' --tlsv1.2 -fsSL --retry 3 --max-time 30 \
    "$RELEASE_URL/model_control.py" -o "$TEMP_MODEL"
  for module in "${EXTRA_MODULES[@]}"; do
    curl --proto '=https' --tlsv1.2 -fsSL --retry 3 --max-time 30 \
      "$RELEASE_URL/$module" -o "$TEMP_EXTRA/$module"
  done
fi
for module in "${EXTRA_MODULES[@]}"; do
  printf '%s  %s\n' "${EXTRA_SHA256[$module]}" "$TEMP_EXTRA/$module" | sha256sum -c - >/dev/null \
    || die "$module SHA256 mismatch"
done

if [[ "$BRIDGE_SHA256" != __BRIDGE_SHA256__ && "$LEDGER_SHA256" != __LEDGER_SHA256__ &&
      "$MODEL_SHA256" != __MODEL_SHA256__ ]]; then
  printf '%s  %s\n' "$BRIDGE_SHA256" "$TEMP_FILE" | sha256sum -c - >/dev/null || die "Bridge SHA256 mismatch"
  printf '%s  %s\n' "$LEDGER_SHA256" "$TEMP_LEDGER" | sha256sum -c - >/dev/null || die "Ledger SHA256 mismatch"
  printf '%s  %s\n' "$MODEL_SHA256" "$TEMP_MODEL" | sha256sum -c - >/dev/null || die "Model control SHA256 mismatch"
elif [[ -z "$SOURCE_DIR" ]]; then
  die "Release checksum not finalized; use a signed release or --source-dir"
fi
python3 -m py_compile "$TEMP_FILE" "$TEMP_LEDGER" "$TEMP_MODEL" "${EXTRA_MODULES[@]/#/$TEMP_EXTRA/}" \
  || die "Gateway code did not compile"
BACKUP_STAMP="$(date -u +%Y%m%dT%H%M%SZ)-$$"
if [[ -f "$APP_DIR/bridge.py" ]]; then
  cp -p -- "$APP_DIR/bridge.py" "$APP_DIR/bridge.py.bak.$BACKUP_STAMP"
fi
if [[ -f "$APP_DIR/request_ledger.py" ]]; then
  cp -p -- "$APP_DIR/request_ledger.py" "$APP_DIR/request_ledger.py.bak.$BACKUP_STAMP"
fi
if [[ -f "$APP_DIR/model_control.py" ]]; then
  cp -p -- "$APP_DIR/model_control.py" "$APP_DIR/model_control.py.bak.$BACKUP_STAMP"
fi
install -m 0755 "$TEMP_FILE" "$APP_DIR/bridge.py"
install -m 0644 "$TEMP_LEDGER" "$APP_DIR/request_ledger.py"
install -m 0644 "$TEMP_MODEL" "$APP_DIR/model_control.py"
for module in "${EXTRA_MODULES[@]}"; do
  [[ ! -f "$APP_DIR/$module" ]] || cp -p -- "$APP_DIR/$module" "$APP_DIR/$module.bak.$BACKUP_STAMP"
  mode=0644; [[ "$module" != openbot_browser_cli.py ]] || mode=0755
  install -m "$mode" "$TEMP_EXTRA/$module" "$APP_DIR/$module"
done

CREDENTIAL_ENV='OPENBOT_BRIDGE_TOKEN_FILE=%d/bridge.token'
CREDENTIAL_LOAD="bridge.token:$CONF_DIR/bridge.token"
if [[ -n "$ROUTE_TOKENS" && ( -n "$TOKEN_SOURCE" || -n "$TOKEN_SHA256" ) ]]; then
  # A bridge-wide credential with per-agent route tokens beside it.
  printf '# <session>/<pane> <sha256 of that agent'"'"'s bearer token>; managed by install.sh\n%s' "$ROUTE_TOKENS" \
    > "$CONF_DIR/route-tokens.sha256"
  chmod 0600 "$CONF_DIR/route-tokens.sha256"
  if [[ -n "$TOKEN_SHA256" ]]; then
    printf '%s\n' "$TOKEN_SHA256" > "$CONF_DIR/bridge.token.sha256"
    chmod 0600 "$CONF_DIR/bridge.token.sha256"
    if [[ -f "$CONF_DIR/bridge.token" ]]; then shred -u "$CONF_DIR/bridge.token"; fi
    CREDENTIAL_ENV='OPENBOT_BRIDGE_TOKEN_SHA256_FILE=%d/bridge.token.sha256'
    CREDENTIAL_LOAD="bridge.token.sha256:$CONF_DIR/bridge.token.sha256"
  else
    # The named token file may already be the installed one; copying it onto itself is a no-op.
    if [[ "$(readlink -f -- "$TOKEN_SOURCE")" != "$(readlink -f -- "$CONF_DIR/bridge.token")" ]]; then
      install -m 0600 "$TOKEN_SOURCE" "$CONF_DIR/bridge.token"
    fi
    [[ $(wc -c < "$CONF_DIR/bridge.token") -ge 24 ]] || die "Bridge-wide bearer token too short"
    rm -f "$CONF_DIR/bridge.token.sha256"
  fi
  CREDENTIAL_ENV+=$'\n'"Environment=OPENBOT_BRIDGE_ROUTE_TOKENS_FILE=%d/route-tokens.sha256"
  CREDENTIAL_LOAD+=$'\n'"LoadCredential=route-tokens.sha256:$CONF_DIR/route-tokens.sha256"
elif [[ -n "$ROUTE_TOKENS" || -n "$TOKEN_SHA256" ]]; then
  # Hash-only: the gateway never holds a bearer token; any old token file is removed.
  if [[ -n "$ROUTE_TOKENS" ]]; then
    printf '# <session>/<pane> <sha256 of that agent'"'"'s bearer token>; managed by install.sh\n%s' "$ROUTE_TOKENS" \
      > "$CONF_DIR/route-tokens.sha256"
    chmod 0600 "$CONF_DIR/route-tokens.sha256"
    rm -f "$CONF_DIR/bridge.token.sha256"
    CREDENTIAL_ENV='OPENBOT_BRIDGE_ROUTE_TOKENS_FILE=%d/route-tokens.sha256'
    CREDENTIAL_LOAD="route-tokens.sha256:$CONF_DIR/route-tokens.sha256"
  else
    printf '%s\n' "$TOKEN_SHA256" > "$CONF_DIR/bridge.token.sha256"
    chmod 0600 "$CONF_DIR/bridge.token.sha256"
    rm -f "$CONF_DIR/route-tokens.sha256"
    CREDENTIAL_ENV='OPENBOT_BRIDGE_TOKEN_SHA256_FILE=%d/bridge.token.sha256'
    CREDENTIAL_LOAD="bridge.token.sha256:$CONF_DIR/bridge.token.sha256"
  fi
  if [[ -f "$CONF_DIR/bridge.token" ]]; then shred -u "$CONF_DIR/bridge.token"; fi
else
  rm -f "$CONF_DIR/route-tokens.sha256"
  if [[ -n "$TOKEN_SOURCE" ]] && [[ "$(readlink -f -- "$TOKEN_SOURCE")" != "$(readlink -f -- "$CONF_DIR/bridge.token")" ]]; then
    install -m 0600 "$TOKEN_SOURCE" "$CONF_DIR/bridge.token"
  elif [[ ! -f "$CONF_DIR/bridge.token" ]]; then
    python3 -c 'import secrets,sys;sys.stdout.write(secrets.token_urlsafe(48)+"\n")' > "$CONF_DIR/bridge.token"
    chmod 0600 "$CONF_DIR/bridge.token"
  fi
  [[ $(wc -c < "$CONF_DIR/bridge.token") -ge 24 ]] || die "Existing bearer token too short"
fi

DISCOVERY_UNIT_LINES=""
if [[ -n "$DISCOVERY_SHA256" ]]; then
  printf '%s\n' "$DISCOVERY_SHA256" > "$CONF_DIR/discovery-token.sha256"
  chmod 0600 "$CONF_DIR/discovery-token.sha256"
  DISCOVERY_UNIT_LINES=$'\nEnvironment=OPENBOT_BRIDGE_DISCOVERY_TOKEN_SHA256_FILE=%d/discovery-token.sha256'
  DISCOVERY_UNIT_LINES+=$'\n'"LoadCredential=discovery-token.sha256:$CONF_DIR/discovery-token.sha256"
else
  rm -f "$CONF_DIR/discovery-token.sha256"
fi
CONFIG_TEMP="$(mktemp "$CONF_DIR/.config.env.XXXXXX")"
trap 'test ! -e "$CONFIG_TEMP" || rm -f -- "$CONFIG_TEMP"; test ! -e "$TEMP_FILE" || rm -f -- "$TEMP_FILE"; test ! -e "$TEMP_LEDGER" || rm -f -- "$TEMP_LEDGER"; test ! -e "$TEMP_MODEL" || rm -f -- "$TEMP_MODEL"' EXIT
if [[ -f "$CONF_DIR/config.env" ]]; then
  cp -p -- "$CONF_DIR/config.env" "$CONF_DIR/config.env.bak.$BACKUP_STAMP"
fi
if [[ -f "$UNIT_FILE" ]]; then
  cp -p -- "$UNIT_FILE" "$UNIT_FILE.bak.$BACKUP_STAMP"
fi
{
  printf 'HERDR_SESSIONS=%s\n' "$HERDR_SESSIONS"
  # Auto mode writes no HERDR_SESSION line: an empty value breaks session-less Herdr calls.
  [[ "$HERDR_SESSIONS" == auto ]] || printf 'HERDR_SESSION=%s\n' "${HERDR_SESSIONS%%,*}"
  [[ -z "$DENY_SESSIONS" ]] || printf 'HERDR_SESSIONS_DENY=%s\n' "$DENY_SESSIONS"
  printf 'HERDR_AGENT_TARGET=%s\n' "$LEGACY_TARGET"
  printf 'HERDR_BIN=%s\n' "$HERDR_EXEC"
  printf 'OPENBOT_BRIDGE_PORT=%s\n' "$GATEWAY_PORT"
  printf 'OPENBOT_BRIDGE_ALLOWED_ROOTS=%s\n' "$UPLOAD_ROOTS"
  printf 'OPENBOT_BRIDGE_WORKDIR=%s\n' "$LEGACY_WORKDIR"
  printf 'OPENBOT_BRIDGE_HOST=%s\n' "$BIND_HOST"
  printf 'OPENBOT_BRIDGE_BUSY_WAIT_SECONDS=%s\n' "$BUSY_WAIT_SECONDS"
  printf 'OPENBOT_BRIDGE_RECOVERY_SECONDS=%s\n' "$RECOVERY_SECONDS"
  printf 'OPENBOT_BRIDGE_ARTIFACT_DIR=%s\n' "$ARTIFACT_DIR"
  printf 'OPENBOT_BRIDGE_ARTIFACT_MODE=%s\n' "$ARTIFACT_MODE"
  printf 'OPENBOT_BRIDGE_PUBLIC_ORIGIN=%s\n' "$PUBLIC_ORIGIN"
  [[ -z "$OPENBOT_BROWSER_URL" ]] || printf 'OPENBOT_BROWSER_CALLBACK_URL=%s\n' "$OPENBOT_BROWSER_URL"
  [[ -z "$CLIENT_KEYS_FILE" ]] || printf 'OPENBOT_BRIDGE_CLIENT_KEYS_FILE=%s\n' "$CLIENT_KEYS_FILE"
  if (( BUSY_WAIT_SECONDS > 0 || RECOVERY_SECONDS > 0 )); then
    printf 'OPENBOT_BRIDGE_LEDGER_PATH=%s/requests.sqlite3\n' "$STATE_DIR"
  fi
} > "$CONFIG_TEMP"
install -m 0600 "$CONFIG_TEMP" "$CONF_DIR/config.env"

cat > "$UNIT_FILE" <<EOF
# Managed by openbot-herdr-bridge installer ($RELEASE_VERSION)
[Unit]
Description=OpenBot multi-agent Herdr gateway${INSTANCE:+ ($INSTANCE)}
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$RUN_HOME
EnvironmentFile=$CONF_DIR/config.env
Environment=$CREDENTIAL_ENV
LoadCredential=$CREDENTIAL_LOAD$DISCOVERY_UNIT_LINES
ExecStart=/usr/bin/python3 $APP_DIR/bridge.py
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
StateDirectory=${STATE_DIR##*/}
StateDirectoryMode=0700

[Install]
WantedBy=multi-user.target
EOF
chmod 0644 "$UNIT_FILE"
systemctl daemon-reload
if ((SKIP_START == 0)); then
  systemctl enable "$SERVICE_NAME.service"
  systemctl restart "$SERVICE_NAME.service"
  HEALTHY=0
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    if curl -fsS --max-time 2 "http://$BIND_HOST:$GATEWAY_PORT/health"; then
      printf '\n'
      HEALTHY=1
      break
    fi
    sleep 1
  done
  # Health alone is not enough: the roster must answer. With a verify token, GET /agents must be 200 and
  # (in auto mode) list at least one session. The header goes through a 0600 file, never argv.
  if ((HEALTHY == 1)) && [[ -n "$VERIFY_TOKEN_FILE" ]]; then
    HEADER_FILE="$(mktemp)"; chmod 0600 "$HEADER_FILE"
    printf 'Authorization: Bearer %s\n' "$(tr -d '\r\n' < "$VERIFY_TOKEN_FILE")" > "$HEADER_FILE"
    AGENTS_JSON="$(curl -fsS --max-time 20 -H @"$HEADER_FILE" "http://$BIND_HOST:$GATEWAY_PORT/agents" 2>/dev/null || true)"
    rm -f "$HEADER_FILE"
    if ! printf '%s' "$AGENTS_JSON" | python3 -c 'import json,sys; d=json.load(sys.stdin); s=d.get("sessions"); sys.exit(0 if isinstance(s, list) and (s or d.get("session_mode") != "auto") else 1)' 2>/dev/null; then
      printf 'Gateway is healthy but GET /agents failed or listed no sessions; restoring the previous deployment.\n' >&2
      HEALTHY=0
    else
      printf 'GET /agents verified (%s sessions).\n' "$(printf '%s' "$AGENTS_JSON" | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["sessions"]))')"
    fi
  fi
  if ((HEALTHY != 1)) || ! systemctl is-active --quiet "$SERVICE_NAME.service"; then
    if [[ -f "$APP_DIR/bridge.py.bak.$BACKUP_STAMP" &&
          -f "$CONF_DIR/config.env.bak.$BACKUP_STAMP" &&
          -f "$UNIT_FILE.bak.$BACKUP_STAMP" ]]; then
      cp -p -- "$APP_DIR/bridge.py.bak.$BACKUP_STAMP" "$APP_DIR/bridge.py"
      cp -p -- "$CONF_DIR/config.env.bak.$BACKUP_STAMP" "$CONF_DIR/config.env"
      cp -p -- "$UNIT_FILE.bak.$BACKUP_STAMP" "$UNIT_FILE"
      if [[ -f "$APP_DIR/request_ledger.py.bak.$BACKUP_STAMP" ]]; then
        cp -p -- "$APP_DIR/request_ledger.py.bak.$BACKUP_STAMP" "$APP_DIR/request_ledger.py"
      fi
      if [[ -f "$APP_DIR/model_control.py.bak.$BACKUP_STAMP" ]]; then
        cp -p -- "$APP_DIR/model_control.py.bak.$BACKUP_STAMP" "$APP_DIR/model_control.py"
      else
        rm -f -- "$APP_DIR/model_control.py"  # the restored bridge predates it
      fi
      for module in "${EXTRA_MODULES[@]}"; do
        if [[ -f "$APP_DIR/$module.bak.$BACKUP_STAMP" ]]; then
          cp -p -- "$APP_DIR/$module.bak.$BACKUP_STAMP" "$APP_DIR/$module"
        else
          rm -f -- "$APP_DIR/$module"  # the restored bridge predates it
        fi
      done
      systemctl daemon-reload
      systemctl restart "$SERVICE_NAME.service" || true
      die "Gateway failed health check; attempted restoration of previous code, config and service"
    fi
    die "Gateway failed health check; no previous deployment available to restore"
  fi
else
  printf 'Prepared; run sudo systemctl enable --now %s.service after review.\n' "$SERVICE_NAME"
fi
if [[ -n "$EXPECT_BRIDGE_SHA256" ]]; then
  printf 'Gateway installed: reviewed source build (bridge.py %s), user=%s, sessions=%s, bind=%s, port=%s\n' \
    "${EXPECT_BRIDGE_SHA256:0:16}" "$RUN_USER" "$HERDR_SESSIONS" "$BIND_HOST" "$GATEWAY_PORT"
else
  printf 'Gateway installed: %s, user=%s, sessions=%s, bind=%s, port=%s\n' "$RELEASE_VERSION" "$RUN_USER" "$HERDR_SESSIONS" "$BIND_HOST" "$GATEWAY_PORT"
fi
printf 'Busy wait=%ss, recovery=%ss; run ledger stays on this server when either is enabled.\n' "$BUSY_WAIT_SECONDS" "$RECOVERY_SECONDS"
if [[ -n "$ROUTE_TOKENS" && ( -n "$TOKEN_SOURCE" || -n "$TOKEN_SHA256" ) ]]; then
  printf 'Bridge-wide credential kept, plus %s per-agent token hash(es) at %s.\n' \
    "${#ROUTE_HASHES[@]}" "$CONF_DIR/route-tokens.sha256"
elif [[ -n "$ROUTE_TOKENS" ]]; then
  printf 'Per-agent token hashes stored at %s (%s routes); no bearer token is stored on this server.\n' \
    "$CONF_DIR/route-tokens.sha256" "${#ROUTE_HASHES[@]}"
elif [[ -n "$TOKEN_SHA256" ]]; then
  printf 'Bridge-wide token hash stored at %s; no bearer token is stored on this server.\n' "$CONF_DIR/bridge.token.sha256"
else
  printf 'Bearer token stored locally at %s (not printed).\n' "$CONF_DIR/bridge.token"
fi
printf 'Service %s%s. Existing pilot bridge and Herdr sessions were not modified.\n' "$SERVICE_NAME" "${INSTANCE:+ (instance $INSTANCE; the default gateway was not touched)}"

if [[ "$BACKEND" == both ]]; then
  # Additive Hermes bridge, installed as the same user's own systemd --user service.
  runuser -u "$RUN_USER" -- env XDG_RUNTIME_DIR="/run/user/$(id -u "$RUN_USER")" \
    bash "$HERMES_INSTALLER" "${HERMES_ARGS[@]}"
fi
