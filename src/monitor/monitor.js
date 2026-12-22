// External off-site monitor polling, schema validation, and pure view-model logic.
export const MONITOR_INTERVAL_MS = 15000
export const MONITOR_TIMEOUT_MS = 6000
export const DEFAULT_RESOLVED_LIMIT = 5

const HOST_STATUSES = new Set(['up', 'degraded', 'unreachable', 'expected_offline'])
const TRANSITION_KINDS = new Set(['host_unreachable', 'service_degradation', 'recovered', 'monitoring_removed'])
const HOST_STATUS_ORDER = { unreachable: 0, degraded: 1, up: 2, expected_offline: 3 }

/**
 * @typedef {'up' | 'degraded' | 'unreachable' | 'expected_offline'} MonitorHostStatus
 * @typedef {'host_unreachable' | 'service_degradation' | 'recovered' | 'monitoring_removed'} MonitorTransitionKind
 * @typedef {{
 *   lastCompletedAt: number,
 *   intervalSeconds: number,
 *   staleAfterSeconds: number,
 *   stale: boolean,
 *   watchdogConfigured: boolean,
 *   lastWatchdogSuccessAt: number | null,
 *   discordConfigured: boolean,
 *   lastDiscordSuccessAt: number | null,
 *   pendingNotifications: number,
 *   droppedNotifications: number,
 * }} MonitorHealth
 * @typedef {{
 *   status: MonitorHostStatus,
 *   reachable: boolean,
 *   expectedOffline: boolean,
 *   checks: Record<string, number | null>,
 *   uptime: {
 *     upSeconds: number,
 *     downSeconds: number,
 *     observedSeconds: number,
 *     percent: number | null,
 *   },
 * }} MonitorHost
 * @typedef {{
 *   at: number,
 *   kind: MonitorTransitionKind,
 *   downServices: string[],
 *   recoveredServices: string[],
 *   removedServices?: string[],
 *   unreachableSince?: number,
 *   hostDowntimeSeconds?: number,
 * }} MonitorTransition
 * @typedef {{
 *   id: string,
 *   hostId: string,
 *   startedAt: number,
 *   endedAt: number | null,
 *   transitions: MonitorTransition[],
 * }} MonitorIncident
 * @typedef {{
 *   schemaVersion: 1,
 *   windowSeconds: number,
 *   health: MonitorHealth,
 *   hosts: Record<string, MonitorHost>,
 *   incidents: MonitorIncident[],
 * }} MonitorReport
 * @typedef {{
 *   status: 'idle' | 'disabled' | 'ready' | 'unavailable' | 'error',
 *   report: MonitorReport | null,
 *   error: string,
 *   loading: boolean,
 * }} MonitorState
 */

/** @param {unknown} value */
function isPlainObject(value) {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}

/** @param {unknown} value */
function isFiniteNumber(value) {
  return typeof value === 'number' && Number.isFinite(value)
}

/** @param {unknown} value */
function isNullableNumber(value) {
  return value === null || isFiniteNumber(value)
}

/** @param {unknown} value */
function isStringArray(value) {
  return Array.isArray(value) && value.every(item => typeof item === 'string')
}

/**
 * Validate a GET /api/monitor JSON payload against schemaVersion 1.
 *
 * @param {any} data
 * @returns {MonitorReport}
 */
export function validateMonitorReport(data) {
  if (!isPlainObject(data) || data.schemaVersion !== 1 || !isFiniteNumber(data.windowSeconds) || data.windowSeconds <= 0) {
    throw new Error('Invalid external monitor response')
  }
  const health = data.health
  if (
    !isPlainObject(health)
    || !isFiniteNumber(health.lastCompletedAt)
    || !isFiniteNumber(health.intervalSeconds) || health.intervalSeconds <= 0
    || !isFiniteNumber(health.staleAfterSeconds) || health.staleAfterSeconds < 0
    || typeof health.stale !== 'boolean'
    || typeof health.watchdogConfigured !== 'boolean'
    || !isNullableNumber(health.lastWatchdogSuccessAt)
    || typeof health.discordConfigured !== 'boolean'
    || !isNullableNumber(health.lastDiscordSuccessAt)
    || !isFiniteNumber(health.pendingNotifications) || health.pendingNotifications < 0
    || !isFiniteNumber(health.droppedNotifications) || health.droppedNotifications < 0
  ) {
    throw new Error('Invalid external monitor response')
  }
  if (!isPlainObject(data.hosts)) {
    throw new Error('Invalid external monitor response')
  }
  for (const host of Object.values(data.hosts)) {
    if (
      !isPlainObject(host)
      || !HOST_STATUSES.has(host.status)
      || typeof host.reachable !== 'boolean'
      || typeof host.expectedOffline !== 'boolean'
      || !isPlainObject(host.checks)
      || Object.values(host.checks).some(code => !isNullableNumber(code))
      || !isPlainObject(host.uptime)
      || !isFiniteNumber(host.uptime.upSeconds) || host.uptime.upSeconds < 0
      || !isFiniteNumber(host.uptime.downSeconds) || host.uptime.downSeconds < 0
      || !isFiniteNumber(host.uptime.observedSeconds) || host.uptime.observedSeconds < 0
      || !isNullableNumber(host.uptime.percent)
    ) {
      throw new Error('Invalid external monitor response')
    }
  }
  if (!Array.isArray(data.incidents)) {
    throw new Error('Invalid external monitor response')
  }
  for (const incident of data.incidents) {
    if (
      !isPlainObject(incident)
      || typeof incident.id !== 'string' || !incident.id
      || typeof incident.hostId !== 'string' || !incident.hostId
      || !isFiniteNumber(incident.startedAt)
      || !isNullableNumber(incident.endedAt)
      || !Array.isArray(incident.transitions)
    ) {
      throw new Error('Invalid external monitor response')
    }
    for (const transition of incident.transitions) {
      if (
        !isPlainObject(transition)
        || !isFiniteNumber(transition.at)
        || !TRANSITION_KINDS.has(transition.kind)
        || !isStringArray(transition.downServices)
        || !isStringArray(transition.recoveredServices)
        || (transition.removedServices !== undefined && !isStringArray(transition.removedServices))
        || (transition.unreachableSince !== undefined && !isFiniteNumber(transition.unreachableSince))
        || (transition.hostDowntimeSeconds !== undefined && !isFiniteNumber(transition.hostDowntimeSeconds))
      ) {
        throw new Error('Invalid external monitor response')
      }
    }
  }
  return /** @type {MonitorReport} */ (data)
}

/**
 * Poll GET /api/monitor with visibility pausing, 404 disable detection, and 503 handling.
 *
 * @param {{
 *   fetcher?: typeof fetch,
 *   onState: (state: MonitorState) => void,
 *   interval?: number,
 *   timeout?: number,
 *   schedule?: typeof setTimeout,
 *   cancel?: typeof clearTimeout,
 *   visible?: () => boolean,
 * }} options
 */
export function createMonitorPoller({
  fetcher = fetch,
  onState,
  interval = MONITOR_INTERVAL_MS,
  timeout = MONITOR_TIMEOUT_MS,
  schedule = setTimeout,
  cancel = clearTimeout,
  visible = () => true,
}) {
  /** @type {Promise<void> | undefined} */
  let pending
  /** @type {AbortController | undefined} */
  let controller
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let next
  /** @type {ReturnType<typeof setTimeout> | undefined} */
  let deadline
  let stopped = false
  let disabled = false
  /** @type {MonitorState} */
  let current = { status: 'idle', report: null, error: '', loading: false }

  /** @param {Partial<MonitorState>} patch */
  const emit = patch => {
    current = { ...current, ...patch }
    if (!stopped) onState(current)
  }

  /** @param {{ manual?: boolean }} [options] */
  const refresh = ({ manual = false } = {}) => {
    if (stopped) return Promise.resolve()
    if (disabled && !manual) return Promise.resolve()
    if (!manual && !visible()) return Promise.resolve()
    if (pending) return pending
    cancel(next)
    controller = new AbortController()
    deadline = schedule(() => controller?.abort(), timeout)
    emit({ loading: true })
    pending = (async () => {
      let shouldSchedule = true
      try {
        // Assign pending before a synchronous fetch error can run the cleanup.
        await Promise.resolve()
        const response = await fetcher('/api/monitor', { signal: controller?.signal })
        if (response.status === 404) {
          disabled = true
          shouldSchedule = false
          emit({ status: 'disabled', report: null, error: '', loading: false })
          return
        }
        if (!response.ok) {
          let message = response.status === 503
            ? 'External monitoring data unavailable'
            : 'External monitor request failed'
          try {
            const body = await response.json()
            if (typeof body?.error === 'string' && body.error.trim()) message = body.error.trim()
          } catch (bodyError) {
            if (/** @type {{ name?: string }} */ (bodyError)?.name === 'AbortError') throw bodyError
          }
          disabled = false
          emit({
            status: response.status === 503 ? 'unavailable' : 'error',
            error: message,
            loading: false,
          })
          return
        }
        const report = validateMonitorReport(await response.json())
        disabled = false
        emit({ status: 'ready', report, error: '', loading: false })
      } catch (err) {
        const error = /** @type {{ name?: string, message?: string }} */ (err)
        const message = error?.name === 'AbortError'
          ? 'External monitor request timed out'
          : (error?.message || 'External monitor unavailable')
        emit({ status: 'error', error: message, loading: false })
      } finally {
        cancel(deadline)
        pending = undefined
        if (!stopped && shouldSchedule && visible()) {
          next = schedule(() => refresh(), interval)
        }
      }
    })()
    return pending
  }

  return {
    refresh: () => refresh({ manual: true }),
    resume() {
      if (stopped || disabled || !visible()) return Promise.resolve()
      cancel(next)
      return refresh()
    },
    stop() {
      stopped = true
      cancel(next)
      cancel(deadline)
      controller?.abort()
    },
  }
}

/**
 * Format a non-negative duration in seconds into compact readable units.
 *
 * @param {number} seconds
 */
export function formatDuration(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '0s'
  const total = Math.floor(seconds)
  if (total < 60) return `${total}s`
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const mins = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (days > 0) return hours > 0 ? `${days}d ${hours}h` : `${days}d`
  if (hours > 0) return mins > 0 ? `${hours}h ${mins}m` : `${hours}h`
  return secs > 0 && mins < 10 ? `${mins}m ${secs}s` : `${mins}m`
}

/**
 * Format how long ago a Unix-second timestamp occurred relative to nowSec.
 *
 * @param {number} timestampSec
 * @param {number} nowSec
 */
export function formatAge(timestampSec, nowSec) {
  const diff = nowSec - timestampSec
  if (!Number.isFinite(diff)) return 'unknown'
  if (diff < -5) return 'clock mismatch'
  if (diff < 5) return 'just now'
  return `${formatDuration(diff)} ago`
}

/**
 * Format a 0-100 reachability percentage without falsely rounding sub-100 values up to 100%.
 *
 * @param {number | null} percent
 */
export function formatReachability(percent) {
  if (percent === null || !Number.isFinite(percent)) return '—'
  const clamped = Math.max(0, Math.min(100, percent))
  if (clamped === 100) return '100%'
  if (clamped === 0) return '0%'
  if (clamped >= 99.995) return '99.99%'
  if (clamped >= 99) return `${clamped.toFixed(2)}%`
  return `${clamped.toFixed(1)}%`
}

const sameDayTime = new Intl.DateTimeFormat(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
const multiDayTime = new Intl.DateTimeFormat(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })

/**
 * Format a Unix-second timestamp compactly (time-only when on the same local day as nowSec).
 *
 * @param {number} timestampSec
 * @param {number} nowSec
 */
export function formatMonitorTime(timestampSec, nowSec) {
  const date = new Date(timestampSec * 1000)
  const ref = new Date(nowSec * 1000)
  if (!Number.isFinite(date.getTime())) return '—'
  const sameDay = date.getFullYear() === ref.getFullYear()
    && date.getMonth() === ref.getMonth()
    && date.getDate() === ref.getDate()
  return sameDay ? sameDayTime.format(date) : multiDayTime.format(date)
}

/**
 * Classify an individual probe check result.
 *
 * @param {string} id
 * @param {number | null} code
 */
export function classifyCheck(id, code) {
  if (code === null) {
    return { id, code, state: /** @type {'fail'} */ ('fail'), display: 'no resp', ok: false }
  }
  if (code >= 200 && code < 300) {
    return { id, code, state: /** @type {'ok'} */ ('ok'), display: String(code), ok: true }
  }
  return {
    id,
    code,
    state: /** @type {'fail' | 'warn'} */ (code >= 500 ? 'fail' : 'warn'),
    display: String(code),
    ok: false,
  }
}

/**
 * Sort probe checks so failing checks surface first, pinning `agent` first within each group.
 *
 * @param {Record<string, number | null>} checks
 */
export function sortChecks(checks) {
  const rank = { fail: 0, warn: 1, ok: 2 }
  return Object.entries(checks)
    .map(([id, code]) => classifyCheck(id, code))
    .sort((a, b) => {
      if (rank[a.state] !== rank[b.state]) return rank[a.state] - rank[b.state]
      if (a.id === 'agent' && b.id !== 'agent') return -1
      if (b.id === 'agent' && a.id !== 'agent') return 1
      return a.id.localeCompare(b.id)
    })
}

/**
 * Human-readable metadata for a host's external probe status.
 *
 * @param {MonitorHost} host
 */
export function describeHostStatus(host) {
  if (host.status === 'unreachable') {
    return { tone: /** @type {'danger'} */ ('danger'), label: 'Host unreachable', shortLabel: 'Unreachable' }
  }
  if (host.status === 'degraded') {
    return { tone: /** @type {'warn'} */ ('warn'), label: 'Service degraded', shortLabel: 'Degraded' }
  }
  if (host.status === 'expected_offline') {
    return { tone: /** @type {'muted'} */ ('muted'), label: 'Expected offline', shortLabel: 'Expected offline' }
  }
  return {
    tone: /** @type {'healthy'} */ ('healthy'),
    label: host.expectedOffline ? 'Healthy · quiet window' : 'Healthy',
    shortLabel: 'Healthy',
  }
}

/**
 * Human-readable description of a single incident transition.
 *
 * @param {MonitorTransition} transition
 */
export function describeTransition(transition) {
  /** @type {string[]} */
  const parts = []
  if (transition.downServices.length) parts.push(`Down: ${transition.downServices.join(', ')}`)
  if (transition.recoveredServices.length) parts.push(`Recovered: ${transition.recoveredServices.join(', ')}`)
  if (transition.removedServices?.length) parts.push(`Removed: ${transition.removedServices.join(', ')}`)
  if (transition.hostDowntimeSeconds != null) parts.push(`Host down ${formatDuration(transition.hostDowntimeSeconds)}`)

  if (transition.kind === 'host_unreachable') {
    return { tone: /** @type {'danger'} */ ('danger'), label: 'Host unreachable', detail: parts.join(' · ') }
  }
  if (transition.kind === 'service_degradation') {
    return { tone: /** @type {'warn'} */ ('warn'), label: 'Service degraded', detail: parts.join(' · ') }
  }
  if (transition.kind === 'recovered') {
    return { tone: /** @type {'healthy'} */ ('healthy'), label: 'Recovered', detail: parts.join(' · ') }
  }
  return { tone: /** @type {'muted'} */ ('muted'), label: 'Monitoring removed', detail: parts.join(' · ') }
}

/**
 * Collect distinct affected service names across an incident for compact summary display.
 *
 * @param {MonitorIncident} incident
 */
function incidentServices(incident) {
  const isOpen = incident.endedAt === null
  const latest = incident.transitions.at(-1)
  if (isOpen && latest?.downServices.length) {
    return latest.downServices
  }
  /** @type {Set<string>} */
  const seen = new Set()
  for (const transition of incident.transitions) {
    for (const service of transition.downServices) seen.add(service)
    for (const service of transition.recoveredServices) seen.add(service)
    for (const service of transition.removedServices ?? []) seen.add(service)
  }
  return [...seen]
}

/**
 * Build the complete UI view-model from monitor state and dashboard device list.
 *
 * @param {MonitorState} state
 * @param {Array<{ id: string, name?: string }>} [devices]
 * @param {number} [nowSec]
 */
export function summarizeMonitor(state, devices = [], nowSec = Date.now() / 1000) {
  if (state.status === 'idle' || state.status === 'disabled') {
    return { visible: false }
  }

  const deviceNames = new Map(devices.map(device => [device.id, device.name || device.id]))
  const deviceOrder = new Map(devices.map((device, index) => [device.id, index]))

  if (!state.report) {
    return {
      visible: true,
      mode: /** @type {'unavailable' | 'error'} */ (state.status === 'unavailable' ? 'unavailable' : 'error'),
      headline: state.status === 'unavailable' ? 'Monitor snapshot unavailable' : 'External monitor unreachable',
      tone: /** @type {'warn'} */ ('warn'),
      error: state.error || 'External monitoring data unavailable',
      guidance: state.status === 'unavailable'
        ? 'Waiting for the first completed sweep, or the state file could not be read. Check mission-control-monitor.service on the off-site host.'
        : 'Could not reach /api/monitor on the dashboard server. Retry or check server logs.',
      staleWarning: null,
      refreshWarning: null,
      health: null,
      hosts: [],
      openIncidents: [],
      resolvedIncidents: [],
    }
  }

  const { health, hosts: rawHosts, incidents: rawIncidents, windowSeconds } = state.report
  const sweepAgeSeconds = nowSec - health.lastCompletedAt
  const clockMismatch = sweepAgeSeconds < -1

  const hosts = Object.entries(rawHosts)
    .map(([id, host]) => {
      const checks = sortChecks(host.checks)
      const failingChecks = checks.filter(check => !check.ok)
      const statusInfo = describeHostStatus(host)
      const name = deviceNames.get(id) ?? id
      return {
        id,
        name,
        hasDeviceMatch: deviceNames.has(id),
        status: host.status,
        tone: statusInfo.tone,
        statusLabel: statusInfo.label,
        shortStatusLabel: statusInfo.shortLabel,
        reachable: host.reachable,
        expectedOffline: host.expectedOffline,
        checks,
        failingCount: failingChecks.length,
        totalChecks: checks.length,
        uptime: {
          ...host.uptime,
          percentLabel: formatReachability(host.uptime.percent),
          observedLabel: host.uptime.observedSeconds > 0
            ? `${formatDuration(host.uptime.observedSeconds)} observed`
            : 'No 24h samples yet',
          downLabel: host.uptime.downSeconds > 0
            ? `${formatDuration(host.uptime.downSeconds)} down`
            : null,
        },
      }
    })
    .sort((a, b) => {
      if (HOST_STATUS_ORDER[a.status] !== HOST_STATUS_ORDER[b.status]) {
        return HOST_STATUS_ORDER[a.status] - HOST_STATUS_ORDER[b.status]
      }
      const orderA = deviceOrder.get(a.id) ?? Number.MAX_SAFE_INTEGER
      const orderB = deviceOrder.get(b.id) ?? Number.MAX_SAFE_INTEGER
      if (orderA !== orderB) return orderA - orderB
      return a.name.localeCompare(b.name)
    })

  const incidents = rawIncidents.map(incident => {
    const isOpen = incident.endedAt === null
    const latest = incident.transitions.at(-1)
    const hadHostOutage = incident.transitions.some(t => t.kind === 'host_unreachable')
    const hadServiceDegradation = incident.transitions.some(t => t.kind === 'service_degradation')
    const durationSeconds = Math.max(0, Math.floor((isOpen ? nowSec : /** @type {number} */ (incident.endedAt)) - incident.startedAt))
    const hostDowntimeSeconds = incident.transitions.reduce(
      (total, transition) => total + (transition.hostDowntimeSeconds ?? 0),
      0,
    )
    /** @type {'danger' | 'warn' | 'healthy' | 'muted'} */
    let tone = 'muted'
    let kindLabel = 'Incident'
    // The monitor closes an outage only after several good sweeps, so the host can answer before then.
    const recovering = isOpen && latest?.kind === 'host_unreachable' && rawHosts[incident.hostId]?.reachable === true
    if (isOpen) {
      if (recovering) {
        tone = 'warn'
        kindLabel = 'Host recovering'
      } else if (latest?.kind === 'host_unreachable') {
        tone = 'danger'
        kindLabel = 'Host unreachable'
      } else if (latest?.kind === 'service_degradation') {
        tone = 'warn'
        kindLabel = 'Service degraded'
      } else {
        tone = 'warn'
        kindLabel = 'Open incident'
      }
    } else if (hadHostOutage) {
      tone = 'muted'
      kindLabel = 'Host outage'
    } else if (hadServiceDegradation) {
      tone = 'muted'
      kindLabel = 'Service degradation'
    } else if (latest?.kind === 'monitoring_removed') {
      tone = 'muted'
      kindLabel = 'Monitoring removed'
    }

    return {
      id: incident.id,
      hostId: incident.hostId,
      hostName: deviceNames.get(incident.hostId) ?? incident.hostId,
      isOpen,
      recovering,
      tone,
      kindLabel,
      startedAt: incident.startedAt,
      endedAt: incident.endedAt,
      startedLabel: formatMonitorTime(incident.startedAt, nowSec),
      endedLabel: incident.endedAt != null ? formatMonitorTime(incident.endedAt, nowSec) : null,
      durationSeconds,
      durationLabel: isOpen ? `Ongoing · ${formatDuration(durationSeconds)}` : formatDuration(durationSeconds),
      hostDowntimeLabel: hostDowntimeSeconds > 0 ? `${formatDuration(hostDowntimeSeconds)} unreachable` : null,
      affectedServices: incidentServices(incident),
      transitions: incident.transitions.map(transition => ({
        ...transition,
        timeLabel: formatMonitorTime(transition.at, nowSec),
        ...describeTransition(transition),
      })),
    }
  })

  const openIncidents = incidents.filter(incident => incident.isOpen)
  const resolvedIncidents = incidents.filter(incident => !incident.isOpen)

  const unreachableCount = hosts.filter(host => host.status === 'unreachable').length
  const recoveringCount = openIncidents.filter(incident => incident.recovering).length
  const degradedCount = hosts.filter(host => host.status === 'degraded').length
  const upCount = hosts.filter(host => host.status === 'up').length
  const expectedOfflineCount = hosts.filter(host => host.status === 'expected_offline').length

  /** @type {'healthy' | 'warn' | 'danger' | 'muted'} */
  let tone = 'healthy'
  let headline = 'All monitored hosts healthy'
  if (unreachableCount > 0 || openIncidents.some(incident => incident.tone === 'danger')) {
    tone = 'danger'
    const count = Math.max(unreachableCount, openIncidents.filter(incident => incident.tone === 'danger').length)
    headline = count === 1 ? '1 host unreachable' : `${count} hosts unreachable`
  } else if (recoveringCount > 0) {
    tone = 'warn'
    headline = recoveringCount === 1 ? '1 host recovering' : `${recoveringCount} hosts recovering`
  } else if (degradedCount > 0 || openIncidents.length > 0) {
    tone = 'warn'
    if (openIncidents.length > 0) {
      headline = openIncidents.length === 1 ? '1 open service incident' : `${openIncidents.length} open service incidents`
    } else {
      headline = degradedCount === 1 ? '1 host degraded' : `${degradedCount} hosts degraded`
    }
  } else if (health.stale) {
    tone = 'warn'
    headline = 'Monitor snapshot stale'
  } else if (state.status === 'unavailable' || state.status === 'error') {
    tone = 'warn'
    headline = 'Monitor refresh failed'
  } else if (hosts.length === 0) {
    tone = 'muted'
    headline = 'No monitored hosts'
  } else if (upCount === 0 && expectedOfflineCount === hosts.length) {
    tone = 'muted'
    headline = 'All hosts expected offline'
  }

  const staleWarning = health.stale
    ? (clockMismatch
      ? 'Snapshot is stale — the sweep timestamp differs from the current clock. Showing last known data.'
      : `Snapshot is stale — last sweep ${formatAge(health.lastCompletedAt, nowSec)} (stale after ${formatDuration(health.staleAfterSeconds)}). Showing last known data.`)
    : null

  const refreshWarning = state.status === 'unavailable' || state.status === 'error'
    ? `${state.error || 'External monitoring data unavailable'}. Showing last known snapshot.`
    : null

  /** @type {Array<{ id: string, label: string, value: string, tone: 'neutral' | 'warn' }>} */
  const channels = []
  if (health.watchdogConfigured) {
    channels.push({
      id: 'watchdog',
      label: 'Watchdog',
      value: health.lastWatchdogSuccessAt != null ? formatAge(health.lastWatchdogSuccessAt, nowSec) : 'no ping yet',
      tone: 'neutral',
    })
  }
  if (health.discordConfigured) {
    channels.push({
      id: 'discord',
      label: 'Discord',
      value: health.lastDiscordSuccessAt != null ? formatAge(health.lastDiscordSuccessAt, nowSec) : 'no send yet',
      tone: 'neutral',
    })
  }
  if (health.pendingNotifications > 0) {
    channels.push({
      id: 'pending',
      label: 'Alert queue',
      value: `${health.pendingNotifications} pending`,
      tone: 'warn',
    })
  }
  if (health.droppedNotifications > 0) {
    channels.push({
      id: 'dropped',
      label: 'Dropped alerts',
      value: String(health.droppedNotifications),
      tone: 'warn',
    })
  }

  return {
    visible: true,
    mode: /** @type {'ready'} */ ('ready'),
    headline,
    tone,
    error: state.error,
    guidance: null,
    staleWarning,
    refreshWarning,
    health: {
      ...health,
      windowHours: Math.round(windowSeconds / 3600),
      lastSweepAge: formatAge(health.lastCompletedAt, nowSec),
      lastSweepTime: formatMonitorTime(health.lastCompletedAt, nowSec),
      cadenceLabel: `Every ${formatDuration(health.intervalSeconds)}`,
      channels,
    },
    hosts,
    openIncidents,
    resolvedIncidents,
  }
}
