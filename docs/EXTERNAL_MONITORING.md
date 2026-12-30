# External monitoring

Run the external monitor and a separate Mission Control dashboard on an off-site Linux VM. The monitor sends Discord alerts even if the home dashboard is down. It uses Python 3.12 or later and the standard library.

## Set up the off-site VM

1. Follow the dashboard build and private hosting instructions in the [README](../README.md). Configure the off-site dashboard's own device list and agent token as needed. Copy `external_monitor.py` alongside `dashboard_server.py` in the dashboard's install directory. The example unit expects `~/.local/share/mission-control-dashboard`.
2. Create private directories at `~/.config/mission-control-monitor` and `~/.local/state/mission-control-monitor`. Copy [external-monitor.example.json](../deploy/external-monitor.example.json) to the first as `config.json`, set mode 0600, and replace the example URLs. Use the same host IDs as the dashboard device list. Use stable service IDs and direct endpoints on the monitored host. A service check expects a 2xx response without a redirect and should point at a health endpoint that needs no credentials. The agent's check is `/api/health`. Use Tailscale policy to grant the VM access only to the hosts and ports it needs. Serve the dashboard privately within the tailnet.
3. Create `~/.config/mission-control-monitor/monitor.env` with mode 0600. Set `MISSION_CONTROL_DISCORD_WEBHOOK` to a Discord channel webhook URL and `MISSION_CONTROL_WATCHDOG_URL` to an HTTPS success ping URL. Each is optional. For Healthchecks.io, set the check period to the probe interval and allow enough grace for probe and network delays. Configure the dead-man notification independently of the monitor's Discord webhook. [Healthchecks.io Pinging API](https://healthchecks.io/docs/http_api/)
4. Install [mission-control-monitor.service](../deploy/mission-control-monitor.service) as a user unit and enable lingering for the VM's service account so the worker can start at boot. Run `systemctl --user daemon-reload` and `systemctl --user enable --now mission-control-monitor.service`. View status with `journalctl --user -u mission-control-monitor.service`. Restart this unit to reload the configuration or secret environment.
5. Set `MISSION_CONTROL_MONITOR_STATE` in the **off-site dashboard** environment to the absolute path to `~/.local/state/mission-control-monitor/state.json`. Run the monitor and dashboard as the same service account so the dashboard can read the file. Keep the state outside the dashboard's static files directory. After restarting the off-site dashboard, open `/api/monitor` and confirm the timestamp advances and any configured watchdog receives pings.

The worker takes an exclusive lock on its state path. Keep the state file when upgrading or restarting the worker. A corrupt or incompatible state file stops the worker with exit status 78. Systemd leaves it stopped so the operator can inspect the file. To roll back, disable the monitor unit and remove `MISSION_CONTROL_MONITOR_STATE` from the dashboard environment.

## Probe and notification behavior

- Each host gets an agent check and up to 16 extra service checks. A 2xx response passes. Any HTTP response is evidence of reachability at that endpoint. If every check lacks an HTTP response, the host is unreachable from this VM. Compare responding peers to assess a shared outage. DNS, routing, TLS, and individual listener failures can produce the same observation. An agent-only host has one signal, so configure another direct endpoint where possible.
- `failureThreshold` and `graceSeconds` both apply. The defaults are two consecutive samples and 30 seconds since the first failure. The interval defaults to 60 seconds and the per-request timeout to four seconds. Set the interval and watchdog grace to accommodate a full sweep. A restart or long gap resets unconfirmed failures and carries forward confirmed incidents. A gap is long when it exceeds twice the interval, or twice the time a round takes when every request times out, whichever is larger. Checks run 24 at a time, so a round that times out takes one timeout per 24 checks plus two for the watchdog and Discord.
- A host outage replaces service alerts with one grouped change. `recoveryThreshold` defaults to two consecutive reachable samples to confirm host recovery and two consecutive passing samples to clear each affected service. The recovery report lists any services still degraded. A restart or long gap resets recovery streaks.
- If all expected hosts enter an unreachable phase in the same sweep and at least two are expected, Discord gets one shared outage alert. It gets one grouped recovery when the affected hosts expected online again have confirmed reachability. Hosts currently scheduled offline or removed are listed separately. If one of those scheduled hosts is still unreachable when its offline hours end, Discord gets one new alert for it after the usual thresholds. The API keeps per-host incidents throughout.
- `offlineHours` is a daily `HH:MM-HH:MM` window that may cross midnight. Set `timezone` to an IANA name for the schedule. It defaults to UTC. `expectedOffline: true` applies the same suppression all day. The monitor keeps probing but suppresses Discord transitions and uptime accounting inside the window. Open incidents wait for the next eligible sample. Elapsed incident time measures wall time since the first observed failure, including any unobserved gaps.
- The watchdog pings after the monitor has saved a completed sweep, including sweeps with outages. Discord delivery has a separate queue. Failed sends retry in order and honor Discord's `Retry-After` response header. The queue keeps 256 messages, dropping the oldest on overflow and reporting the count in health. An interrupted send may lead to a duplicate if Discord received it before the monitor saved the acknowledgment. [Discord webhook API](https://github.com/discord/discord-api-docs/blob/main/developers/resources/webhook.mdx)

## Dashboard API

`GET /api/monitor` returns the latest saved snapshot from the off-site dashboard instance. Use the existing same-origin dashboard request flow. This endpoint is independent of `/api/devices`. All timestamps are UTC Unix **seconds**. HTTP 404 with `{"error":"External monitoring is disabled"}` means the state path is unset. HTTP 503 with `{"error":"External monitoring data unavailable"}` means the first usable snapshot is pending or the file cannot be read. A stale saved snapshot returns HTTP 200 with `health.stale: true`.

```ts
interface MonitorReport {
  schemaVersion: 1
  windowSeconds: 86400
  health: {
    lastCompletedAt: number
    intervalSeconds: number
    staleAfterSeconds: number
    stale: boolean
    watchdogConfigured: boolean
    lastWatchdogSuccessAt: number | null
    discordConfigured: boolean
    lastDiscordSuccessAt: number | null
    pendingNotifications: number
    droppedNotifications: number
  }
  hosts: Record<string, {
    status: "up" | "degraded" | "unreachable" | "expected_offline"
    reachable: boolean
    expectedOffline: boolean
    checks: Record<string, number | null>
    uptime: {
      upSeconds: number
      downSeconds: number
      observedSeconds: number
      percent: number | null
    }
  }>
  incidents: Array<{
    id: string
    hostId: string
    startedAt: number
    endedAt: number | null
    transitions: Array<{
      at: number
      kind: "host_unreachable" | "service_degradation" | "recovered" | "monitoring_removed"
      downServices: string[]
      recoveredServices: string[]
      removedServices?: string[]
      unreachableSince?: number
      hostDowntimeSeconds?: number
    }>
  }>
}
```

- `hosts` uses the configured host IDs. `checks` maps each service ID and the reserved `agent` ID to its HTTP status or `null` when no HTTP response was received. Host status reflects the raw check results, so it can change before an incident opens. An unhealthy host in a scheduled window has status `expected_offline`. An entirely healthy one still has status `up`.
- Uptime measures observed **host reachability** over the 24 hours ending at `health.lastCompletedAt`. A responding host counts as up even when individual checks fail. Each successful sweep accounts for the interval since the prior sweep using the current reachability result. Intervals touching a scheduled sample, a restart, or a long gap are excluded. `percent` is on a 0–100 scale and is `null` with zero observed seconds.
- Incidents are newest first by `startedAt`. `endedAt: null` means open. Transitions are in observation order. `unreachableSince` marks the start of a host-unreachable phase. `hostDowntimeSeconds` appears on the transition out of that phase. It measures elapsed time between the first failed sweep and the sweep that confirms recovery. Records include all open incidents, up to 200 closed incidents, and up to the most recent 200 transitions per incident.
- `health.staleAfterSeconds` is twice the configured interval. `health.stale` is calculated when the dashboard serves the report. If stale, show the snapshot as last known data. A configured watchdog or Discord destination can have a null last-success timestamp until its first successful delivery.
