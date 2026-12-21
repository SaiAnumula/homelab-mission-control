import test from 'node:test'
import assert from 'node:assert/strict'
import { severity } from '../src/severity.js'

test('severity uses inclusive utilization and temperature thresholds', () => {
  for (const key of ['cpu', 'gpu', 'memory', 'core']) {
    assert.deepEqual([79.9, 80, 94.9, 95, 100].map(value => severity(key, value)), [undefined, 'warn', 'warn', 'danger', 'danger'])
  }
  assert.deepEqual([74, 75, 89, 90].map(value => severity('temperature', value)), [undefined, 'warn', 'warn', 'danger'])
  assert.equal(severity('cpu', 0), undefined)
})

test('severity stays neutral for missing readings and non-percentage metrics', () => {
  for (const value of [null, undefined, NaN, Infinity, '96']) assert.equal(severity('cpu', value), undefined)
  for (const key of ['net_rx', 'net_tx', 'disk_read', 'disk']) assert.equal(severity(key, 99), undefined)
})
