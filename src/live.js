// Fast metrics from /api/live: polled every second while the tab is visible.
export const LIVE_INTERVAL_MS = 1000
export const HISTORY_LENGTH = 120
const SERIES = ['cpu', 'memory', 'gpu', 'temperature', 'net_rx', 'net_tx', 'disk_read', 'disk_write']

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
 * readings. `times` holds when each point was appended, for time axes.
 * Devices no longer configured are dropped.
 *
 * @param {Record<string, any>} history
 * @param {Record<string, any>} devices
 * @param {{ limit?: number, now?: number, gapMs?: number }} [options]
 */
export function appendHistory(history, devices, { limit = HISTORY_LENGTH, now = Date.now(), gapMs = 3 * LIVE_INTERVAL_MS } = {}) {
  /** @type {Record<string, any>} */
  const next = {}
  const push = (values, value) => [...(values || []), value].slice(-limit)
  for (const [id, live] of Object.entries(devices)) {
    const previous = history[id]
    if (live && previous && live.collectedAt && live.collectedAt === previous.collectedAt) {
      next[id] = previous
      continue
    }
    if (!live) {
      if (!previous) continue
      const gap = previous.cpu.at(-1) === null ? previous : Object.fromEntries(Object.entries(previous)
        .map(([key, values]) => [key, key === 'cores' ? values.map(core => push(core, null)) : key === 'times' ? push(values, now) : Array.isArray(values) ? push(values, null) : values]))
      next[id] = { ...gap, at: now }
      continue
    }
    const paused = previous && now - previous.at > gapMs && previous.cpu.at(-1) !== null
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
    next[id] = entry
  }
  return next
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
