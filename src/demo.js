// Static demo build: answers the dashboard's API calls from a snapshot of the
// server's demo payloads, with timestamps moved to now so nothing reads as stale.

/**
 * @param {string | null | undefined} iso
 * @param {number} offsetMs
 */
function shiftIso(iso, offsetMs) {
  if (!iso) return iso ?? null
  const parsed = Date.parse(iso)
  return Number.isFinite(parsed) ? new Date(parsed + offsetMs).toISOString() : iso
}

/**
 * @param {number | null} epochSec
 * @param {number} offsetSec
 */
function shiftEpoch(epochSec, offsetSec) {
  return epochSec == null ? null : epochSec + offsetSec
}

/**
 * @param {Record<string, any>} monitor
 * @param {number} liveOffsetSec
 * @param {number} anchorOffsetSec
 */
function shiftMonitor(monitor, liveOffsetSec, anchorOffsetSec) {
  return {
    ...monitor,
    health: {
      ...monitor.health,
      lastCompletedAt: monitor.health.lastCompletedAt + liveOffsetSec,
      lastWatchdogSuccessAt: shiftEpoch(monitor.health.lastWatchdogSuccessAt, liveOffsetSec),
      lastDiscordSuccessAt: shiftEpoch(monitor.health.lastDiscordSuccessAt, anchorOffsetSec),
    },
    incidents: monitor.incidents.map((/** @type {Record<string, any>} */ incident) => ({
      ...incident,
      startedAt: incident.startedAt + anchorOffsetSec,
      endedAt: shiftEpoch(incident.endedAt, anchorOffsetSec),
      transitions: incident.transitions.map((/** @type {Record<string, any>} */ transition) => ({
        ...transition,
        at: transition.at + anchorOffsetSec,
        ...(transition.unreachableSince !== undefined
          ? { unreachableSince: transition.unreachableSince + anchorOffsetSec }
          : {}),
      })),
    })),
  }
}

/**
 * @param {string} url
 * @param {{ now?: () => number, fetcher?: typeof fetch }} [options]
 */
export function createDemoFetch(url, { now = Date.now, fetcher = fetch } = {}) {
  /** @type {Promise<{ generatedAt?: number, devices: Array<Record<string, any>>, live: Array<Record<string, any>>, monitor?: Record<string, any>, problems?: Array<Record<string, any>> }> | undefined} */
  let snapshot
  /** @type {number | undefined} */
  let anchorOffsetSec
  let frame = 0
  /** @param {string | URL | Request} path */
  return async (path) => {
    // Share one load across pollers without binding it to any caller's abort signal; retry on failure.
    snapshot ??= fetcher(url).then(response => {
      if (!response.ok) throw new Error('Demo data unavailable')
      return response.json()
    }).catch(error => { snapshot = undefined; throw error })
    const { generatedAt, devices, live, monitor, problems } = await snapshot
    const nowMs = now()
    const nowSec = nowMs / 1000
    const nowIso = new Date(nowMs).toISOString()
    const liveOffsetSec = typeof generatedAt === 'number' && Number.isFinite(generatedAt) ? nowSec - generatedAt : 0
    anchorOffsetSec ??= liveOffsetSec
    const anchorOffsetMs = anchorOffsetSec * 1000
    if (path === '/api/monitor') {
      if (!monitor) return new Response(null, { status: 404 })
      return new Response(JSON.stringify(shiftMonitor(monitor, liveOffsetSec, anchorOffsetSec)))
    }
    if (path === '/api/problems') {
      if (!problems) return new Response(null, { status: 404 })
      const shifted = problems.map(problem => ({
        ...problem,
        ...Object.fromEntries(['start', 'end', 'lastSeenAt', 'goneAt'].map(key => [key, shiftIso(problem[key], anchorOffsetMs)])),
      }))
      return new Response(JSON.stringify({ problems: shifted, updatedAt: nowIso }))
    }
    if (path === '/api/live') {
      const readings = live[frame++ % live.length] ?? {}
      const body = {
        devices: Object.fromEntries(Object.entries(readings).map(([id, reading]) => [id, { ...reading, collectedAt: nowIso }])),
        updatedAt: nowIso,
      }
      return new Response(JSON.stringify(body))
    }
    const body = {
      devices: devices.map(device => ({
        ...device,
        checkedAt: nowIso,
        ...(device.availability
          ? { availability: { ...device.availability, lastDownAt: shiftIso(device.availability.lastDownAt, anchorOffsetMs) } }
          : {}),
      })),
      updatedAt: nowIso,
    }
    return new Response(JSON.stringify(body))
  }
}
