#!/usr/bin/env bash
# Fresh Raspberry Pi OS Bookworm/Trixie installation for hfp-mcp.
set -euo pipefail
umask 077
WITH_GEMINI=false
CHECK_ONLY=false
KEEP_CONFIG=false
PATCH_HERMES=false
PATCH_PLAN=null
DAEMON_PYTHON=/usr/bin/python3
PLUGIN_HOME=""
HERMES_LAUNCHER=hermes
while [ "$#" -gt 0 ]; do
    case "$1" in
        --with-gemini) WITH_GEMINI=true ;;
        --check) CHECK_ONLY=true ;;
        --keep-config) KEEP_CONFIG=true ;;
        --patch-hermes) PATCH_HERMES=true ;;
        --python) DAEMON_PYTHON="${2:?--python requires an interpreter path}"; shift ;;
        --hermes-home) PLUGIN_HOME="${2:?--hermes-home requires an existing home}"; shift ;;
        --hermes) HERMES_LAUNCHER="${2:?--hermes requires a launcher}"; shift ;;
        *) echo "Usage: sudo bash setup/install.sh [--with-gemini] [--keep-config] [--patch-hermes] [--python PATH] [--hermes-home PATH] [--hermes PATH] [--check]" >&2; exit 2 ;;
    esac
    shift
done

if ! $CHECK_ONLY && [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: run with sudo: sudo bash setup/install.sh" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
SERVICE_USER="${SERVICE_USER:-${SUDO_USER:-$(id -un)}}"
if ! USER_ENTRY="$(getent passwd "$SERVICE_USER")"; then
    echo "ERROR: SERVICE_USER '$SERVICE_USER' does not exist" >&2
    exit 1
fi
USER_HOME="$(printf '%s' "$USER_ENTRY" | cut -d: -f6)"
SERVICE_UID="$(id -u "$SERVICE_USER")"
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"
USER_CONFIG_DIR="$USER_HOME/.config"
USER_SYSTEMD_DIR="$USER_CONFIG_DIR/systemd/user"
USER_ENV_FILE="$USER_CONFIG_DIR/hfp-mcp/.env"
USER_STATE_DIR="$USER_HOME/.local/state/hfp-mcp"
USER_RUN=(runuser -u "$SERVICE_USER" -- env HOME="$USER_HOME" PATH="$USER_HOME/.local/bin:$PATH" XDG_RUNTIME_DIR="/run/user/$SERVICE_UID" PYTHONDONTWRITEBYTECODE=1)
if [ "$(id -u)" -ne 0 ]; then
    USER_RUN=(env HOME="$USER_HOME" PATH="$USER_HOME/.local/bin:$PATH" XDG_RUNTIME_DIR="/run/user/$SERVICE_UID" PYTHONDONTWRITEBYTECODE=1)
fi
if [ -n "${HFP_MCP_MANAGEMENT_FILE:-}" ]; then
    USER_RUN+=("HFP_MCP_MANAGEMENT_FILE=$HFP_MCP_MANAGEMENT_FILE")
fi
if [ "${HFP_MCP_INSTALL_LOCK_STDIN:-}" = "1" ]; then
    USER_RUN+=(HFP_MCP_INSTALL_LOCK_STDIN=1)
fi
HOST_ARGS=(--repo "$REPO_DIR" --user "$SERVICE_USER" --python "$DAEMON_PYTHON")
if $PATCH_HERMES && [ -z "$PLUGIN_HOME" ]; then
    echo "ERROR: --patch-hermes requires --hermes-home" >&2
    exit 2
fi
if $KEEP_CONFIG; then
    HOST_ARGS+=(--keep-config)
fi
if [ -n "$PLUGIN_HOME" ]; then HOST_ARGS+=(--hermes-home "$PLUGIN_HOME"); fi

echo "==> Checking host prerequisites before changes"
python3 "$SCRIPT_DIR/host_config.py" "${HOST_ARGS[@]}"
if [ "$(id -u)" -eq 0 ]; then
    runuser -u "$SERVICE_USER" -- test -r "$REPO_DIR/src/hfp_mcp/server.py"
    runuser -u "$SERVICE_USER" -- test -w "$REPO_DIR"
fi
if [ -n "$PLUGIN_HOME" ]; then
    "${USER_RUN[@]}" python3 -B -c \
        'import sys; sys.path.insert(0, sys.argv[1]); from setup.runtime import validate_home; validate_home(sys.argv[2], sys.argv[3])' \
        "$REPO_DIR" "$PLUGIN_HOME" "$HERMES_LAUNCHER"
    PATCH_PLAN="$("${USER_RUN[@]}" python3 -B -c \
        'import json,sys; sys.path.insert(0, sys.argv[1]); from setup.hermes_patch import plan; print(json.dumps(plan(sys.argv[2], sys.argv[3], enable=sys.argv[4] == "true")))' \
        "$REPO_DIR" "$PLUGIN_HOME" "$HERMES_LAUNCHER" "$PATCH_HERMES")"
    if [ "$PATCH_PLAN" != null ]; then
        echo "==> Hermes run-identity patch selected; apply and native verification require guarded installation"
    fi
fi
if [ -S "/run/user/$SERVICE_UID/bus" ] && \
    "${USER_RUN[@]}" systemctl --user is-active --quiet hfp-mcp.service; then
    echo "ERROR: stop the existing phone daemon before a fresh installation; use setup/update.py for routine updates" >&2
    exit 1
fi
"${USER_RUN[@]}" python3 -B -c \
    'from pathlib import Path; import sys; sys.path.insert(0, sys.argv[1]); from setup.management import validate_launcher; validate_launcher(Path(sys.argv[1]))' \
    "$REPO_DIR"
if $CHECK_ONLY; then
    exit 0
fi

BACKUP_DIR="$(python3 "$SCRIPT_DIR/host_config.py" "${HOST_ARGS[@]}" --backup-dir /var/lib/hfp-mcp/backups)"
echo "==> Configuration backup: $BACKUP_DIR"
SERVICE_CUTOVER=false
GATEWAY_WAS_ACTIVE=false
on_install_failure() {
    local status=$?
    [ "$status" -ne 0 ] || return 0
    if $SERVICE_CUTOVER; then
        "${USER_SYSTEMCTL[@]}" stop hfp-mcp.service || true
        if $GATEWAY_WAS_ACTIVE; then
            "${USER_SYSTEMCTL[@]}" stop hermes-gateway.service || true
        fi
    fi
    echo "Installation failed. Configuration backup: $BACKUP_DIR. See docs/maintenance.md for recovery." >&2
    exit "$status"
}
trap on_install_failure EXIT

echo "==> Checking system dependencies"
SYSTEM_PACKAGES=(
    bluez ffmpeg libsoxr-dev build-essential cmake pkg-config python3-dev python3-numpy \
    python3-dbus python3-gi python3-gi-cairo gir1.2-glib-2.0 \
    libdbus-1-dev libglib2.0-dev libbluetooth-dev libcairo2-dev \
    python3-pip python3-venv
)
MISSING_PACKAGES=()
for package in "${SYSTEM_PACKAGES[@]}"; do
    if [ "$(dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null || true)" != installed ]; then
        MISSING_PACKAGES+=("$package")
    fi
done
if [ "${#MISSING_PACKAGES[@]}" -gt 0 ]; then
    apt-get update -qq
    apt-get install -y "${MISSING_PACKAGES[@]}"
else
    echo "    → Dependencies already installed; no package changes needed"
fi

echo "==> Granting the service account Bluetooth access"
getent group bluetooth >/dev/null || groupadd --system bluetooth
usermod -aG bluetooth "$SERVICE_USER"

echo "==> Installing narrow D-Bus policy and BlueZ configuration"
python3 "$SCRIPT_DIR/host_lifecycle.py" --repo "$REPO_DIR" --uid "$SERVICE_UID" --action install
"${USER_RUN[@]}" python3 "$SCRIPT_DIR/lifecycle.py" --prepare-user-audio
systemctl enable bluetooth.service
systemctl restart bluetooth.service

echo "==> Preparing daemon environment as $SERVICE_USER"
PREPARE_ARGS=(prepare --repo "$REPO_DIR" --python "$DAEMON_PYTHON")
if $WITH_GEMINI; then
    echo "    → Including Gemini Live optional dependencies"
    PREPARE_ARGS+=(--with-gemini)
fi
if [ -n "$PLUGIN_HOME" ]; then
    PREPARE_ARGS+=(--hermes-home "$PLUGIN_HOME" --hermes "$HERMES_LAUNCHER")
fi
if [ "${HFP_MCP_INSTALL_LOCK_STDIN:-}" = "1" ]; then
    PREPARE_ARGS+=(--lock-stdin)
fi
if $KEEP_CONFIG; then PREPARE_ARGS+=(--keep-config); fi
CANDIDATE="$("${USER_RUN[@]}" python3 "$SCRIPT_DIR/runtime.py" "${PREPARE_ARGS[@]}")"
"${USER_RUN[@]}" python3 "$SCRIPT_DIR/runtime.py" activate --repo "$REPO_DIR" --environment "$CANDIDATE"
"${USER_RUN[@]}" python3 "$SCRIPT_DIR/management.py" prepare --repo "$REPO_DIR" --fresh

echo "==> Installing private service configuration"
install -d -m 700 -o "$SERVICE_USER" -g "$SERVICE_GROUP" \
    "$USER_CONFIG_DIR" "$USER_SYSTEMD_DIR" "$USER_STATE_DIR" "$(dirname "$USER_ENV_FILE")"
REPO_DIR_ESCAPED="$(printf '%s' "$REPO_DIR" | sed 's/[#&]/\\&/g')"
sed "s#__REPO_DIR__#$REPO_DIR_ESCAPED#g" "$SCRIPT_DIR/hfp-mcp.service" \
    > "$USER_SYSTEMD_DIR/hfp-mcp.service"
chown "$SERVICE_USER:$SERVICE_GROUP" "$USER_SYSTEMD_DIR/hfp-mcp.service"
chmod 644 "$USER_SYSTEMD_DIR/hfp-mcp.service"

if ${KEEP_CONFIG:-false}; then
    "$REPO_DIR/.venv/bin/python" "$SCRIPT_DIR/render_hfp_env.py" \
        --migrate-env "$USER_ENV_FILE" --preserve-env \
        --sync-token-file "$USER_STATE_DIR/control.token"
elif [ -f "$USER_ENV_FILE" ]; then
    "$REPO_DIR/.venv/bin/python" "$SCRIPT_DIR/render_hfp_env.py" \
        --migrate-env "$USER_ENV_FILE" \
        --sync-token-file "$USER_STATE_DIR/control.token"
else
    "$REPO_DIR/.venv/bin/python" "$SCRIPT_DIR/render_hfp_env.py" > "$USER_ENV_FILE"
    "$REPO_DIR/.venv/bin/python" "$SCRIPT_DIR/render_hfp_env.py" \
        --migrate-env "$USER_ENV_FILE" \
        --sync-token-file "$USER_STATE_DIR/control.token"
fi
chown "$SERVICE_USER:$SERVICE_GROUP" "$USER_ENV_FILE"
chmod 600 "$USER_ENV_FILE"
chown "$SERVICE_USER:$SERVICE_GROUP" "$USER_STATE_DIR/control.token"
chmod 600 "$USER_STATE_DIR/control.token"

# The launcher, daemon and local Hermes profiles must consult one admission gate,
# including installations invoked with a non-default XDG state directory.
if ! ${KEEP_CONFIG:-false}; then
    "${USER_RUN[@]}" python3 "$SCRIPT_DIR/management.py" sync --repo "$REPO_DIR"
fi

# Safely adopt an existing phone only when there is exactly one paired HFP AG.
CONFIGURED_PHONE="$(runuser -u "$SERVICE_USER" -- env HOME="$USER_HOME" \
    "$REPO_DIR/.venv/bin/python" -c \
    'from hfp_mcp.settings import RuntimeConfig; print(RuntimeConfig.load().device_address or "")')"
if ! ${KEEP_CONFIG:-false} && [ -z "$CONFIGURED_PHONE" ]; then
    HFP_CANDIDATES=()
    while read -r _device address _name; do
        [ -n "${address:-}" ] || continue
        if bluetoothctl info "$address" 2>/dev/null | grep -qi '0000111f-0000-1000-8000-00805f9b34fb'; then
            HFP_CANDIDATES+=("$address")
        fi
    done < <(bluetoothctl devices Paired 2>/dev/null || true)
    if [ "${#HFP_CANDIDATES[@]}" -eq 1 ]; then
        CONFIGURED_PHONE="${HFP_CANDIDATES[0]}"
        echo "    → Found the only paired HFP phone: $CONFIGURED_PHONE"
    else
        echo "WARNING: configure HFP_PHONE_ADDRESS after enrollment; daemon remains fail-closed" >&2
    fi
fi
if [ -n "$CONFIGURED_PHONE" ]; then
    PHONE_INFO="$(bluetoothctl info "$CONFIGURED_PHONE" 2>/dev/null || true)"
    if ! grep -q 'Paired: yes' <<<"$PHONE_INFO" || \
       ! grep -qi '0000111f-0000-1000-8000-00805f9b34fb' <<<"$PHONE_INFO"; then
        echo "ERROR: configured device $CONFIGURED_PHONE is not a paired HFP Audio Gateway" >&2
        exit 1
    fi
    if ! bluetoothctl trust "$CONFIGURED_PHONE" >/dev/null; then
        echo "ERROR: could not trust configured HFP phone $CONFIGURED_PHONE" >&2
        exit 1
    fi
    if ! ${KEEP_CONFIG:-false}; then
        runuser -u "$SERVICE_USER" -- env HOME="$USER_HOME" \
            "$REPO_DIR/.venv/bin/python" -c \
            'import sys; from pathlib import Path; from hfp_mcp.enrollment import set_phone_in_service_env; set_phone_in_service_env(Path(sys.argv[1]), sys.argv[2])' \
            "$USER_ENV_FILE" "$CONFIGURED_PHONE"
    fi
    echo "    → Trusted and configured HFP phone: $CONFIGURED_PHONE"
fi

echo "==> Enabling and starting the canonical daemon"
loginctl enable-linger "$SERVICE_USER"
systemctl start "user@$SERVICE_UID.service"
for _ in 1 2 3 4 5; do
    [ -S "/run/user/$SERVICE_UID/bus" ] && break
    sleep 1
done
USER_SYSTEMCTL=(runuser -u "$SERVICE_USER" -- env HOME="$USER_HOME" XDG_RUNTIME_DIR="/run/user/$SERVICE_UID" systemctl --user)
"${USER_SYSTEMCTL[@]}" daemon-reload
"${USER_SYSTEMCTL[@]}" enable hfp-mcp.service
if [ -n "$PLUGIN_HOME" ]; then
    if "${USER_SYSTEMCTL[@]}" is-active --quiet hermes-gateway.service; then
        GATEWAY_WAS_ACTIVE=true
        "${USER_RUN[@]}" env HERMES_HOME="$PLUGIN_HOME" "$HERMES_LAUNCHER" gateway stop
    fi
    SERVICE_CUTOVER=true
    PLUGIN_ARGS=()
    if ${KEEP_CONFIG:-false}; then
        PLUGIN_ARGS+=(--keep-config)
    else
        "${USER_RUN[@]}" python3 "$SCRIPT_DIR/lifecycle.py" --restore-retained-env "$PLUGIN_HOME"
    fi
    "${USER_RUN[@]}" python3 "$SCRIPT_DIR/install_hermes.py" --home "$PLUGIN_HOME" --hermes "$HERMES_LAUNCHER" \
        --daemon-record "$REPO_DIR/.venv/hfp-install.json" "${PLUGIN_ARGS[@]}"
    # A clean Hermes home has no portable HFP dependencies until PM publishes
    # the plugin. Check compatibility only after its managed graph is ready.
    if [ "$PATCH_PLAN" != null ]; then
        PATCH_PLAN="$("${USER_RUN[@]}" python3 -B -c \
            'import contextlib,json,sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from setup.hermes_patch import apply_and_verify
with contextlib.redirect_stdout(sys.stderr):
    result = apply_and_verify(Path(sys.argv[1]), json.loads(sys.argv[2]))
print(json.dumps(result))' "$REPO_DIR" "$PATCH_PLAN")"
        "${USER_RUN[@]}" python3 -B -c \
            'import json,sys; sys.path.insert(0, sys.argv[1]); from setup.hermes_patch import verify_current; verify_current(json.loads(sys.argv[2]))' \
            "$REPO_DIR" "$PATCH_PLAN"
    else
        "${USER_RUN[@]}" env HERMES_HOME="$PLUGIN_HOME" python3 "$REPO_DIR/scripts/check_hermes.py" --hermes "$HERMES_LAUNCHER"
    fi
    if $GATEWAY_WAS_ACTIVE; then
        "${USER_RUN[@]}" env HERMES_HOME="$PLUGIN_HOME" "$HERMES_LAUNCHER" gateway start
    fi
fi
SERVICE_CUTOVER=true
"${USER_SYSTEMCTL[@]}" try-restart wireplumber.service >/dev/null 2>&1 || true
sleep 2  # allow WirePlumber/BlueZ profile release callbacks to settle
"${USER_SYSTEMCTL[@]}" restart hfp-mcp.service

if ! runuser -u "$SERVICE_USER" -- env HOME="$USER_HOME" XDG_RUNTIME_DIR="/run/user/$SERVICE_UID" \
    "$REPO_DIR/.venv/bin/hfp-mcp" wait-live --timeout 90; then
    echo "ERROR: hfp-mcp failed its post-install liveness check" >&2
    "${USER_SYSTEMCTL[@]}" status hfp-mcp.service --no-pager >&2 || true
    # Some hosts keep user-unit logs only in the system journal. This installer
    # already runs as root, so query it directly for the exact service user.
    journalctl "_SYSTEMD_USER_UNIT=hfp-mcp.service" "_UID=$SERVICE_UID" \
        -n 40 --no-pager >&2 || true
    exit 1
fi
"${USER_RUN[@]}" python3 "$SCRIPT_DIR/management.py" finish --repo "$REPO_DIR"
"${USER_RUN[@]}" python3 "$SCRIPT_DIR/management.py" publish --repo "$REPO_DIR"

# Installation never leaves the adapter open for pairing.
bluetoothctl discoverable off >/dev/null 2>&1 || true
bluetoothctl pairable off >/dev/null 2>&1 || true
bluetoothctl scan off >/dev/null 2>&1 || true

echo "==> Running deployment diagnostics"
runuser -u "$SERVICE_USER" -- env HOME="$USER_HOME" XDG_RUNTIME_DIR="/run/user/$SERVICE_UID" \
    "$REPO_DIR/.venv/bin/hfp-mcp" doctor || true

cat <<EOF

Software installation complete. Finish enrollment, credentials and routing below.

1. If no phone was adopted, enroll one for three minutes:
   $USER_HOME/.local/bin/hfp-mcp enroll --timeout 180
2. Optionally pin HFP_ADAPTER_ADDRESS in $USER_ENV_FILE.
3. Verify:
   $USER_HOME/.local/bin/hfp-mcp doctor
4. Optional Hermes integration if it was not selected with --hermes-home:
   $REPO_DIR/.venv/bin/python $REPO_DIR/setup/install_hermes.py --home <existing-hermes-home> --hermes <hermes-launcher>
   See $REPO_DIR/docs/install.md for the complete first-time setup.
5. Local MCP endpoint: http://127.0.0.1:8000/mcp
   The bearer token is synchronized between the mode-0600 environment and
   private control.token file.
6. Routine updates pull the currently tracked Git branch, without apt or Bluetooth restart:
   hfp-mcp update
   Inspect prerequisites with: hfp-mcp update --check
   For offline/current-checkout repair: hfp-mcp update --no-pull

LAN clients must use an SSH tunnel or authenticated TLS reverse proxy. The
daemon deliberately refuses an unauthenticated/plaintext non-loopback bind.
EOF
