import test from 'node:test'
import assert from 'node:assert/strict'
import { appendHistory, createLivePoller, deviceEntry, restoreHistory, serializeHistory, validateLiveResponse } from '../src/live.js'

const live = (cpu, cores, collectedAt = `t${cpu}`) => ({ cpu, cores, processes: [], net_rx: 10, collectedAt })

test('history rolls per device, skips repeated readings, and marks gaps', () => {
  const add = (history, devices, now) => appendHistory(history, devices, { limit: 4, now, gapMs: 3000 })
  let history = add({}, { pc: live(10, [1, 2]), gone: live(5, [5]) }, 0)
  history = add(history, { pc: live(20, [3, 4]) }, 1000)
  assert.equal(history.gone, undefined, 'devices no longer reported are dropped')
  history = add(history, { pc: live(20, [3, 4]) }, 2000)
  assert.deepEqual(history.pc.cpu, [10, 20], 'a cached reading served twice is appended once')
  history = add(history, { pc: null }, 3000)
  history = add(history, { pc: null }, 4000)
  assert.deepEqual(history.pc.cpu, [10, 20, null], 'missing rounds break the line once')
  assert.deepEqual(history.pc.cores, [[1, 3, null], [2, 4, null]])
  history = add(history, { pc: { ...live(30, [5, 6]), net_rx: undefined } }, 5000)
  assert.deepEqual(history.pc.net_rx, [10, 10, null, null])
  history = add(history, { pc: live(40, [7, 8]) }, 60000)
  assert.deepEqual(history.pc.cpu, [null, 30, null, 40], 'a long pause such as a hidden tab breaks the line')
  assert.deepEqual(history.pc.times, [3000, 5000, 5000, 60000], 'every point, gaps included, has a time')
  assert.equal(history.pc.temperature.length, history.pc.cpu.length, 'temperature stays aligned with CPU')
  history = add(history, { pc: live(50, [1, 1, 1]) }, 61000)
  assert.deepEqual(history.pc.cores, [[1], [1], [1]], 'a new core count restarts per-core history')
})

test('live responses must map device ids to live objects or null', () => {
  assert.doesNotThrow(() => validateLiveResponse({ devices: { pc: live(1, []), old: null } }))
  for (const bad of [null, { devices: [] }, { devices: { pc: { cpu: 1 } } }]) assert.throws(() => validateLiveResponse(bad))
})

test('restored history trims every series to the recent window', () => {
  let history = appendHistory({}, { pc: live(10, [1]), old: live(5, []) }, { now: 1000 })
  const old = history.old
  history = appendHistory(history, { pc: live(20, [2, 3]) }, { now: 2000 })
  history = appendHistory(history, { pc: live(30, [4, 5]) }, { now: 3000 })
  const stored = serializeHistory({ ...history, old })
  assert.deepEqual(restoreHistory(stored, 3000).pc.cores, [[null, 2, 4], [null, 3, 5]])
  const { pc } = restoreHistory(stored, 122000)
  const { at, collectedAt, cores, ...series } = history.pc
  assert.deepEqual(restoreHistory(stored, 122000), {
    pc: {
      at,
      collectedAt,
      ...Object.fromEntries(Object.entries(series).map(([key, values]) => [key, values.slice(-2)])),
      cores,
    },
  })
  assert.deepEqual(pc.times, [2000, 3000])
  assert.deepEqual(restoreHistory(stored, 123001), {})
})

test('restore ignores invalid storage and drops malformed devices', () => {
  const history = appendHistory({}, { pc: live(20, [1]) }, { now: 1000 })
  const parsed = JSON.parse(serializeHistory(history))
  for (const bad of [null, '{', '[]', '{"version":1,"devices":[]}', JSON.stringify({ ...parsed, version: 2 })]) {
    assert.deepEqual(restoreHistory(bad, 1000), {})
  }
  const { pc } = parsed.devices
  const stored = JSON.stringify({
    ...parsed,
    devices: { pc, badTimes: { ...pc, times: ['1000'] }, badCpu: { ...pc, cpu: [] }, badCore: { ...pc, cores: [[]] } },
  })
  assert.deepEqual(restoreHistory(stored, 1000), history)
})

test('the first new reading breaks a restored trace even after a quick reload', () => {
  const history = appendHistory({}, { pc: live(10, [1]) }, { now: 1000 })
  const restored = restoreHistory(serializeHistory(history), 1100)
  const cached = appendHistory(restored, { pc: live(10, [1]) }, { now: 1200, restored })
  const next = appendHistory(cached, { pc: live(20, [2]) }, { now: 2000, restored })
  const following = appendHistory(next, { pc: live(30, [3]) }, { now: 3000, restored })
  assert.deepEqual(following.pc.times, [1000, 1000, 2000, 3000])
  assert.deepEqual(following.pc.cpu, [10, null, 20, 30])
  assert.deepEqual(following.pc.cores, [[1, null, 2, 3]])
})

test('prototype-named device ids are preserved and never leak Object.prototype properties', () => {
  const devices = Object.fromEntries([
    ['__proto__', live(15, [1, 2], 'p1')],
    ['toString', live(25, [3], 't1')],
    ['constructor', live(35, [4], 'c1')],
  ])
  const history = appendHistory({}, devices, { now: 1000 })
  for (const id of ['__proto__', 'toString', 'constructor']) {
    assert.equal(Object.hasOwn(history, id), true, `${id} is an own key after append`)
    assert.equal(deviceEntry(history, id)?.cpu.at(-1), devices[id].cpu)
    assert.equal(deviceEntry({}, id), undefined, `${id} does not leak from Object.prototype`)
  }
  const restored = restoreHistory(serializeHistory(history), 1000)
  for (const id of ['__proto__', 'toString', 'constructor']) {
    assert.equal(Object.hasOwn(restored, id), true, `${id} is an own key after restore`)
    assert.deepEqual(deviceEntry(restored, id), deviceEntry(history, id))
  }
})

test('backward clock steps clip future points on restore and keep appended times nondecreasing', () => {
  let history = appendHistory({}, { pc: live(10, [1], 't1') }, { now: 1000 })
  history = appendHistory(history, { pc: live(20, [2], 't2') }, { now: 2000 })
  history = appendHistory(history, { pc: live(30, [3], 't3') }, { now: 3000 })

  const clipped = restoreHistory(serializeHistory(history), 2500)
  assert.deepEqual(clipped.pc.times, [1000, 2000])
  assert.deepEqual(clipped.pc.cpu, [10, 20])
  assert.deepEqual(clipped.pc.cores, [[1, 2]])
  assert.equal(clipped.pc.at, 2000)
  assert.equal(clipped.pc.collectedAt, null)
  assert.deepEqual(restoreHistory(serializeHistory(history), 500), {})

  const stepped = appendHistory(history, { pc: live(40, [4], 't4') }, { now: 1500 })
  assert.deepEqual(stepped.pc.times, [-500, 500, 1500, 1500])
  assert.equal(stepped.pc.at, 1500)
  const missed = appendHistory(stepped, { pc: null }, { now: 1600 })
  assert.deepEqual(missed.pc.times, [-500, 500, 1500, 1500, 1600])
  assert.equal(missed.pc.at, 1600)
  assert.deepEqual(restoreHistory(serializeHistory(missed), 1600), missed)

  // A 1-hour backward step shifts prior points onto the new clock so normal polling recovers a full span.
  let longStep = appendHistory({}, { pc: live(10, [1], 'h0') }, { now: 4_000_000 })
  let clock = 400_000
  for (let i = 1; i <= 125; i++) {
    longStep = appendHistory(longStep, { pc: live(10 + (i % 50), [1], `h${i}`) }, { now: clock })
    clock += 1000
  }
  const lastNow = clock - 1000
  assert.equal(longStep.pc.times.length, 120)
  assert.equal(longStep.pc.times.at(-1) - longStep.pc.times[0], 119_000)
  assert.equal(longStep.pc.at, lastNow)
  assert.deepEqual(restoreHistory(serializeHistory(longStep), lastNow), longStep)
})

test('the live poller schedules itself, pauses while hidden, and resumes', async () => {
  const timers = []
  let shown = true
  const rounds = []
  const poller = createLivePoller({
    fetcher: async () => ({ ok: true, json: async () => ({ devices: {} }) }),
    onData: data => rounds.push(data),
    schedule: (fn, ms) => { timers.push({ fn, ms }); return timers.length },
    cancel: () => {},
    visible: () => shown,
  })
  await poller.resume()
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(rounds.length, 1)
  const next = timers.find(timer => timer.ms === 1000)
  assert.ok(next, 'the next round is scheduled one second out')
  shown = false
  const before = timers.length
  await next.fn()
  assert.equal(rounds.length, 1)
  assert.equal(timers.length, before, 'a hidden tab schedules nothing')
  shown = true
  poller.resume()
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(rounds.length, 2)
  poller.stop()
})
