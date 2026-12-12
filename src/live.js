// Fast metrics from /api/live: polled every second while the tab is visible.
export const LIVE_INTERVAL_MS = 1000
export const HISTORY_LENGTH = 120
const SERIES = ['cpu', 'memory', 'gpu', 'net_rx', 'net_tx', 'disk_read', 'disk_write']

export function validateLiveResponse(data) {
  if (!data || typeof data.devices !== 'object' || data.devices === null || Array.isArray(data.devices)) throw new Error('Invalid live telemetry response')
  for (const live of Object.values(data.devices)) {
    if (live === null) continue
    if (typeof live !== 'object' || !Array.isArray(live.cores) || !Array.isArray(live.processes)) throw new Error('Invalid live telemetry response')
  }
  return data
}

/**
 * Append one round to each device's rolling history. Devices missing from the
 * round, or without live data, keep their history so a brief gap does not
 * wipe the graph; devices no longer configured are dropped.
 *
 * @param {Record<string, any>} history
 * @param {Record<string, any>} devices
 * @param {number} [limit]
 */
export function appendHistory(history, devices, limit = HISTORY_LENGTH) {
  /** @type {Record<string, any>} */
  const next = {}
  for (const [id, live] of Object.entries(devices)) {
    const previous = history[id]
    if (!live) {
      if (previous) next[id] = previous
      continue
    }
    const entry = { cores: [] }
    for (const key of SERIES) entry[key] = [...(previous?.[key] || []), Number.isFinite(live[key]) ? live[key] : null].slice(-limit)
    // A changed core count (hotplug, different host) restarts per-core history.
    const sameCores = previous?.cores?.length === live.cores.length
    entry.cores = live.cores.map((value, index) => [...(sameCores ? previous.cores[index] : []), value].slice(-limit))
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
