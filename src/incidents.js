/** Statuses that need someone to look at the host. Expected-offline hosts are deliberately absent. */
const INCIDENT_STATUSES = new Set(['down', 'stale'])

/**
 * Hosts to surface in the header, in configuration order.
 *
 * A failed telemetry request marks every host stale at once; that is one
 * dashboard-wide failure, so it is reported on its own instead of as an
 * incident per host. Before any hosts have loaded there are no readings to
 * go stale, and the layout's own error says enough.
 *
 * @template {{ id: string, name: string }} D
 * @param {D[]} devices
 * @param {string[]} statuses one per device, from deviceStatus
 * @param {boolean} telemetryFailed
 * @returns {{ telemetryFailed: boolean, hosts: Array<{ id: string, name: string, status: string }> }}
 */
export function headerIncidents(devices, statuses, telemetryFailed) {
  if (telemetryFailed) return { telemetryFailed: devices.length > 0, hosts: [] }
  const hosts = devices.flatMap((device, i) => INCIDENT_STATUSES.has(statuses[i])
    ? [{ id: device.id, name: device.name, status: statuses[i] }] : [])
  return { telemetryFailed: false, hosts }
}

/** The DOM id of a host's card in the Overview layout. Host IDs are free text, so look it up with getElementById. */
export const cardId = (/** @type {string} */ id) => `device-card-${id}`
