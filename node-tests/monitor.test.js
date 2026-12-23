import test from 'node:test'
import assert from 'node:assert/strict'
import {
  classifyCheck,
  createMonitorPoller,
  describeTransition,
  formatAge,
  formatDuration,
  formatReachability,
  sortChecks,
  summarizeMonitor,
  validateMonitorReport,
} from '../src/monitor/monitor.js'

const NOW = 1_776_000_000

/** @param {Partial<import('../src/monitor/monitor.js').MonitorReport>} [overrides] */
function makeReport(overrides = {}) {
  return {
    schemaVersion: 1,
    windowSeconds: 86400,
    health: {
      lastCompletedAt: NOW - 20,
      intervalSeconds: 60,
      staleAfterSeconds: 120,
      stale: false,
      watchdogConfigured: true,
      lastWatchdogSuccessAt: NOW - 19,
      discordConfigured: true,
      lastDiscordSuccessAt: NOW - 3600,
      pendingNotifications: 0,
      droppedNotifications: 0,
      ...overrides.health,
    },
    hosts: overrides.hosts ?? {
      'home-node': {
        status: 'up',
        reachable: true,
        expectedOffline: false,
        checks: { agent: 200, dashboard: 200, photos: 200 },
        uptime: { upSeconds: 86340, downSeconds: 60, observedSeconds: 86400, percent: 99.93 },
      },
      'travel-node': {
        status: 'expected_offline',
        reachable: false,
        expectedOffline: true,
        checks: { agent: null },
        uptime: { upSeconds: 0, downSeconds: 0, observedSeconds: 0, percent: null },
      },
    },
    incidents: overrides.incidents ?? [
      {
        id: 'inc-resolved-1',
        hostId: 'home-node',
        startedAt: NOW - 7200,
        endedAt: NOW - 6900,
        transitions: [
          { at: NOW - 7200, kind: 'service_degradation', downServices: ['photos'], recoveredServices: [] },
          { at: NOW - 6900, kind: 'recovered', downServices: [], recoveredServices: ['photos'] },
        ],
      },
    ],
    ...('schemaVersion' in overrides ? { schemaVersion: overrides.schemaVersion } : {}),
    ...('windowSeconds' in overrides ? { windowSeconds: overrides.windowSeconds } : {}),
  }
}

function harness(fetcher, extra = {}) {
  const timers = new Map()
  /** @type {import('../src/monitor/monitor.js').MonitorState[]} */
  const states = []
  let id = 0
  const poller = createMonitorPoller({
    fetcher,
    onState: state => states.push(state),
    schedule: (fn, delay) => { timers.set(++id, { fn, delay }); return id },
    cancel: key => timers.delete(key),
    ...extra,
  })
  return { poller, timers, states }
}

test('404 disables external monitoring cleanly and stops background polling', async () => {
  const h = harness(async () => ({
    ok: false,
    status: 404,
    json: async () => ({ error: 'External monitoring is disabled' }),
  }))
  await h.poller.resume()
  const final = h.states.at(-1)
  assert.equal(final?.status, 'disabled')
  assert.equal(final?.report, null)
  assert.equal(final?.error, '')
  assert.equal(h.timers.size, 0)
  assert.deepEqual(summarizeMonitor(final, [], NOW), { visible: false })
  h.poller.stop()
})

test('503 surfaces a calm unavailable state and preserves last known snapshot on subsequent 503', async () => {
  let response = {
    ok: false,
    status: 503,
    json: async () => ({ error: 'External monitoring data unavailable' }),
  }
  const h = harness(async () => response)

  await h.poller.refresh()
  const initialUnavailable = h.states.at(-1)
  assert.equal(initialUnavailable?.status, 'unavailable')
  assert.equal(initialUnavailable?.report, null)
  assert.equal(h.timers.size, 1)

  const summary = summarizeMonitor(initialUnavailable, [], NOW)
  assert.equal(summary.visible, true)
  assert.equal(summary.mode, 'unavailable')
  assert.equal(summary.headline, 'Monitor snapshot unavailable')
  assert.equal(summary.error, 'External monitoring data unavailable')
  assert.match(summary.guidance ?? '', /mission-control-monitor\.service/)

  // Once a 200 arrives, a later 503 keeps the last known report with a refresh warning.
  const report = makeReport()
  response = { ok: true, status: 200, json: async () => report }
  await h.poller.refresh()
  assert.equal(h.states.at(-1)?.status, 'ready')

  response = {
    ok: false,
    status: 503,
    json: async () => ({ error: 'External monitoring data unavailable' }),
  }
  await h.poller.refresh()
  const degradedRefresh = h.states.at(-1)
  assert.equal(degradedRefresh?.status, 'unavailable')
  assert.ok(degradedRefresh?.report)

  const cachedSummary = summarizeMonitor(degradedRefresh, [], NOW)
  assert.equal(cachedSummary.mode, 'ready')
  assert.match(cachedSummary.refreshWarning ?? '', /last known snapshot/i)
  h.poller.stop()
})

test('healthy snapshot with resolved history renders reachability, checks, and resolved incidents', async () => {
  const report = makeReport()
  const h = harness(async () => ({ ok: true, status: 200, json: async () => report }))
  await h.poller.refresh()
  const state = h.states.at(-1)
  assert.equal(state?.status, 'ready')

  const devices = [
    { id: 'home-node', name: 'Home Server' },
    { id: 'travel-node', name: 'Travel Laptop' },
  ]
  const summary = summarizeMonitor(state, devices, NOW)
  assert.equal(summary.visible, true)
  assert.equal(summary.mode, 'ready')
  assert.equal(summary.tone, 'healthy')
  assert.equal(summary.headline, 'All monitored hosts healthy')
  assert.equal(summary.staleWarning, null)
  assert.equal(summary.health?.lastSweepAge, '20s ago')
  assert.equal(summary.health?.channels.length, 2)

  // Up host sorted before expected_offline host.
  assert.deepEqual(summary.hosts.map(host => host.id), ['home-node', 'travel-node'])
  assert.equal(summary.hosts[0].name, 'Home Server')
  assert.equal(summary.hosts[0].statusLabel, 'Healthy')
  assert.equal(summary.hosts[0].uptime.percentLabel, '99.93%')
  assert.equal(summary.hosts[0].uptime.downLabel, '1m down')
  assert.equal(summary.hosts[1].statusLabel, 'Expected offline')
  assert.equal(summary.hosts[1].uptime.percentLabel, '—')
  assert.equal(summary.hosts[1].uptime.observedLabel, 'No 24h samples yet')

  assert.equal(summary.openIncidents.length, 0)
  assert.equal(summary.resolvedIncidents.length, 1)
  assert.equal(summary.resolvedIncidents[0].hostName, 'Home Server')
  assert.equal(summary.resolvedIncidents[0].durationLabel, '5m')
  assert.deepEqual(summary.resolvedIncidents[0].affectedServices, ['photos'])
  assert.equal(summary.resolvedIncidents[0].transitions.length, 2)
  h.poller.stop()
})

test('active host outage and partial service degradation distinguish open incidents and transitions', () => {
  const report = makeReport({
    hosts: {
      'home-node': {
        status: 'degraded',
        reachable: true,
        expectedOffline: false,
        checks: { media: 200, agent: 200, photos: 503, dashboard: null },
        uptime: { upSeconds: 85000, downSeconds: 1400, observedSeconds: 86400, percent: 98.38 },
      },
      'backup-node': {
        status: 'unreachable',
        reachable: false,
        expectedOffline: false,
        checks: { agent: null, sync: null },
        uptime: { upSeconds: 80000, downSeconds: 6400, observedSeconds: 86400, percent: 92.59 },
      },
      'quiet-node': {
        status: 'up',
        reachable: true,
        expectedOffline: true,
        checks: { agent: 200 },
        uptime: { upSeconds: 43200, downSeconds: 0, observedSeconds: 43200, percent: 100 },
      },
    },
    incidents: [
      {
        id: 'inc-open-host',
        hostId: 'backup-node',
        startedAt: NOW - 420,
        endedAt: null,
        transitions: [
          {
            at: NOW - 420,
            kind: 'host_unreachable',
            downServices: ['agent', 'sync'],
            recoveredServices: [],
            unreachableSince: NOW - 420,
          },
        ],
      },
      {
        id: 'inc-open-service',
        hostId: 'home-node',
        startedAt: NOW - 900,
        endedAt: null,
        transitions: [
          {
            at: NOW - 900,
            kind: 'host_unreachable',
            downServices: ['agent', 'dashboard', 'photos'],
            recoveredServices: [],
            unreachableSince: NOW - 900,
          },
          {
            at: NOW - 600,
            kind: 'service_degradation',
            downServices: ['dashboard', 'photos'],
            recoveredServices: ['agent'],
            hostDowntimeSeconds: 300,
          },
        ],
      },
      {
        id: 'inc-removed',
        hostId: 'home-node',
        startedAt: NOW - 5000,
        endedAt: NOW - 4900,
        transitions: [
          { at: NOW - 5000, kind: 'service_degradation', downServices: ['legacy'], recoveredServices: [] },
          { at: NOW - 4900, kind: 'monitoring_removed', downServices: [], recoveredServices: [], removedServices: ['legacy'] },
        ],
      },
    ],
  })

  const summary = summarizeMonitor(
    { status: 'ready', report, error: '', loading: false },
    [{ id: 'home-node', name: 'Home Server' }, { id: 'backup-node', name: 'Backup NAS' }],
    NOW,
  )

  assert.equal(summary.tone, 'danger')
  assert.equal(summary.headline, '1 host unreachable')
  // Hosts sorted by severity: unreachable -> degraded -> up.
  assert.deepEqual(summary.hosts.map(host => host.id), ['backup-node', 'home-node', 'quiet-node'])
  assert.equal(summary.hosts[0].statusLabel, 'Host unreachable')
  assert.equal(summary.hosts[1].statusLabel, 'Service degraded')
  assert.equal(summary.hosts[2].statusLabel, 'Healthy · quiet window')
  // Checks sorted failing first, then passing with agent first.
  assert.deepEqual(summary.hosts[1].checks.map(c => `${c.id}:${c.display}`), [
    'dashboard:no resp',
    'photos:503',
    'agent:200',
    'media:200',
  ])

  assert.equal(summary.openIncidents.length, 2)
  assert.equal(summary.openIncidents[0].tone, 'danger')
  assert.equal(summary.openIncidents[0].kindLabel, 'Host unreachable')
  assert.equal(summary.openIncidents[0].durationLabel, 'Ongoing · 7m')
  assert.equal(summary.openIncidents[1].tone, 'warn')
  assert.equal(summary.openIncidents[1].kindLabel, 'Service degraded')
  assert.deepEqual(summary.openIncidents[1].affectedServices, ['dashboard', 'photos'])
  assert.match(summary.openIncidents[1].transitions[1].detail, /Down: dashboard, photos/)
  assert.match(summary.openIncidents[1].transitions[1].detail, /Recovered: agent/)
  assert.match(summary.openIncidents[1].transitions[1].detail, /Host down 5m/)

  assert.equal(summary.resolvedIncidents.length, 1)
  assert.equal(summary.resolvedIncidents[0].transitions[1].label, 'Monitoring removed')
  assert.match(summary.resolvedIncidents[0].transitions[1].detail, /Removed: legacy/)

  // The outage host answers again before the monitor closes its incident.
  Object.assign(report.hosts['backup-node'], { status: 'up', reachable: true, checks: { agent: 200, sync: 200 } })
  const recovering = summarizeMonitor({ status: 'ready', report, error: '', loading: false }, [], NOW)
  assert.equal(recovering.headline, '1 host recovering')
  assert.equal(recovering.tone, 'warn')
  assert.equal(recovering.openIncidents[0].kindLabel, 'Host recovering')
  assert.equal(recovering.openIncidents[0].tone, 'warn')
})

test('stale snapshot warns clearly while displaying last known data and notification queue health', () => {
  const staleReport = makeReport({
    health: {
      lastCompletedAt: NOW - 900,
      intervalSeconds: 60,
      staleAfterSeconds: 120,
      stale: true,
      watchdogConfigured: true,
      lastWatchdogSuccessAt: null,
      discordConfigured: true,
      lastDiscordSuccessAt: NOW - 1800,
      pendingNotifications: 3,
      droppedNotifications: 1,
    },
    incidents: [],
  })

  const summary = summarizeMonitor({ status: 'ready', report: staleReport, error: '', loading: false }, [], NOW)
  assert.equal(summary.tone, 'warn')
  assert.equal(summary.headline, 'Monitor snapshot stale')
  assert.match(summary.staleWarning ?? '', /15m ago.*stale after 2m.*last known data/i)
  assert.equal(summary.hosts.length, 2)
  assert.deepEqual(
    summary.health?.channels.map(c => `${c.id}:${c.value}:${c.tone}`),
    [
      'watchdog:no ping yet:neutral',
      'discord:30m ago:neutral',
      'pending:3 pending:warn',
      'dropped:1:warn',
    ],
  )

  const aheadReport = makeReport({
    health: {
      lastCompletedAt: NOW + 120,
      intervalSeconds: 60,
      staleAfterSeconds: 120,
      stale: true,
      watchdogConfigured: false,
      lastWatchdogSuccessAt: null,
      discordConfigured: false,
      lastDiscordSuccessAt: null,
      pendingNotifications: 0,
      droppedNotifications: 0,
    },
    incidents: [],
  })
  const aheadSummary = summarizeMonitor({ status: 'ready', report: aheadReport, error: '', loading: false }, [], NOW)
  assert.match(aheadSummary.staleWarning ?? '', /differs from the current clock/i)
})

test('validation rejects malformed reports and poller handles timeout cleanly', async () => {
  assert.throws(() => validateMonitorReport(null))
  assert.throws(() => validateMonitorReport({ ...makeReport(), schemaVersion: 2 }))
  assert.throws(() => validateMonitorReport(makeReport({ hosts: { a: { status: 'bogus', reachable: true, expectedOffline: false, checks: {}, uptime: { upSeconds: 0, downSeconds: 0, observedSeconds: 0, percent: null } } } })))
  assert.throws(() => validateMonitorReport(makeReport({ incidents: [{ id: '1', hostId: 'a', startedAt: 1, endedAt: null, transitions: [{ at: 1, kind: 'unknown', downServices: [], recoveredServices: [] }] }] })))

  const h = harness((_url, { signal }) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(Object.assign(new Error('Aborted'), { name: 'AbortError' })))
  }))
  const pending = h.poller.refresh()
  await Promise.resolve()
  ;[...h.timers.values()][0].fn()
  await pending
  assert.equal(h.states.at(-1)?.status, 'error')
  assert.match(h.states.at(-1)?.error ?? '', /timed out/i)
  h.poller.stop()
  assert.equal(h.timers.size, 0)
})

test('formatting helpers handle edge cases cleanly', () => {
  assert.equal(formatDuration(0), '0s')
  assert.equal(formatDuration(45), '45s')
  assert.equal(formatDuration(125), '2m 5s')
  assert.equal(formatDuration(900), '15m')
  assert.equal(formatDuration(7500), '2h 5m')
  assert.equal(formatDuration(90000), '1d 1h')
  assert.equal(formatAge(NOW - 3, NOW), 'just now')
  assert.equal(formatAge(NOW + 20, NOW), 'clock mismatch')
  assert.equal(formatReachability(null), '—')
  assert.equal(formatReachability(100), '100%')
  assert.equal(formatReachability(99.998), '99.99%')
  assert.equal(formatReachability(99.98), '99.98%')
  assert.equal(formatReachability(99.45), '99.45%')
  assert.equal(formatReachability(92.54), '92.5%')
  assert.equal(classifyCheck('photos', 302).state, 'warn')
  assert.equal(classifyCheck('photos', 503).state, 'fail')
  assert.equal(classifyCheck('agent', 204).state, 'ok')
  assert.deepEqual(sortChecks({ z: 200, agent: 200, a: 200 }).map(c => c.id), ['agent', 'a', 'z'])
  assert.equal(describeTransition({ at: NOW, kind: 'recovered', downServices: [], recoveredServices: ['agent'] }).tone, 'healthy')
})
