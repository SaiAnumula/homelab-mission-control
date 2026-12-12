import test from 'node:test'
import assert from 'node:assert/strict'
import { appendHistory, createLivePoller, validateLiveResponse } from '../src/live.js'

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
