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
 * @param {number} offsetSec
 */
function shiftMonitor(monitor, offsetSec) {
  return {
    ...monitor,
    health: {
      ...monitor.health,
      lastCompletedAt: monitor.health.lastCompletedAt + offsetSec,
      lastWatchdogSuccessAt: shiftEpoch(monitor.health.lastWatchdogSuccessAt, offsetSec),
      lastDiscordSuccessAt: shiftEpoch(monitor.health.lastDiscordSuccessAt, offsetSec),
    },
    incidents: monitor.incidents.map((/** @type {Record<string, any>} */ incident) => ({
      ...incident,
      startedAt: incident.startedAt + offsetSec,
      endedAt: shiftEpoch(incident.endedAt, offsetSec),
      transitions: incident.transitions.map((/** @type {Record<string, any>} */ transition) => ({
        ...transition,
        at: transition.at + offsetSec,
        ...(transition.unreachableSince !== undefined
          ? { unreachableSince: transition.unreachableSince + offsetSec }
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
  /** @type {Promise<{ generatedAt?: number, devices: Array<Record<string, any>>, live: Array<Record<string, any>>, monitor?: Record<string, any> }> | undefined} */
  let snapshot
  let frame = 0
  /** @param {string | URL | Request} path @param {{ signal?: AbortSignal }} [init] */
  return async (path, init) => {
    // The caller's timeout aborts the shared load; a failed load is retried on the next poll.
    snapshot ??= fetcher(url, { signal: init?.signal }).then(response => {
      if (!response.ok) throw new Error('Demo data unavailable')
      return response.json()
    }).catch(error => { snapshot = undefined; throw error })
    const { generatedAt, devices, live, monitor } = await snapshot
    const nowMs = now()
    const nowSec = nowMs / 1000
    const nowIso = new Date(nowMs).toISOString()
    const offsetSec = typeof generatedAt === 'number' && Number.isFinite(generatedAt) ? nowSec - generatedAt : 0
    const offsetMs = offsetSec * 1000
    if (path === '/api/monitor') {
      if (!monitor) return new Response(null, { status: 404 })
      return new Response(JSON.stringify(shiftMonitor(monitor, offsetSec)))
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
          ? { availability: { ...device.availability, lastDownAt: shiftIso(device.availability.lastDownAt, offsetMs) } }
          : {}),
      })),
      updatedAt: nowIso,
    }
    return new Response(JSON.stringify(body))
  }
}
