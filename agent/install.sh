#!/usr/bin/env bash
# Install or update the telemetry agent as a systemd user service.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: agent/install.sh [--host ADDR] [--port PORT] [--token-file PATH]

Installs the telemetry agent and its systemd user unit for the current user,
then enables and (re)starts it. Safe to run again to update in place.

  --host ADDR        Set MISSION_CONTROL_HOST (default: agent binds 0.0.0.0)
  --port PORT        Set MISSION_CONTROL_PORT (default: 4242)
  --token-file PATH  Read the agent token from PATH (the raw token, or a
                     MISSION_CONTROL_AGENT_TOKEN=... line) and install it into
                     a 0600 environment file the unit loads
  -h, --help         Show this help

Host and port are rewritten on every run, so pass them again when updating.
An installed token is kept until you replace it with --token-file.
Put other settings in a drop-in with "systemctl --user edit", which this script
leaves alone. An edited unit file is backed up next to itself, then replaced.
EOF
}

host="" port="" token_file=""
while (($#)); do
  case "$1" in
    --host) host="${2:?--host needs a value}"; shift 2 ;;
    --port) port="${2:?--port needs a value}"; shift 2 ;;
    --token-file) token_file="${2:?--token-file needs a path}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

[[ -z "$host" || "$host" =~ ^[A-Za-z0-9.:_-]+$ ]] || { echo "Invalid --host: $host" >&2; exit 2; }
[[ -z "$port" || ( "$port" =~ ^[1-9][0-9]*$ && "$port" -le 65535 ) ]] || { echo "Invalid --port: $port" >&2; exit 2; }

token=""
if [[ -n "$token_file" ]]; then
  token="$(head -n 1 -- "$token_file")"
  token="${token#MISSION_CONTROL_AGENT_TOKEN=}"
  token="${token//[[:space:]]/}"
  [[ -n "$token" ]] || { echo "No token found in $token_file" >&2; exit 2; }
fi

src_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
data_dir="${XDG_DATA_HOME:-$HOME/.local/share}/mission-control"
config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
unit_dir="$config_home/systemd/user"
unit=mission-control-agent.service
dropin_dir="$unit_dir/$unit.d"
token_env="$config_home/mission-control/agent-token.env"

install -D -m 755 "$src_dir/telemetry_agent.py" "$data_dir/telemetry_agent.py"
if [[ -f "$unit_dir/$unit" ]] && ! cmp -s "$src_dir/$unit" "$unit_dir/$unit"; then
  backup="$unit_dir/$unit.backup-$(date +%Y%m%d-%H%M%S)"
  cp -p --backup=numbered "$unit_dir/$unit" "$backup"
  cat >&2 <<EOF
The installed $unit differs from this version, so it is being replaced.
The old file is saved as:
  $backup
Settings you added to it no longer apply. To restore them, run
  systemctl --user edit $unit
and add those lines under [Service]. That drop-in survives updates. If you
changed ExecStart, put an empty ExecStart= line before yours. Then run
  systemctl --user restart $unit
EOF
fi
install -D -m 644 "$src_dir/$unit" "$unit_dir/$unit"

if [[ -n "$token_file" ]]; then
  mkdir -p "$(dirname "$token_env")"
  (umask 077 && printf 'MISSION_CONTROL_AGENT_TOKEN=%s\n' "$token" > "$token_env.tmp")
  mv -f "$token_env.tmp" "$token_env"
  chmod 600 "$token_env"
fi

mkdir -p "$dropin_dir"
{
  echo "# Written by agent/install.sh; rerun it instead of editing."
  echo "[Service]"
  echo "ExecStart="
  echo "ExecStart=/usr/bin/python3 \"$data_dir/telemetry_agent.py\""
  [[ -z "$host" ]] || echo "Environment=MISSION_CONTROL_HOST=$host"
  [[ -z "$port" ]] || echo "Environment=MISSION_CONTROL_PORT=$port"
  [[ ! -f "$token_env" ]] || echo "EnvironmentFile=$token_env"
} > "$dropin_dir/install.conf"

systemctl --user daemon-reload
systemctl --user enable "$unit"
systemctl --user restart "$unit"

echo "Installed $unit (agent in $data_dir)."
echo "To keep it running after you log out, run: sudo loginctl enable-linger \"\$USER\""
