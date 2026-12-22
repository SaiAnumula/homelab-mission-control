import test from 'node:test'
import assert from 'node:assert/strict'
import { createPoller, deviceStatus, primaryDisk, validateTelemetry } from '../src/polling.js'
import { validateLiveResponse } from '../src/live.js'
import { validateMonitorReport } from '../src/monitor/monitor.js'
import { createDemoFetch } from '../src/demo.js'
import { validateProblems } from '../src/timeline/timeline.js'
const data = { devices: [{ id: 'fixture', name: 'Fixture', online: true }] }
function harness(fetcher) {
  const timers = new Map(), events = []; let id = 0
  const poller = createPoller({ fetcher, onData: d => events.push(['data', d]), onError: e => events.push(['error', e]), onLoading: l => events.push(['loading', l]), schedule: (fn, delay) => { timers.set(++id, { fn, delay }); return id }, cancel: key => timers.delete(key) })
  return { poller, timers, events }
}
test('manual refresh coalesces with polling and schedules only after completion', async () => {
  let release, calls = 0
  const h = harness(() => { calls++; return new Promise(resolve => { release = resolve }) })
  const a = h.poller.refresh(), b = h.poller.refresh()
  await Promise.resolve(); assert.equal(calls, 1); assert.equal(h.timers.size, 1)
  release({ ok: true, json: async () => data }); await Promise.all([a, b])
  assert.equal(h.timers.size, 1); assert.equal([...h.timers.values()][0].delay, 10000)
  assert.deepEqual(h.events.map(e => e[0]), ['loading', 'data', 'loading']); h.poller.stop(); assert.equal(h.timers.size, 0)
})
test('timeout aborts request, reports stale state and allows next poll', async () => {
  const h = harness((_url, { signal }) => new Promise((_resolve, reject) => signal.addEventListener('abort', () => reject(Object.assign(Error(), { name: 'AbortError' })))))
  const pending = h.poller.refresh(); await Promise.resolve(); [...h.timers.values()][0].fn(); await pending
  assert.match(h.events[1][1], /timed out.*stale/); assert.equal([...h.timers.values()][0].delay, 1000); h.poller.stop()
})
test('unmount aborts and suppresses callbacks and future polls', async () => {
  let release, signal
  const h = harness((_url, options) => { signal = options.signal; return new Promise(resolve => { release = resolve }) })
  const pending = h.poller.refresh(); await Promise.resolve(); h.poller.stop(); assert.equal(signal.aborted, true)
  release({ ok: true, json: async () => data }); await pending
  assert.deepEqual(h.events, [['loading', true]]); assert.equal(h.timers.size, 0)
})
test('HTTP and malformed data fail visibly', async () => {
  for (const response of [{ ok: false }, { ok: true, json: async () => ({ devices: null }) }]) {
    const h = harness(async () => response); await h.poller.refresh(); assert.equal(h.events[1][0], 'error'); h.poller.stop()
  }
  assert.throws(() => validateTelemetry({ devices: [null] }))
  for (const malformed of [{ services: [{ name: 'fixture' }] }, { drives: {} }, { containers: [null] }, { specs: { cpu: {} } }, { btrfs: 'fixture' }, { agent_hash: 5 }, { btrfs: [{ mount: 1 }] }, { btrfs: [{ mount: '/', status: 'ok', errors: { corruption_errs: '5' } }] }]) assert.throws(() => validateTelemetry({ devices: [{ id: 'fixture', name: 'Fixture', online: true, ...malformed }] }))
})
test('status distinguishes down, degraded, stale and fresh up', () => {
  const fixture = { online: true, checkedAt: new Date(100000).toISOString() }
  assert.equal(deviceStatus(fixture, false, 100001), 'up')
  assert.equal(deviceStatus(fixture, true, 100001), 'stale')
  assert.equal(deviceStatus(fixture, false, 135000), 'up')
  assert.equal(deviceStatus(fixture, false, 135001), 'stale')
  assert.equal(deviceStatus({ ...fixture, online: false }, false, 100001), 'down')
  assert.equal(deviceStatus({ ...fixture, containers: [{ state: 'running', health: 'unhealthy' }] }, false, 100001), 'degraded')
  assert.equal(deviceStatus({ ...fixture, containers: [{ state: 'running', health: 'no_healthcheck' }] }, false, 100001), 'up')
  assert.equal(deviceStatus({ ...fixture, collectedAt: new Date(1).toISOString() }, false, 100001), 'stale')
  assert.equal(deviceStatus({ ...fixture, drives: [{ health: 'warning' }] }, false, 100001), 'degraded')
  assert.equal(deviceStatus({ ...fixture, status: 'degraded' }, false, 100001), 'degraded')
  assert.equal(deviceStatus({ ...fixture, online: false, status: 'offline' }, false, 100001), 'offline')
  assert.equal(deviceStatus({ ...fixture, online: false, status: 'offline' }, true, 100001), 'stale')
})

test('the server-assigned disk pressure class degrades the card', () => {
  const fixture = { online: true, checkedAt: new Date(100000).toISOString() }
  for (const drive of [{ usage_status: 'warning' }, { usage_status: 'critical', usage: 40 }]) {
    assert.equal(deviceStatus({ ...fixture, drives: [drive] }, false, 100001), 'degraded', JSON.stringify(drive))
  }
  // The server classifies every drive against its own ceilings; the browser does not re-derive from usage.
  for (const drive of [{ usage_status: 'ok', usage: 91 }, { usage_status: null }, { usage: 95 }, {}]) {
    assert.equal(deviceStatus({ ...fixture, drives: [drive] }, false, 100001), 'up', JSON.stringify(drive))
  }
})

test('btrfs device errors degrade the card, unknown does not', () => {
  const fixture = { online: true, checkedAt: new Date(100000).toISOString() }
  assert.equal(deviceStatus({ ...fixture, btrfs: [{ mount: '/', status: 'errors', errors: { corruption_errs: 5 }, total_errors: 5 }] }, false, 100001), 'degraded')
  assert.equal(deviceStatus({ ...fixture, btrfs: [{ mount: '/', status: 'unavailable', errors: null, total_errors: null }] }, false, 100001), 'up')
  assert.equal(deviceStatus({ ...fixture, btrfs: [] }, false, 100001), 'up')
  assert.equal(deviceStatus({ ...fixture }, false, 100001), 'up')
  assert.doesNotThrow(() => validateTelemetry({ devices: [{ id: 'fixture', name: 'Fixture', online: true, checkedAt: fixture.checkedAt, btrfs: [{ mount: '/', status: 'errors', errors: { corruption_errs: 5 }, total_errors: 5 }] }] }))
})

test('a synchronous transport failure releases pending for manual retry', async () => {
  let calls = 0
  const h = harness(() => { if (!calls++) throw new Error('fixture transport failure'); return Promise.resolve({ ok: true, json: async () => data }) })
  await h.poller.refresh(); assert.equal(h.events[1][0], 'error')
  await h.poller.refresh(); assert.equal(calls, 2); assert.equal(h.events[4][0], 'data'); h.poller.stop()
})

test('recovery snapshots poll quickly and explicit down survives old collection timestamps', async () => {
  for (const status of ['stale', 'down']) {
    const h = harness(async () => ({ ok: true, json: async () => ({ devices: [{ ...data.devices[0], status }] }) }))
    await h.poller.refresh()
    assert.equal([...h.timers.values()][0].delay, status === 'stale' ? 1000 : 10000)
    h.poller.stop()
    const device = { online: false, status, checkedAt: new Date(100000).toISOString(), collectedAt: new Date(0).toISOString() }
    assert.equal(deviceStatus(device, false, 100001), status)
    assert.equal(deviceStatus(device, true, 100001), 'stale')
  }
})

function clockedHarness(respond) {
  let clock = 0
  const timers = new Map(), delays = []; let id = 0
  const poller = createPoller({ fetcher: async () => respond(), onData() {}, onError() {}, onLoading() {}, onSchedule: delay => delays.push(delay), now: () => clock, schedule: (fn, delay) => { timers.set(++id, { fn, delay }); return id }, cancel: key => timers.delete(key) })
  return { poller, delays, poll: async at => { clock = at; await poller.refresh() } }
}

test('new problems poll fast, then fall back to the normal interval', async () => {
  let devices = [{ ...data.devices[0], status: 'stale', online: false }]
  const h = clockedHarness(() => ({ ok: true, json: async () => ({ devices }) }))
  await h.poll(0); await h.poll(14999); await h.poll(15000)
  devices = [{ ...data.devices[0], status: 'down', online: false }]; await h.poll(16000)
  devices = [{ ...data.devices[0], status: 'stale', online: false }]; await h.poll(30000)
  devices = data.devices; await h.poll(40000)
  devices = [{ ...data.devices[0], status: 'stale', online: false }]; await h.poll(50000)
  assert.deepEqual(h.delays, [1000, 1000, 10000, 10000, 10000, 10000, 1000])
  h.poller.stop()
})

test('an expected offline device never polls fast', async () => {
  const h = clockedHarness(() => ({ ok: true, json: async () => ({ devices: [{ ...data.devices[0], status: 'offline', online: false }] }) }))
  await h.poll(0)
  assert.deepEqual(h.delays, [10000])
  h.poller.stop()
})

test('a newly failing device polls fast even while another stays down', async () => {
  let devices = [{ id: 'a', name: 'A', online: false, status: 'down' }]
  const h = clockedHarness(() => ({ ok: true, json: async () => ({ devices }) }))
  await h.poll(0)
  devices = [...devices, { id: 'b', name: 'B', online: false, status: 'stale' }]; await h.poll(10000)
  assert.deepEqual(h.delays, [10000, 1000])
  h.poller.stop()
})

test('request failures poll fast, then fall back to the normal interval', async () => {
  let ok = false
  const h = clockedHarness(() => ok ? { ok: true, json: async () => data } : { ok: false })
  await h.poll(0); await h.poll(14999); await h.poll(15000)
  ok = true; await h.poll(20000)
  ok = false; await h.poll(30000)
  assert.deepEqual(h.delays, [1000, 1000, 10000, 10000, 1000])
  h.poller.stop()
})

test('HTTP errors surface server diagnostic messages and fall back on non-JSON bodies', async () => {
  const diagnostic = 'Device 2 has a duplicate id'
  const cases = [
    [{ ok: false, status: 503, json: async () => ({ error: diagnostic }) }, diagnostic],
    [{ ok: false, status: 502, json: async () => { throw new SyntaxError('Unexpected token <') } }, 'Telemetry service unavailable'],
    [{ ok: false, status: 503, json: async () => ({ error: '   ' }) }, 'Telemetry service unavailable'],
    [{ ok: false, status: 503, json: async () => null }, 'Telemetry service unavailable'],
  ]
  for (const [response, expected] of cases) {
    const h = harness(async () => response)
    await h.poller.refresh()
    assert.deepEqual(h.events[1], ['error', expected])
    h.poller.stop()
  }
})

test('createDemoFetch anchors historical timestamps while advancing live heartbeats', async () => {
  const base = 1_700_000_000
  let nowMs = (base + 3600) * 1000
  const payload = {
    generatedAt: base,
    devices: [{
      id: 'srv', name: 'Home Server', online: true, checkedAt: new Date(base * 1000).toISOString(),
      availability: { percent: 99.79, lastDownAt: new Date((base - 600) * 1000).toISOString() },
    }],
    live: [
      { srv: { cpu: 20, cores: [20], processes: [], collectedAt: new Date(base * 1000).toISOString() } },
      { srv: { cpu: 30, cores: [30], processes: [], collectedAt: new Date((base + 1) * 1000).toISOString() } },
    ],
    monitor: {
      schemaVersion: 1,
      windowSeconds: 86400,
      health: {
        lastCompletedAt: base - 15,
        intervalSeconds: 60,
        staleAfterSeconds: 180,
        stale: false,
        watchdogConfigured: true,
        lastWatchdogSuccessAt: base - 15,
        discordConfigured: true,
        lastDiscordSuccessAt: base - 300,
        pendingNotifications: 0,
        droppedNotifications: 0,
      },
      hosts: {
        srv: {
          status: 'up', reachable: true, expectedOffline: false, checks: { agent: 200 },
          uptime: { upSeconds: 86220, downSeconds: 180, observedSeconds: 86400, percent: 99.79 },
        },
      },
      incidents: [{
        id: 'inc-1', hostId: 'srv', startedAt: base - 600, endedAt: base - 300,
        transitions: [
          { at: base - 600, kind: 'host_unreachable', downServices: ['agent'], recoveredServices: [], unreachableSince: base - 600 },
          { at: base - 300, kind: 'recovered', downServices: [], recoveredServices: ['agent'], hostDowntimeSeconds: 300 },
        ],
      }],
    },
  }
  const problem = {
    device: 'srv', kind: 'service', subject: 'nginx.service', severity: 'warning', detail: 'failed', state: 'ended',
    start: new Date((base - 900) * 1000).toISOString(), end: null,
    lastSeenAt: new Date((base - 700) * 1000).toISOString(), goneAt: new Date((base - 300) * 1000).toISOString(),
  }
  let loads = 0
  const demoFetch = createDemoFetch('./demo.json', {
    now: () => nowMs,
    fetcher: async () => { loads++; return new Response(JSON.stringify({ ...payload, problems: [problem] })) },
  })
  const devices1 = validateTelemetry(await (await demoFetch('/api/devices')).json())
  assert.equal(devices1.devices[0].checkedAt, new Date(nowMs).toISOString())
  assert.equal(devices1.devices[0].availability.lastDownAt, new Date((base + 3000) * 1000).toISOString())

  const liveA = validateLiveResponse(await (await demoFetch('/api/live')).json())
  const monitor1 = validateMonitorReport(await (await demoFetch('/api/monitor')).json())
  assert.equal(monitor1.health.lastCompletedAt, base + 3600 - 15)
  assert.equal(monitor1.health.lastDiscordSuccessAt, base + 3600 - 300)
  assert.equal(monitor1.incidents[0].startedAt, base + 3600 - 600)
  assert.equal(monitor1.incidents[0].transitions[0].unreachableSince, base + 3600 - 600)
  const problems1 = validateProblems(await (await demoFetch('/api/problems')).json())
  assert.equal(problems1.problems[0].start, new Date((base + 3600 - 900) * 1000).toISOString())
  assert.equal(problems1.problems[0].goneAt, new Date((base + 3600 - 300) * 1000).toISOString())
  assert.equal(problems1.problems[0].end, null)

  // Advance clock by 200s (beyond monitor staleAfterSeconds): live heartbeats advance, history stays anchored.
  nowMs += 200_000
  const devices2 = validateTelemetry(await (await demoFetch('/api/devices')).json())
  const liveB = validateLiveResponse(await (await demoFetch('/api/live')).json())
  const monitor2 = validateMonitorReport(await (await demoFetch('/api/monitor')).json())

  const problems2 = validateProblems(await (await demoFetch('/api/problems')).json())
  assert.deepEqual(problems2.problems, problems1.problems)
  assert.equal(problems2.updatedAt, new Date(nowMs).toISOString())
  assert.equal(devices2.devices[0].checkedAt, new Date(nowMs).toISOString())
  assert.equal(devices2.devices[0].availability.lastDownAt, devices1.devices[0].availability.lastDownAt)
  assert.equal(liveA.devices.srv.cpu, 20)
  assert.equal(liveB.devices.srv.cpu, 30)
  assert.equal(liveB.devices.srv.collectedAt, new Date(nowMs).toISOString())
  assert.equal(monitor2.health.lastCompletedAt, base + 3800 - 15)
  assert.equal(monitor2.health.lastWatchdogSuccessAt, base + 3800 - 15)
  assert.equal(monitor2.health.lastDiscordSuccessAt, monitor1.health.lastDiscordSuccessAt)
  assert.equal(monitor2.incidents[0].startedAt, monitor1.incidents[0].startedAt)
  assert.equal(monitor2.incidents[0].endedAt, monitor1.incidents[0].endedAt)
  assert.equal(monitor2.incidents[0].transitions[1].at, monitor1.incidents[0].transitions[1].at)
  assert.equal(loads, 1)
})

test('the disk reading is labelled with the mount it was measured on', () => {
  const device = (mount, primary = true) => ({ usage: { disk: 95 }, drives: [{ mount: '/data', usage: 10 }, { mount, primary, usage: 95 }] })
  assert.deepEqual(primaryDisk(device('/home')), { usage: 95, label: '/home' })
  assert.deepEqual(primaryDisk(device('/')), { usage: 95, label: 'Root' })
  assert.deepEqual(primaryDisk(device(null)), { usage: 95, label: 'Disk' })
  assert.deepEqual(primaryDisk({ drives: [{ mount: '/data', usage: 10 }] }), { usage: 10, label: '/data' })
  assert.deepEqual(primaryDisk({ usage: { disk: 40 } }), { usage: 40, label: 'Disk' })
})
