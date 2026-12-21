import test from 'node:test'
import assert from 'node:assert/strict'
import { headerIncidents } from '../src/incidents.js'

const devices = [{ id: 'a', name: 'A' }, { id: 'b', name: 'B' }, { id: 'c', name: 'C' }, { id: 'd', name: 'D' }, { id: 'e', name: 'E' }]

test('header lists down and stale hosts in configuration order and keeps expected-offline and degraded hosts quiet', () => {
  const { telemetryFailed, hosts } = headerIncidents(devices, ['stale', 'up', 'offline', 'down', 'degraded'], false)
  assert.equal(telemetryFailed, false)
  assert.deepEqual(hosts, [{ id: 'a', name: 'A', status: 'stale' }, { id: 'd', name: 'D', status: 'down' }])
})

test('a failed telemetry request is one dashboard-wide failure, not an incident per host', () => {
  assert.deepEqual(headerIncidents(devices, devices.map(() => 'stale'), true), { telemetryFailed: true, hosts: [] })
  assert.deepEqual(headerIncidents([], [], true), { telemetryFailed: false, hosts: [] })
})

