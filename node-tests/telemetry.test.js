import test from 'node:test'
import assert from 'node:assert/strict'
import { collectDevices, createCachedCollector, createLiveMonitor, fetchTelemetry, driveUsageStatus, resolveDiskThresholds, MAX_HEALTH_BYTES, MAX_TELEMETRY_BYTES, publicDevice, readJson, validateDevices, validateLive } from '../telemetry.js'
const device = { id: 'fixture', name: 'Fixture', endpoint: 'demo', token: 'fixture-only' }
test('configuration errors fail explicitly before collecting', async () => {
  for (const invalid of [[{ ...device, label: {} }], {}, [device, device], [{ ...device, endpoint: 'file:///fixture' }], [{ ...device, endpoint: 'https://user:password@example.invalid' }]]) assert.throws(() => validateDevices(invalid))
  let calls = 0
  await assert.rejects(collectDevices({}, () => { calls++ }))
  assert.equal(calls, 0)
})
test('public response excludes credentials and honors configured identity', () => {
  const result = publicDevice(device, { online: true, id: 'spoofed', name: 'spoofed', token: 'secret', endpoint: 'secret', usage: { cpu: 5, token: 'secret' }, agent_hash: '0123456789ab' }, 'fixture-time')
  assert.equal(result.id, 'fixture'); assert.equal(result.name, 'Fixture')
  assert.equal(result.agent_hash, '0123456789ab')
  assert.equal(result.token, undefined); assert.equal(result.endpoint, undefined)
  assert.deepEqual(result.usage, { cpu: 5 })
})
test('invalid payload and failed probes produce isolated down states without leaked error details', async () => {
  const result = await collectDevices([device], async () => { throw new Error('secret URL') }, () => 'fixture-time')
  assert.equal(result[0].online, false); assert.equal(result[0].checkedAt, 'fixture-time')
  assert.equal(JSON.stringify(result).includes('secret'), false)
  for (const stats of [null, { online: true, uptime: NaN }, { online: 'yes' }, { online: true, containers: {} }, { online: true, services: [{ name: 'fixture' }] }, { online: true, specs: { cpu: {} } }, { online: true, usage: { cpu: 'high' } }, { online: true, agent_hash: 5 }]) assert.throws(() => publicDevice(device, stats))
})
test('concurrent requests share collection and TTL limits repeated probes', async () => {
  let calls = 0, clock = 0, release
  const cached = createCachedCollector(() => { calls++; return new Promise(resolve => { release = resolve }) }, { now: () => clock })
  const a = cached(), b = cached()
  await Promise.resolve(); assert.equal(calls, 1)
  release('data'); assert.equal(await a, 'data'); assert.equal(await b, 'data')
  clock = 9999; assert.equal(await cached(), 'data'); assert.equal(calls, 1)
  clock = 10000; const c = cached(); await Promise.resolve(); release('new'); assert.equal(await c, 'new'); assert.equal(calls, 2)
})
test('failed collections can retry without poisoning cache', async () => {
  let calls = 0
  const cached = createCachedCollector(async () => { if (!calls++) throw Error('fixture'); return 'recovered' })
  await assert.rejects(cached()); assert.equal(await cached(), 'recovered')
})

test('a failing docker collector degrades instead of reading as zero containers', () => {
  const base = { online: true, usage: { cpu: 5 }, containers: [] }
  for (const healthy of ['ok', 'absent']) {
    const result = publicDevice(device, { ...base, docker_status: healthy })
    assert.equal(result.status, 'up'); assert.equal(result.docker_status, healthy)
  }
  const failed = publicDevice(device, { ...base, docker_status: 'error', error: 'Docker status check failed' })
  assert.equal(failed.status, 'degraded')
  assert.equal(failed.docker_status, 'error')
  assert.equal(failed.error, 'Docker status check failed')
  assert.equal(publicDevice(device, { ...base, error: 'Docker status unavailable' }).status, 'degraded')
  assert.equal(publicDevice(device, { ...base, error: null }).status, 'up')
  for (const invalid of [{ ...base, docker_status: 5 }, { ...base, error: 5 }]) assert.throws(() => publicDevice(device, invalid))
})

test('btrfs device errors degrade the node dashboard exactly like the python one', () => {
  const base = { online: true, usage: { cpu: 5 } }
  const clean = { corruption_errs: 0, read_io_errs: 0, write_io_errs: 0, flush_io_errs: 0, generation_errs: 0 }
  const corrupt = { ...clean, corruption_errs: 5 }
  for (const btrfs of [
    [{ mount: '/', status: 'errors', errors: corrupt, total_errors: 5 }],
    // Counters are trusted even if the status field disagrees.
    [{ mount: '/', status: 'ok', errors: corrupt, total_errors: 5 }],
  ]) {
    assert.equal(publicDevice(device, { ...base, btrfs }).status, 'degraded', JSON.stringify(btrfs))
  }
  for (const btrfs of [
    [],
    [{ mount: '/', status: 'ok', errors: clean, total_errors: 0 }],
    [{ mount: '/', status: 'unavailable', errors: null, total_errors: null }],
  ]) {
    assert.equal(publicDevice(device, { ...base, btrfs }).status, 'up', JSON.stringify(btrfs))
  }
  // The field is additive: agents without the collector simply omit it.
  assert.equal(publicDevice(device, { ...base }).btrfs, undefined)
  assert.equal(publicDevice(device, { ...base, btrfs: null }).btrfs, undefined)
  assert.deepEqual(publicDevice(device, { ...base, btrfs: [{ mount: '/', status: 'errors', errors: corrupt, total_errors: 5 }] }).btrfs,
    [{ mount: '/', status: 'errors', errors: corrupt, total_errors: 5 }])
  assert.deepEqual(
    publicDevice(device, { ...base, btrfs: [{ mount: '/', status: 'errors', errors: corrupt, total_errors: 5, last_error_at: '2026-12-07T05:10:00+00:00' }] }).btrfs,
    [{ mount: '/', status: 'errors', errors: corrupt, total_errors: 5, last_error_at: '2026-12-07T05:10:00+00:00' }])
  for (const invalid of [{}, [null], [{ mount: 1, status: 'errors' }], [{ mount: '/', status: 'errors', errors: { corruption_errs: '5' } }], [{ mount: '/', status: 'errors', total_errors: '5' }], [{ mount: '/', status: 'errors', last_error_at: 123 }]]) {
    assert.throws(() => publicDevice(device, { ...base, btrfs: invalid }), undefined, JSON.stringify(invalid))
  }
})

test('disk pressure thresholds degrade the node dashboard like the python one', () => {
  const base = { online: true, usage: { cpu: 5 } }
  // Newer agents send usage_status; older ones only the rounded usage number,
  // and both get identical threshold semantics from publicDevice.
  for (const drive of [{ usage_status: 'warning' }, { usage_status: 'critical' }, { usage: 80 }, { usage: 90 }]) {
    assert.equal(publicDevice(device, { ...base, drives: [drive] }).status, 'degraded', JSON.stringify(drive))
  }
  // An agent with custom ceilings has already classified the drive; 91% can be ok.
  for (const drive of [{ usage_status: 'ok', usage: 76 }, { usage_status: 'ok', usage: 91 }, { usage: 76 }, { usage: null }, {}]) {
    assert.equal(publicDevice(device, { ...base, drives: [drive] }).status, 'up', JSON.stringify(drive))
  }
  const healthy = publicDevice(device, { ...base, drives: [{ usage_status: 'ok', usage: 76 }] })
  assert.equal(healthy.drives[0].usage_status, 'ok')
  assert.equal(driveUsageStatus({ usage_status: 'critical', usage: 40 }), 'critical')
  assert.equal(driveUsageStatus({ usage: 90 }), 'critical')
  assert.equal(driveUsageStatus({ usage: 80 }), 'warning')
  assert.equal(driveUsageStatus({ usage: 76 }), null)
})

const streamOf = (...chunks) => new ReadableStream({ start(controller) { for (const chunk of chunks) controller.enqueue(chunk); controller.close() } })
const timeoutError = () => Object.assign(new Error('fixture timeout'), { name: 'TimeoutError' })

test('remote telemetry caps the response body like the python dashboard', async () => {
  const payload = '{"online":true}'
  // A body at exactly the limit parses; one byte over is rejected.
  const exact = await readJson({ ok: true, body: streamOf(new TextEncoder().encode(payload)) }, payload.length)
  assert.equal(exact.online, true)
  await assert.rejects(readJson({ ok: true, body: streamOf(new TextEncoder().encode(payload)) }, payload.length - 1), /size limit/)

  // The full 1 MiB stats ceiling applies to a chunked stream, stops reading
  // instead of buffering, and is never retried like a timeout would be.
  const body = 'x'.repeat(MAX_TELEMETRY_BYTES + 1)
  let calls = 0, cancelled = false
  const fetchFn = async () => {
    calls++
    return { ok: true, body: new ReadableStream({
      start(controller) { controller.enqueue(new TextEncoder().encode(body)) },
      cancel() { cancelled = true },
    }) }
  }
  await assert.rejects(fetchTelemetry('http://fixture.example/api/agent/stats', { fetchFn }), /size limit/)
  assert.equal(calls, 1)
  assert.equal(cancelled, true)

  // Responses without a stream body (for example a 204) get the same ceiling.
  await assert.rejects(readJson({ ok: true, body: null, text: async () => body }, MAX_TELEMETRY_BYTES), /size limit/)
  const textOnly = await readJson({ ok: true, body: null, text: async () => payload }, MAX_TELEMETRY_BYTES)
  assert.equal(textOnly.online, true)
})

test('a transient timeout retries exactly once with a shorter timeout', async () => {
  const durations = []
  const timeoutSignal = ms => { durations.push(ms); return AbortSignal.timeout(ms) }
  let calls = 0
  const fetchFn = async () => {
    if (!calls++) throw timeoutError()
    return { ok: true, body: streamOf(new TextEncoder().encode('{"online":true}')) }
  }
  const result = await fetchTelemetry('http://fixture.example/api/agent/stats', { fetchFn, timeoutSignal })
  assert.equal(result.online, true)
  assert.equal(calls, 2)
  assert.deepEqual(durations, [4000, 3000])
})

test('a persistent timeout stops after one retry and other failures never retry', async () => {
  const durations = []
  const timeoutSignal = ms => { durations.push(ms); return AbortSignal.timeout(ms) }
  let calls = 0
  await assert.rejects(fetchTelemetry('http://fixture.example/api/agent/stats', {
    fetchFn: async () => { calls++; throw timeoutError() }, timeoutSignal,
  }), error => error.name === 'TimeoutError')
  assert.equal(calls, 2)
  assert.deepEqual(durations, [4000, 3000])

  durations.length = 0
  for (const failure of [async () => { throw new Error('secret fixture URL') }, async () => ({ ok: false, status: 500 })]) {
    let attempts = 0
    await assert.rejects(fetchTelemetry('http://fixture.example/api/agent/stats', {
      fetchFn: async () => { attempts++; return failure() }, timeoutSignal,
    }), /secret fixture URL|Telemetry unavailable/)
    assert.equal(attempts, 1)
  }
  assert.deepEqual(durations, [4000, 4000])  // one signal per failure; no second attempt
})

test('health checks stay single attempt with a 16 KiB ceiling', async () => {
  assert.equal(MAX_HEALTH_BYTES, 16 * 1024)
  const durations = []
  const timeoutSignal = ms => { durations.push(ms); return AbortSignal.timeout(ms) }
  let calls = 0
  await assert.rejects(fetchTelemetry('http://fixture.example/api/health', {
    timeouts: [1000], maxBytes: MAX_HEALTH_BYTES, timeoutSignal,
    fetchFn: async () => { calls++; throw timeoutError() },
  }), error => error.name === 'TimeoutError')
  assert.equal(calls, 1)  // health is one attempt; only stats get the retry
  assert.deepEqual(durations, [1000])
  const payload = await fetchTelemetry('http://fixture.example/api/health', {
    timeouts: [1000], maxBytes: MAX_HEALTH_BYTES, timeoutSignal,
    fetchFn: async () => ({ ok: true, body: streamOf(new TextEncoder().encode('{"ok":true}')) }),
  })
  assert.equal(payload.ok, true)
  await assert.rejects(fetchTelemetry('http://fixture.example/api/health', {
    timeouts: [1000], maxBytes: MAX_HEALTH_BYTES, timeoutSignal,
    fetchFn: async () => ({ ok: true, body: streamOf(new TextEncoder().encode('x'.repeat(MAX_HEALTH_BYTES + 1))) }),
  }), /size limit/)
})

test('disk threshold overrides reject non-numeric, out-of-range, and inverted values', () => {
  assert.deepEqual(resolveDiskThresholds('75', '85'), { warning: 75, critical: 85 })
  assert.deepEqual(resolveDiskThresholds(undefined, undefined), { warning: 80, critical: 90 })
  for (const [w, c] of [['abc', '90'], ['80', 'NaN'], ['90', '80'], ['85', '85'], ['-5', '90'], ['80', '101'], ['Infinity', '90']]) {
    assert.deepEqual(resolveDiskThresholds(w, c), { warning: 80, critical: 90 })
  }
})

test('live telemetry keeps public fields and rejects malformed values like the python dashboard', () => {
  const live = { online: true, cpu: 40, cores: [10, 70], load: [1, 0.5, 0.2], endpoint: 'http://private.example', processes: [{ pid: 7, name: 'game', cpu: 30.5, memory: 2, cmdline: 'secret' }] }
  const clean = validateLive(live)
  assert.equal(clean.endpoint, undefined)
  assert.deepEqual(clean.processes, [{ pid: 7, name: 'game', cpu: 30.5, memory: 2 }])
  assert.equal(clean.gpu, null)
  for (const bad of [{ ...live, cpu: '40' }, { ...live, cores: [1, null] }, { ...live, cores: Array(2000).fill(0) }, { ...live, load: [1, 2, 3, 4] }, { ...live, processes: [{ pid: '7', name: 'x', cpu: 1 }] }, { ...live, online: false }]) {
    assert.throws(() => validateLive(bad))
  }
})

test('the live monitor never waits on fetches and backs off failing and old agents', async () => {
  let clock = 0
  const calls = []
  const gates = {}
  const outcomes = { pc: { online: true, cpu: 1 }, old: Object.assign(new Error('Telemetry unavailable'), { status: 404 }), flaky: { online: true, cpu: 2 } }
  const collect = device => {
    calls.push(device.id)
    return new Promise((resolve, reject) => { gates[device.id] = () => (outcomes[device.id] instanceof Error ? reject : resolve)(outcomes[device.id]) })
  }
  const devices = [{ id: 'pc', name: 'PC', endpoint: 'demo' }, { id: 'old', name: 'Old', endpoint: 'http://old.example' }, { id: 'flaky', name: 'Flaky', endpoint: 'http://flaky.example' }]
  const monitor = createLiveMonitor({ collect, now: () => clock })
  assert.deepEqual(monitor.get(devices).devices, { pc: null, old: null, flaky: null })
  monitor.get(devices)
  assert.equal(calls.length, 3, 'pending fetches are not started twice')
  gates.pc(); gates.old()
  await new Promise(resolve => setTimeout(resolve, 0))
  assert.equal(monitor.get(devices).devices.pc.cpu, 1, 'a stalled device does not hold back the others')
  gates.flaky()
  await monitor.settled()
  clock = 1000
  outcomes.flaky = new Error('private endpoint')
  monitor.get(devices)
  assert.deepEqual(calls.slice(3).sort(), ['flaky', 'pc'])
  gates.flaky(); gates.pc()
  await monitor.settled()
  assert.equal(monitor.get(devices).devices.flaky.cpu, 2, 'a recent reading survives one failure')
  clock = 5500
  assert.equal(monitor.get(devices).devices.flaky, null)
  assert.ok(!calls.slice(3).includes('old'), 'old agents wait out the longer retry')
})
