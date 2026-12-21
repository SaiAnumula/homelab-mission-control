import { createContext } from 'react'

const THRESHOLDS_KEY = 'mc-thresholds'

/** @typedef {'cpu' | 'gpu' | 'memory' | 'temperature'} ThresholdMetric */
/** @typedef {{ warn: number, danger: number }} Threshold */
/** @typedef {Record<ThresholdMetric, Threshold>} Thresholds */

/** @type {Record<ThresholdMetric, { label: string, unit: string, max: number }>} */
export const THRESHOLD_METRICS = {
  cpu: { label: 'CPU', unit: '%', max: 100 },
  gpu: { label: 'GPU', unit: '%', max: 100 },
  memory: { label: 'Memory', unit: '%', max: 100 },
  temperature: { label: 'Temp', unit: '°C', max: 150 },
}

const metricKeys = /** @type {ThresholdMetric[]} */ (Object.keys(THRESHOLD_METRICS))

const DEFAULT_THRESHOLDS = /** @type {Thresholds} */ (Object.fromEntries(metricKeys.map(key => [key, { warn: 70, danger: 85 }])))

export const ThresholdsContext = createContext(DEFAULT_THRESHOLDS)

/**
 * Readings strictly above a limit take its level.
 *
 * @param {unknown} value
 * @param {Threshold} threshold
 * @returns {'danger' | 'warn' | ''}
 */
export function level(value, threshold) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return ''
  return value > threshold.danger ? 'danger' : value > threshold.warn ? 'warn' : ''
}

/**
 * Returns an error message, or '' when the pair is usable.
 *
 * @param {ThresholdMetric} key
 * @param {unknown} warn
 * @param {unknown} danger
 */
export function thresholdError(key, warn, danger) {
  const { max } = THRESHOLD_METRICS[key]
  const valid = (/** @type {unknown} */ value) => typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= max
  if (!valid(warn) || !valid(danger)) return `Enter numbers from 0 to ${max}`
  if (/** @type {number} */ (warn) >= /** @type {number} */ (danger)) return 'Orange must be below red'
  return ''
}

/**
 * Invalid or missing metrics fall back to their defaults one by one.
 *
 * @param {{ getItem?: (key: string) => string | null } | null | undefined} storage
 * @returns {Thresholds}
 */
export function readThresholds(storage) {
  let stored
  try {
    stored = JSON.parse(storage?.getItem?.(THRESHOLDS_KEY) ?? 'null')
  } catch {
    stored = null
  }
  return /** @type {Thresholds} */ (Object.fromEntries(metricKeys.map(key => {
    const pair = stored?.[key]
    return [key, pair && !thresholdError(key, pair.warn, pair.danger)
      ? { warn: pair.warn, danger: pair.danger }
      : DEFAULT_THRESHOLDS[key]]
  })))
}

/**
 * @param {{ getItem?: (key: string) => string | null, setItem?: (key: string, value: string) => void } | null | undefined} storage
 * @param {ThresholdMetric} key
 * @param {Threshold} pair
 */
export function saveThresholds(storage, key, pair) {
  try {
    storage?.setItem?.(THRESHOLDS_KEY, JSON.stringify({ ...readThresholds(storage), [key]: pair }))
  } catch {
    // Storage can be unavailable in private browsing; the limits still apply for this visit.
  }
}
