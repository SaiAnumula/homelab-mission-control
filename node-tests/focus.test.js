import test from 'node:test'
import assert from 'node:assert/strict'
import { alertCount, hostShortcut, selectedIndex, sortProcesses } from '../src/focus/focus.js'

test('bookmarks decode exact host IDs and fall back to the first host', () => {
  const devices = [{ id: 'pc' }, { id: 'srv #1/β' }]
  assert.equal(selectedIndex(devices, '#' + encodeURIComponent(devices[1].id)), 1)
  for (const hash of ['', '#gone', '#%ff']) assert.equal(selectedIndex(devices, hash), 0)
})

test('host keys wrap and ignore unavailable numbers', () => {
  assert.equal(hostShortcut('ArrowLeft', 0, 3), 2)
  assert.equal(hostShortcut('ArrowRight', 2, 3), 0)
  assert.equal(hostShortcut('2', 0, 3), 1)
  for (const key of ['4', '0', 'Tab']) assert.equal(hostShortcut(key, 0, 3), null)
  assert.equal(hostShortcut('ArrowRight', 0, 0), null)
})

test('process sorting is numeric, stable and keeps missing readings last in both directions', () => {
  const rows = Object.freeze([{ cpu: 2, memory: null }, { cpu: 12, memory: 1 }, { cpu: 12, memory: 10 }])
  assert.deepEqual(sortProcesses(rows, 'cpu', false), [rows[1], rows[2], rows[0]])
  assert.deepEqual(sortProcesses(rows, 'memory', false), [rows[2], rows[1], rows[0]])
  assert.deepEqual(sortProcesses(rows, 'memory', true), [rows[1], rows[2], rows[0]])
})

test('alerts count affected items once and ignore unverified health checks', () => {
  const device = {
    drives: [{ usage: 95, health: 'failing' }, { usage: 85, usage_status: 'ok' }],
    services: [{ state: 'failed' }],
    containers: [{ state: 'running' }, { state: 'running', health: 'starting' }],
    btrfs: [{ errors: { corruption_errs: 4 } }, { status: 'unavailable' }],
  }
  assert.equal(alertCount(device, 'degraded'), 4)
  assert.equal(alertCount(device, 'down'), 1)
  assert.equal(alertCount({}, 'degraded'), 1)
})
