# Mission Control

Mission Control is a self-hosted dashboard, styled after btop, that shows the state of several machines on one page. Each card shows a machine's hardware, CPU, GPU, memory and disk usage, uptime, Docker containers, and chosen systemd services.

It is meant for a trusted LAN or a private overlay network such as Tailscale. It needs no cloud account or external database.

[Open the live demo](https://saianumula.github.io/homelab-mission-control/). It runs in your browser on simulated hosts, with no server behind it.

## Features

- A device grid that fills the screen width
- Meters for CPU, GPU, VRAM, memory, root disk, and temperature
- Hardware details for CPU, GPU, VRAM, memory, storage, operating system, and uptime
- Network receive and transmit rates, and disk read and write throughput
- Live view refreshed every second: per-core CPU load, CPU, memory and network history graphs, load average, and the busiest processes
- A drive list per device with mount point, usage, and SMART health when `smartctl` is available
- Disk pressure thresholds: a mount at 80% used warns, 90% is critical, and both mark the device DEGRADED
- Reading colours: CPU, GPU, memory and per-core values turn orange at 80% and red at 95%, temperatures at 75 °C and 90 °C (both inclusive, set in `src/severity.js`). They are display cues, not hardware limits, and don't change device status. Network rates stay uncoloured, missing readings stay neutral, and disks keep the pressure status above
- Btrfs device error counters (`corruption_errs` and friends) collected without root when the `btrfs` binary is available
- AMD GPU usage and VRAM from Linux sysfs, and NVIDIA GPU usage and VRAM from `nvidia-smi`
- Docker container state, uptime, and health status, with `NO CHECK` marking containers whose image defines no healthcheck
- systemd service monitoring for the units you list, such as game servers
- UP, DOWN, DEGRADED, and STALE status per device, with last-checked times
- Availability over the last 24 hours and the time of the last outage, kept across restarts
- A 7-day record of what was wrong with each device and when, shown as a timeline and served at `/api/problems`
- Old readings stay on screen during an outage, labeled as outdated
- A manual refresh button
- Overview and Focus layouts, a clean style (the default) or a btop-style terminal one, and auto, light or dark themes, chosen from a settings popup
- A Python telemetry agent that uses only the standard library
- One standalone Python dashboard server for development and production
- A configurable bind address, `MISSION_CONTROL_HOST`, for private network interfaces
- Remote access through Tailscale IPs or MagicDNS

## Screenshots

![Mission Control dashboard with sample data: three hosts with live CPU graphs, per-core load, top processes, and collapsed hardware, drive and container sections](docs/mission-control-dashboard.png)

## Architecture

![Data flow: the dashboard server on port 8080 reads a private device list, checks the Host header of each request, polls the telemetry agent on port 4242 on each host every 10 seconds, and fetches live readings while a browser asks for them. It sends a bearer token on stats and live requests when one is set. The browser polls /api/devices every 10 seconds and /api/live every second.](docs/architecture.svg)

Each monitored Linux machine runs `agent/telemetry_agent.py` on port 4242. The dashboard server, `deploy/dashboard_server.py`, reads a private device list, polls each agent's `/api/agent/stats` every 10 seconds in the background, and serves the combined result at `/api/devices`. When a device fails, the server checks `/api/health` to tell a slow agent from an unreachable one. While a browser asks for `/api/live`, the server also fetches `/api/agent/live` from each agent. The server listens on port 8080. In development, Vite serves the frontend on port 5173 and proxies `/api` to the server. Keep agent endpoints reachable only from a trusted LAN, VPN, or tailnet.

## Design notes

- The browser talks only to the dashboard server, which polls the agents. API responses never include agent endpoints or credentials.
- The server treats agent output as untrusted. It caps responses at 1 MiB, marks a device DOWN when its payload has malformed fields, and doesn't let an agent override a device's configured identity.
- Status separates failure modes. STALE means telemetry is failing, DOWN means health checks have failed for 10 seconds, and DEGRADED means the host answers but a service, container, drive or mount needs attention.
- Each device has at most one check in flight, and the server runs at most eight at once. A failing device drops to one check every 15 seconds after the first 10 seconds.
- The test suite runs offline. Python tests block sockets, DNS, port binding and subprocesses, so `npm run check` never contacts a real host.

## Requirements

### Dashboard development

- Node.js 22.13 or newer. CI uses Node 22.
- npm
- Python 3.12 or newer, for the dashboard server

### Production dashboard host

- Python 3.12 or newer
- A Linux user with a working systemd user session

### Telemetry agents

- Linux with Python 3.12 or newer
- `systemctl` for service monitoring
- The Docker CLI and permission to use the Docker socket, for container monitoring
- Optional: `lspci` to identify GPUs
- Optional: `nvidia-smi` for NVIDIA GPU usage
- Optional: `smartctl` from smartmontools for drive health

The dashboard server runs anywhere Python does. The agent and the systemd units are Linux only.

## Development installation

```bash
git clone https://github.com/SaiAnumula/homelab-mission-control.git
cd homelab-mission-control
npm ci
cp devices.example.json devices.json
npm run dev
```

Open `http://localhost:5173`. Vite serves the frontend and proxies `/api` to `deploy/dashboard_server.py` on port 8080. The example `devices.json` uses synthetic demo data, so development contacts no agents and collects no host telemetry. To monitor real machines, set an endpoint to an agent URL, or to `local` while the agent runs on the same machine.

Build the frontend with:

```bash
npm run build
```

`npm start` builds the frontend and serves `dist/` from the Python server on port 8080, the same way the production service does.

## Tests and checks

None of these commands contact a real machine. Run `npm run check` to run everything CI runs.

```bash
npm ci
npm run check                  # Everything CI runs
npm test                       # Python unittest + frontend helper tests
npm run lint                   # ESLint; warnings fail
npm run typecheck              # TypeScript checks frontend JavaScript/JSX
npm run build                  # Production Vite assets
npm run build:demo             # Static demo on simulated hosts, as deployed to GitHub Pages
python3 -W error -m unittest discover -s tests
python3 -W error -m compileall -q agent deploy tests
```

The Python tests block sockets, DNS lookups, port binding, and subprocesses, even when you run a single test module. Command, service, and network checks use mocks only. The suite starts no server and runs no Docker, SSH, or systemctl commands. The Node tests cover the frontend's pure helper modules and never make network requests.

## Refresh and status

### Server checks

The dashboard server checks devices in background workers that every browser client shares. Each device follows this schedule:

| State | Meaning | Next check |
| --- | --- | --- |
| UP | The last telemetry request succeeded | 10 seconds after the check finishes |
| STALE | Telemetry is failing | Every second for the first 10 seconds of the failure, then every 15 seconds |
| DOWN | Health checks have failed for 10 seconds | Every 15 seconds |
| OFFLINE | The device would be STALE or DOWN, but the time is inside its `offlineHours` window | Same as STALE or DOWN |

While a device is failing, each check first calls its `/api/health` endpoint with a one-second timeout. A successful health check triggers a telemetry request right away, and fresh telemetry returns the device to UP. A device that answers health checks stays STALE and never becomes DOWN, however long its telemetry fails. STALE, DOWN and OFFLINE cards keep the last good readings and label them as outdated. An OFFLINE device is shown muted, never triggers fast browser polling, and does not count against NETWORK UP in the header. A device that answers inside its window still shows UP. A device also shows STALE while its first check runs.

Checks for one device never overlap. The server runs at most eight checks at once, so a large installation can delay checks.

A reachable device shows DEGRADED instead of UP when a monitored service is inactive, a container is unhealthy or starting, a drive reports warning or failing, a mount crosses its disk pressure threshold, or a Btrfs mount reports non-zero device errors. A container without a healthcheck shows `NO CHECK` but does not degrade the device, and a Btrfs collector that cannot read its counters shows as unavailable rather than failing.

### Availability history

Each card's footer shows how much of the last 24 hours the device was up, such as `99.2% up, 24h`, and when it last went DOWN. The server records each check's result, so the numbers don't depend on an open browser and survive page reloads.

- A device counts as down only while its status is DOWN. STALE and DEGRADED count as up.
- After the dashboard starts, a device counts as neither until it answers a telemetry or health check, or turns DOWN.
- The time since the previous check counts toward the new state.
- Time the dashboard itself was not running counts as neither up nor down. That covers a restart and any stretch of more than 60 seconds without a check.
- A device inside its `offlineHours` counts as neither, so a PC that sleeps overnight doesn't lose availability or show a scheduled shutdown as its last outage.
- The card shows "Not enough uptime data yet" until the server has 5 minutes of checks for the device. The percentage rounds down, so any outage keeps it below 100%.

The server saves the history to `uptime-history.json` in the same directory as the device configuration, once a minute and on shutdown, together with the problem history below. It writes a temporary file and renames it over the old one, so a crash mid-write keeps the previous copy. The file holds 24 hours of state changes and 7 days of problems per device, and Git ignores it. The dashboard drops history for devices removed from the configuration. A missing or unreadable file is logged, and the history starts empty. If only the availability or only the problems are damaged, the other part still loads. Files from versions without problem history load as they are. Going back to such a version drops the problem history the first time it saves, so copy the file first if you want to keep it. The dashboard user needs write access to that directory.

### Problem history

`GET /api/problems` lists what was wrong with the configured devices over the last 7 days, newest first, including anything still wrong. The dashboard shows it under WHAT HAPPENED, grouped by local day. The reasons are the same ones that make a device DOWN or DEGRADED.

```json
{
  "problems": [
    {
      "device": "nas", "kind": "disk_usage", "subject": "sda", "severity": "critical",
      "detail": "93% used on /data", "state": "ended",
      "start": "2026-01-10T03:00:00+00:00", "end": "2026-01-10T04:10:00+00:00",
      "lastSeenAt": "2026-01-10T04:09:50+00:00", "goneAt": "2026-01-10T04:10:00+00:00"
    }
  ],
  "revision": "8c736521", "updatedAt": "2026-01-10T09:00:00+00:00"
}
```

- `kind` is `device` (DOWN), `service`, `container`, `drive_health`, `disk_usage`, `btrfs`, `docker` or `agent`. `subject` names the service, container, drive or mount, and is null for `device`, `docker` and `agent`.
- `state` is `ongoing` when the latest check saw the problem, `ended` when a check found it gone, and `unknown` when the latest check couldn't tell. Problems inside a device are unknown while it is STALE, DOWN or in its `offlineHours`, and after a restart until its first check. A container is also unknown while Docker can't be read, a service while its check fails, and a drive or Btrfs mount while its reading is missing. A service or container that is removed counts as ended.
- `start` is the first check that saw the problem, and `lastSeenAt` the last. `goneAt` is the first check that found it gone. `end` equals `goneAt` when those two checks were at most 60 seconds apart. Otherwise `end` is null, because the problem ended at an unknown time between them.
- The list includes a problem once checks at least 2 minutes apart have seen it, so a routine container restart or one bad reading stays out. DOWN appears right away.
- A problem that returns within 5 minutes of clearing continues the same entry, so an entry can include short healthy spells.
- `severity` is the worst level reached, and `detail` goes with it. A disk that goes from warning to critical stays one entry. DOWN, a failing drive and critical disk usage are `critical`; everything else is `warning`.
- STALE is not a problem, and the server records nothing during `offlineHours`.
- `revision` changes when the list does, except for the `lastSeenAt` of an ongoing problem. `/api/devices` returns the same value as `problemsRevision`.
- The server keeps at most 300 entries per device and drops the oldest finished ones first. It tracks at most 50 ongoing problems of each kind per device. It cuts names and details at 128 characters and doesn't store the text of an agent's own error message.

The page loads the list when it opens and every 60 seconds while its tab is visible. It also loads the list when `/api/devices` returns a new `problemsRevision`, so a change shows up with the next device poll. While a host is DOWN, STALE or DEGRADED and nothing is recorded, the timeline says that not every host is healthy. If loading fails, the timeline says so and the rest of the dashboard carries on. The timeline starts with up to three problems, ones still going first and then ones from today and yesterday, and **Show all** opens the rest. The Focus layout also lists the selected device's own problems.

### Browser polling

The browser polls `/api/devices`, which returns the server's latest snapshot without waiting on any agent.

- When every device is healthy, the next request starts 10 seconds after the previous one finishes.
- When a device turns STALE or a request fails, the browser polls every second for 15 seconds. It then returns to every 10 seconds, even if the problem continues.
- A DOWN device never triggers fast polling, because the server only rechecks it every 15 seconds.
- Requests time out after 6 seconds. Clicking refresh during a request reuses that request.
- Switching back to the tab refreshes right away. Hidden tabs keep polling, subject to the browser's timer throttling.
- A failed request leaves the previous snapshot on screen with STALE labels.
- The browser also marks a device STALE when its readings are more than 35 seconds old.
- The header shows the time of the latest snapshot next to the node count. The poll interval sits at the right end of the TELEMETRY divider.

### Live view

The live view has its own endpoint and cache, separate from the 10-second snapshot. The agent serves fast-changing metrics at `/api/agent/live`, and the browser polls `/api/live` once a second while its tab is visible. Hidden tabs stop live polling and resume when shown again.

- The live payload holds total and per-core CPU load, load average, memory and swap use, GPU load and VRAM, temperature, network and disk rates in bytes per second, and the eight processes that used the most CPU since the previous sample. Process CPU is a share of the whole machine, so one busy thread on a 20-thread CPU reads 5%.
- The agent caches a live round for 0.75 seconds and shares it across clients. Each round reads `/proc` and sysfs; on a desktop it takes about 10 ms. GPU load on NVIDIA still calls `nvidia-smi`.
- The dashboard server fetches live data only when a browser asks, starting at most one fetch per device every 0.5 seconds, with a 1.5-second timeout. A browser request never waits for an agent. It starts the fetches that are due and gets the latest readings, so one slow agent cannot hold back the others, and readings lag by up to one poll. A device that fails is skipped for 5 seconds and keeps its last reading for up to 5 seconds. If an agent answers 404 because it predates the live endpoint, the server retries it once a minute. Its card shows the 10-second snapshot as before.
- The browser keeps two minutes of history per device in memory. Reloading the page starts the graphs over. A reading the server repeats from its cache is drawn once, and a missed round or a hidden tab leaves a gap in the graph.

### Caching, limits, and timestamps

The agent caches each collection for 10 seconds and shares it across requests. The agent caches a failed collection for 10 seconds too, so repeated requests don't re-run the collection on an unhealthy host. The server times each check from when the previous one finished, which means a healthy device's next check arrives after the cache expires and gets fresh data.

Telemetry requests time out after 4 seconds. After a timeout the server retries once with a 3-second timeout, so a device gets up to 7 seconds before it counts as failed. The server also limits responses to 1 MiB. Agent responses cannot override a device's configured identity, and API responses never include endpoints or credentials.

Each device in the API response carries three timestamps:

- `collectedAt` is when the Python agent built the snapshot.
- `checkedAt` is when the dashboard last finished a check.
- `lastGoodAt` appears during an outage and is when the last successful check happened.

Each device also carries `availability`, with `percent` (null until there is enough data) and `lastDownAt` (null if the device hasn't gone DOWN in the last 24 hours).

Each agent subprocess has its own timeout, but a full collection has no overall deadline. On slow hardware the first collection can take longer than the 4-second request timeout.

## Device configuration

`devices.json` holds the local runtime configuration, and Git ignores it. Start from the example:

```bash
cp devices.example.json devices.json
```

Each device supports these fields:

| Field | Purpose |
| --- | --- |
| `id` | Stable unique identifier |
| `name` | Display name |
| `label` | Small role label shown above the name |
| `type` | Icon type: `pc`, `server`, or `laptop` |
| `endpoint` | An HTTP(S) agent URL, `local` for an agent on the dashboard host, or `demo` (or no endpoint) for synthetic data |
| `accent` | Card color: `green`, `cyan`, or `amber` |
| `offlineHours` | Optional daily window such as `00:00-10:00` or `23:00-09:00`, in the dashboard host's local time, when the device is expected to be off. An invalid value is logged and ignored |

Example remote endpoint:

```json
{
  "id": "nas",
  "name": "Storage Server",
  "label": "STORAGE NODE",
  "type": "server",
  "endpoint": "http://storage.example:4242",
  "accent": "cyan"
}
```

The `.example` hostnames are reserved documentation names. Put real hostnames only in your ignored runtime configuration. `local` reads the agent at `127.0.0.1` on the port in `MISSION_CONTROL_PORT`, 4242 by default. A device with an empty, missing, or `demo` endpoint shows synthetic data marked Demo, which is how `devices.example.json` works without any agents.

Each `id` must be unique, `id` and `name` must be nonempty strings, and a configuration can list at most 64 devices. The API returns an error for an invalid configuration instead of showing an empty dashboard.

To load a different configuration file, set `MISSION_CONTROL_DEVICES=/path/to/devices.json`.

## Telemetry agent setup

On the monitored Linux machine, from a checkout of this repository:

```bash
agent/install.sh
sudo loginctl enable-linger "$USER"
```

The script copies `agent/telemetry_agent.py` to `~/.local/share/mission-control/` and the user unit to `~/.config/systemd/user/` (honoring `XDG_DATA_HOME` and `XDG_CONFIG_HOME`), writes its settings to a drop-in at `mission-control-agent.service.d/install.conf`, then reloads systemd and enables and restarts the service. Run it again to update in place. `agent/install.sh --help` lists the options.

The agent listens on `0.0.0.0:4242` by default. To change the port, or to bind only to localhost or a Tailscale address:

```bash
agent/install.sh --host 127.0.0.1 --port 4300
```

The drop-in is rewritten on each run, so pass `--host` and `--port` again when you update.

Manual setup, without the script: copy the two files to the paths above, `chmod 755` the agent, then run `systemctl --user daemon-reload` and `systemctl --user enable --now mission-control-agent.service`. Settings go in a drop-in from `systemctl --user edit mission-control-agent.service`, for example:

```ini
[Service]
Environment=MISSION_CONTROL_PORT=4300
Environment=MISSION_CONTROL_HOST=127.0.0.1
```

Some PCI IDs cover several similar GPU models. If the agent shows the wrong model, set the exact name in a drop-in (`systemctl --user edit mission-control-agent.service`), which the script leaves alone:

```ini
[Service]
Environment="MISSION_CONTROL_GPU_NAME=Radeon RX 9070"
```

To require a shared token on the data endpoints, put it in a file only you can read:

```bash
mkdir -p ~/.config/mission-control
(umask 077 && printf 'MISSION_CONTROL_AGENT_TOKEN=%s\n' "$(python3 -c 'import secrets; print(secrets.token_hex(32))')" > ~/.config/mission-control/agent-token.env)
```

Then install it with `agent/install.sh --token-file ~/.config/mission-control/agent-token.env`, which keeps the file at mode 0600 and references it from the drop-in. The token stays installed on later runs until you pass a new `--token-file`. For a manual setup, add this line to the drop-in:

```ini
[Service]
EnvironmentFile=%h/.config/mission-control/agent-token.env
```

Use `EnvironmentFile=` rather than an inline `Environment=` line, because inline values appear in `systemctl show` output and in a unit file that is usually world-readable. With a token set, `/api/agent/stats` and `/api/agent/live` answer 401 unless the request carries `Authorization: Bearer <token>`. `/api/health` stays open; it returns only `{"ok": true}`, and the dashboard uses it to tell a slow agent from an unreachable one. Leave the variable unset to keep the agent open.

Check that the agent responds:

```bash
curl http://127.0.0.1:4242/api/agent/stats
curl http://127.0.0.1:4242/api/agent/live
```

With a token set, add `-H "Authorization: Bearer <token>"` to the data requests.

## Production dashboard service

Build the frontend, then copy these to `~/.local/share/mission-control-dashboard/` on the always-on host:

- `dist/`
- `deploy/dashboard_server.py`
- A private `devices.json`, copied from `deploy/devices.server.example.json`

Copy `deploy/mission-control-dashboard.service` to `~/.config/systemd/user/`, then run:

```bash
systemctl --user daemon-reload
systemctl --user enable --now mission-control-dashboard.service
sudo loginctl enable-linger "$USER"
```

The production dashboard listens on `0.0.0.0:8080`. Set `MISSION_CONTROL_DASHBOARD_PORT` to change the port. Set `MISSION_CONTROL_DASHBOARD_HOST` or `MISSION_CONTROL_HOST` to bind to one IP. Set `MISSION_CONTROL_DEVICES` to load a configuration from outside the application directory. The dashboard writes `uptime-history.json` next to that file. Set `MISSION_CONTROL_DIST` to serve a frontend build from another directory.

The dashboard answers 403 unless the request's `Host` is a loopback, private, link-local or Tailscale IP, a single-label name such as `localhost` or a MagicDNS short name, or a name under `.ts.net`. This blocks DNS rebinding. To reach it through another DNS name, list that name in `MISSION_CONTROL_ALLOWED_HOSTS`, separated by commas.

If your agents use a token, give the dashboard the same `MISSION_CONTROL_AGENT_TOKEN` through an `EnvironmentFile=` line with mode 0600, as in the agent setup. The dashboard sends it to every agent and never to `/api/health`. Agents without a token ignore it. A device whose agent rejects the token shows "Agent rejected the request; check MISSION_CONTROL_AGENT_TOKEN".

For independent outage detection and Discord alerts, run the [external monitor](docs/EXTERNAL_MONITORING.md) with a dashboard instance outside the home network.

## Docker monitoring

The agent queries the Docker Engine API directly over the local Unix socket (`/var/run/docker.sock`, or `DOCKER_HOST=unix://...` when set) as its service user. If that user can't reach the Docker socket, add it to the `docker` group:

```bash
sudo usermod -aG docker "$USER"
```

Log out and back in, or restart the user manager, to apply the new group. Membership in the `docker` group is equivalent to root access, so grant it only to trusted users. On a machine without Docker, the container list is empty.

A running container whose image defines no Docker `HEALTHCHECK` — Plex and Immich Redis, for example — shows `NO CHECK` with a muted marker, because Docker never verified it. Verified containers show `HEALTHY`, and only an `UNHEALTHY` or starting probe degrades the device; `NO CHECK` means unverified, not failing. A broken Docker collector degrades the card and shows a `DOCKER CHECK FAILED` row with its error instead of an empty container list.

## Systemd service monitoring

The agent checks the units listed in `MISSION_CONTROL_SERVICES` and skips any that aren't installed. The default is `palworld.service`. To monitor other units, list them in the agent unit, separated by commas:

```ini
Environment=MISSION_CONTROL_SERVICES=palworld.service,minecraft.service
```

After editing the unit, reload and restart the agent:

```bash
systemctl --user daemon-reload
systemctl --user restart mission-control-agent.service
```

Mission Control only reads service state. It never starts, stops, or restarts a service.

## Storage and drive health

The main storage meter shows the physical disk that holds `/`. Click the storage row on a card to list the device's other physical drives. The list skips virtual devices such as loop and zram disks. It shows unmounted physical disks with usage marked unavailable.

Drive sizes use decimal units, so a 2 TB drive shows as 2 TB. Memory capacity is rounded to a common installed-RAM size, while the usage meter uses the usable memory that Linux reports.

Drive inventory, capacity, and usage work without SMART. If `smartctl` is installed and the agent user can read the drives, each drive shows its overall SMART result. Otherwise it shows `SMART N/A`.

The agent checks each drive's SMART health once every 10 minutes and reuses that result in between. A drive that starts failing can take up to 10 minutes to show it. To change the interval, set `MISSION_CONTROL_SMART_INTERVAL` in the agent unit, in seconds. Values below 60 or that are not numbers are ignored with a warning on stderr, and the default applies. The agent runs `smartctl` with `-n standby`, so it never spins up a sleeping drive. A sleeping drive keeps its last result, or shows `SMART N/A` if it was asleep since the agent started.

The agent runs at most eight SMART probes at once, each with a 4-second timeout. With many or slow drives, a collection that probes every drive can still exceed the dashboard's timeout. Later requests use the cached result. A drive shows warning or failing only when the drive itself reports it. A result the agent can't read shows `SMART N/A`.

Every mounted drive is also checked against disk pressure thresholds: 80% used is a warning and 90% is critical, marking the device DEGRADED and coloring the drive's usage in the card. The ceilings match the remediation playbook, not the cosmetic bar colors. To change them, set `MISSION_CONTROL_DISK_WARNING_PCT` and `MISSION_CONTROL_DISK_CRITICAL_PCT` in the agent unit. Older agents that only report a usage number get the same evaluation from the server, so mixed versions behave identically.

On Btrfs hosts with the `btrfs` binary installed, the agent also reads `btrfs device stats` for each mounted filesystem once per collection. The probe needs no root and runs with a 3-second timeout; SMART reports a dying disk, while these counters report a filesystem whose errors are climbing on a healthy one. Non-zero counters mark the device DEGRADED and render a BTRFS section with the per-counter breakdown. A missing binary, an unreadable mount, or a host without Btrfs shows nothing or an explicit unavailable, never a clean zero the agent did not read. A mount with errors also shows when they were last detected. That time is whichever is later, the last time the agent saw a counter climb or the newest kernel journal error that names the mount's device, such as `BTRFS error (device sda1): ...`. The agent reads the journal at most once a minute by default. It ignores the counter summary the kernel logs whenever a filesystem with past errors is mounted, so a reboot does not count as a new error.

The agent also scans the kernel journal (`journalctl -k`) for Btrfs error messages, at most once every 60 seconds. To change that interval, set `MISSION_CONTROL_BTRFS_JOURNAL_INTERVAL` in the agent unit, in seconds. The agent keeps Btrfs state between runs in `~/.cache/mission-control/btrfs-state.json`, or under `$XDG_CACHE_HOME/mission-control/` when that is set. To store it elsewhere, set `MISSION_CONTROL_BTRFS_STATE_FILE` to a file path. If the file can't be read or written, the agent carries on without it.

Install smartmontools with the host's package manager:

```bash
# Debian or Ubuntu
sudo apt install smartmontools

# Arch Linux
sudo pacman -S smartmontools
```

Then check access as the user that runs the agent:

```bash
smartctl -n standby -H -j /dev/sda
```

Some systems allow drive diagnostics only for root, even with `smartctl` installed. Don't give the agent unrestricted sudo just for SMART data. If you need health reporting, use narrow device permissions or a sudo rule an administrator has reviewed. Mission Control treats missing health data as normal.

On a dedicated Linux host, the agent can call `smartctl` through non-interactive sudo:

```ini
Environment=MISSION_CONTROL_SMARTCTL_SUDO=1
```

This setting grants nothing by itself. An administrator must also allow the exact read-only command for each monitored drive. For example, `/etc/sudoers.d/mission-control-smart` could contain:

```sudoers
mission-control-user ALL=(root) NOPASSWD: /usr/sbin/smartctl -n standby\,3 -H -j /dev/sda, /usr/sbin/smartctl -n standby\,3 -H -j /dev/sdb
```

Sudo compares the arguments exactly, and the comma must be escaped as `\,`. A rule written for an older agent that ran `smartctl -H -j` no longer matches, and those drives show `SMART N/A` until you update it. Change the username and device paths for the host, and validate the file with `visudo`. Don't use wildcards, and don't grant general `smartctl`, shell, or sudo access.

## Tailscale usage

Install Tailscale on the dashboard host, the monitored machines, and the devices you browse from. Use each machine's Tailscale address or MagicDNS name as its endpoint. Then open the dashboard from any device on the tailnet:

```text
http://dashboard.example:8080
```

If UFW is enabled, allow the ports only on the Tailscale interface:

```bash
sudo ufw allow in on tailscale0 to any port 8080 proto tcp
sudo ufw allow in on tailscale0 to any port 4242 proto tcp
```

Don't forward these ports on your router. Use Tailscale grants or ACLs to limit which tailnet identities can reach the dashboard and agent ports.

## Security considerations

- The dashboard has no authentication of its own. The agent is open unless you set `MISSION_CONTROL_AGENT_TOKEN`, which then guards its data endpoints with one token shared by all agents and the dashboard.
- The dashboard rejects requests whose `Host` header isn't a private address or an allowed name, so a page on another site can't read it through DNS rebinding.
- Bind both only to trusted networks, preferably a tailnet with access controls.
- Never expose ports 4242, 4243, or 8080 to the public internet.
- The token travels over plain HTTP. Use it alongside a trusted network such as a tailnet, not instead of one.
- Keep real device configuration out of Git. The repository ignores both runtime JSON files and the uptime and problem history.
- Don't put auth keys, API tokens, passwords, or reusable Tailscale credentials in device configuration.
- Telemetry reveals host hardware, usage, service names, and container names. Treat it as private data.
- Docker group membership gives broad control of the host. Use a dedicated, trusted service user when possible.
- Check example configuration and screenshots for real identifiers before publishing changes.

## Tech stack

- React 19
- Vite 8
- Python standard library for the dashboard server and the Linux agent
- Lucide React icons
- systemd user services
- Tailscale for private networking

## License

Mission Control is available under the [MIT License](LICENSE).
