import test from 'node:test'
import assert from 'node:assert/strict'
import { appendHistory, createLivePoller, validateLiveResponse } from '../src/live.js'

const live = (cpu, cores) => ({ cpu, cores, processes: [], net_rx: 10 })

test('history rolls per device, survives a missed round, and restarts when the core count changes', () => {
  let history = appendHistory({}, { pc: live(10, [1, 2]), gone: live(5, [5]) }, 3)
  history = appendHistory(history, { pc: live(20, [3, 4]) }, 3)
  assert.equal(history.gone, undefined, 'devices no longer reported are dropped')
  history = appendHistory(history, { pc: null }, 3)
  assert.deepEqual(history.pc.cpu, [10, 20], 'a round without data keeps the graph')
  history = appendHistory(history, { pc: live(30, [5, 6]) }, 3)
  history = appendHistory(history, { pc: { ...live(40, [7, 8]), net_rx: undefined } }, 3)
  assert.deepEqual(history.pc.cpu, [20, 30, 40])
  assert.deepEqual(history.pc.cores, [[3, 5, 7], [4, 6, 8]])
  assert.deepEqual(history.pc.net_rx, [10, 10, null])
  history = appendHistory(history, { pc: live(50, [1, 1, 1]) }, 3)
  assert.deepEqual(history.pc.cores, [[1], [1], [1]])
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
