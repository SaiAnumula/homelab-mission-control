// Display thresholds for colouring live readings, inclusive. They mark heavy use worth a
// glance, not hardware limits. Disk usage keeps the agent's own warning/critical status.
export const UTILIZATION_THRESHOLDS = { warn: 80, danger: 95 }
export const TEMPERATURE_THRESHOLDS = { warn: 75, danger: 90 }

const PERCENT_KEYS = new Set(['cpu', 'gpu', 'memory', 'core'])

/** @typedef {'warn' | 'danger'} Severity */

/**
 * Severity of a CPU, GPU, memory or core percentage, or a temperature in °C.
 * Other keys, such as network rates, and missing readings have none.
 * @param {string} key
 * @param {unknown} value
 * @returns {Severity | undefined}
 */
export function severity(key, value) {
  const limits = key === 'temperature' ? TEMPERATURE_THRESHOLDS : PERCENT_KEYS.has(key) ? UTILIZATION_THRESHOLDS : null
  if (!limits || typeof value !== 'number' || !Number.isFinite(value)) return undefined
  return value >= limits.danger ? 'danger' : value >= limits.warn ? 'warn' : undefined
}
