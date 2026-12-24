// Fast metrics from /api/live: polled every second while the tab is visible.
export const LIVE_INTERVAL_MS = 1000
export const HISTORY_LENGTH = 120
const SERIES = ['cpu', 'memory', 'gpu', 'temperature', 'net_rx', 'net_tx', 'disk_read', 'disk_write']
const HISTORY_VERSION = 1

/** @param {Record<string, any>} history */
export function serializeHistory(history) {
  const devices = Object.fromEntries(Object.entries(history).map(([id, entry]) => {
    // Core histories restart on a core-count change and align with the newest times.
    const cores = entry.cores.map(core => Array(entry.times.length - core.length).fill(null).concat(core))
    return [id, { ...entry, cores }]
  }))
  return JSON.stringify({ version: HISTORY_VERSION, devices })
}

const isRecord = value => value !== null && typeof value === 'object' && !Array.isArray(value)

/**
 * Read a device entry only when `id` is an own key so prototype properties
 * such as `toString` or `constructor` never leak as device data.
 *
 * @template T
 * @param {Record<string, T> | null | undefined} map
 * @param {string} id
 * @returns {T | undefined}
 */
export function deviceEntry(map, id) {
  return map && Object.hasOwn(map, id) ? map[id] : undefined
}

/** @param {string | null | undefined} stored */
export function restoreHistory(stored, now = Date.now()) {
  let payload
  try {
    payload = JSON.parse(stored ?? '')
  } catch {
    return {}
  }
  if (!Number.isFinite(now) || payload?.version !== HISTORY_VERSION || !isRecord(payload.devices)) return {}

  const cutoff = now - HISTORY_LENGTH * LIVE_INTERVAL_MS
  /** @type {Array<[string, any]>} */
  const devices = []
  for (const [id, entry] of Object.entries(payload.devices)) {
    if (!isRecord(entry)) continue
    const { at, collectedAt, times, cores } = entry
    if (!Number.isFinite(at) || (collectedAt !== null && typeof collectedAt !== 'string')) continue
    if (!Array.isArray(times) || !times.every((time, index) =>
      Number.isFinite(time) && time <= at && (index === 0 || time >= times[index - 1]))) continue
    const aligned = values => Array.isArray(values) && values.length === times.length
      && values.every(value => value === null || Number.isFinite(value))
    if (!SERIES.every(key => aligned(entry[key])) || !Array.isArray(cores) || !cores.every(aligned)) continue
    const start = times.findIndex(time => time >= cutoff)
    if (start < 0) continue
    const endIndex = times.findIndex(time => time > now)
    const end = endIndex < 0 ? times.length : endIndex
    if (end <= start) continue
    const clipped = end < times.length
    const clippedTimes = times.slice(start, end)
    const series = Object.fromEntries(SERIES.map(key => [key, entry[key].slice(start, end)]))
    devices.push([id, {
      at: clipped ? clippedTimes[clippedTimes.length - 1] : Math.min(at, now),
      collectedAt: clipped ? null : collectedAt,
      times: clippedTimes,
      ...series,
      cores: cores.map(core => core.slice(start, end)),
    }])
  }
  return Object.fromEntries(devices)
}

export function validateLiveResponse(data) {
  if (!data || typeof data.devices !== 'object' || data.devices === null || Array.isArray(data.devices)) throw new Error('Invalid live telemetry response')
  for (const live of Object.values(data.devices)) {
    if (live === null) continue
    if (typeof live !== 'object' || !Array.isArray(live.cores) || !Array.isArray(live.processes)) throw new Error('Invalid live telemetry response')
  }
  return data
}

/**
 * Append one round to each device's rolling history.
 *
 * A reading already appended (same collectedAt, served again from a cache) is
 * skipped. A round without data, or a pause longer than `gapMs` such as a
 * hidden tab, appends a null so the graph breaks instead of joining unrelated
 * readings. `times` holds monotonic sample timestamps for time axes, shifted
 * onto the current clock if the wall clock steps backward.
 * Devices no longer configured are dropped.
 *
 * @param {Record<string, any>} history
 * @param {Record<string, any>} devices
 * @param {{ limit?: number, now?: number, gapMs?: number, restored?: Record<string, any> }} [options]
 */
export function appendHistory(history, devices, { limit = HISTORY_LENGTH, now = Date.now(), gapMs = 3 * LIVE_INTERVAL_MS, restored } = {}) {
  /** @type {Array<[string, any]>} */
  const next = []
  const push = (values, value) => [...(values || []), value].slice(-limit)
  for (const [id, live] of Object.entries(devices)) {
    const stored = deviceEntry(history, id)
    if (live && stored && live.collectedAt && live.collectedAt === stored.collectedAt) {
      next.push([id, stored])
      continue
    }
    const shift = stored ? Math.min(0, now - stored.at) : 0
    const previous = shift ? { ...stored, at: now, times: stored.times.map(time => time + shift) } : stored
    if (!live) {
      if (!previous) continue
      const gap = previous.cpu.at(-1) === null ? previous : Object.fromEntries(Object.entries(previous)
        .map(([key, values]) => [key, key === 'cores' ? values.map(core => push(core, null)) : key === 'times' ? push(values, now) : Array.isArray(values) ? push(values, null) : values]))
      next.push([id, { ...gap, at: now }])
      continue
    }
    const paused = previous && (stored === deviceEntry(restored, id) || now - previous.at > gapMs) && previous.cpu.at(-1) !== null
    const sameCores = previous?.cores?.length === live.cores.length
    /** @type {Record<string, any>} */
    const entry = { at: now, collectedAt: live.collectedAt ?? null, times: push(paused ? push(previous.times, previous.at) : previous?.times, now) }
    for (const key of SERIES) {
      const values = paused ? push(previous[key], null) : previous?.[key]
      entry[key] = push(values, Number.isFinite(live[key]) ? live[key] : null)
    }
    // A changed core count (hotplug, different host) restarts per-core history.
    entry.cores = live.cores.map((value, index) => {
      const values = sameCores ? previous.cores[index] : []
      return push(paused && sameCores ? push(values, null) : values, value)
    })
    next.push([id, entry])
  }
  return Object.fromEntries(next)
}

export function formatRate(bytesPerSec) {
  if (!Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return '0 B/s'
  if (bytesPerSec >= 1e9) return `${(bytesPerSec / 1e9).toFixed(1)} GB/s`
  if (bytesPerSec >= 1e6) return `${(bytesPerSec / 1e6).toFixed(1)} MB/s`
  if (bytesPerSec >= 1e3) return `${(bytesPerSec / 1e3).toFixed(0)} KB/s`
  return `${Math.round(bytesPerSec)} B/s`
}

export function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return '—'
  if (bytes >= 2 ** 30) return `${(bytes / 2 ** 30).toFixed(1)} GiB`
  return `${Math.round(bytes / 2 ** 20)} MiB`
}

export function createLivePoller({ fetcher = fetch, onData, onError, interval = LIVE_INTERVAL_MS, timeout = 2500, schedule = setTimeout, cancel = clearTimeout, visible = () => true }) {
  let next, stopped = false, running = false
  const tick = async () => {
    if (stopped || running) return
    // A hidden tab stops polling; resume() restarts it on visibility.
    if (!visible()) return
    running = true
    const controller = new AbortController()
    const deadline = schedule(() => controller.abort(), timeout)
    try {
      const response = await fetcher('/api/live', { signal: controller.signal })
      if (!response.ok) throw new Error('Live telemetry unavailable')
      const data = validateLiveResponse(await response.json())
      if (!stopped) onData(data)
    } catch (error) {
      if (!stopped) onError?.(error)
    } finally {
      cancel(deadline)
      running = false
      if (!stopped) next = schedule(tick, interval)
    }
  }
  return {
    resume() { cancel(next); tick() },
    stop() { stopped = true; cancel(next) },
  }
}
