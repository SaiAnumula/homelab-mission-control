export const VIEW_KEY = 'mc-view'
export const LOOK_KEY = 'mc-look'
const DEVICE_ORDER_KEY = 'mc-device-order'

/** @typedef {'overview' | 'focus'} ViewMode */
/** @typedef {'terminal' | 'clean'} LookMode */

/**
 * @param {{ getItem?: (key: string) => string | null } | null | undefined} storage
 * @param {string} key
 * @param {string} alternative the only stored value that overrides the default
 * @param {string} fallback
 */
function read(storage, key, alternative, fallback) {
  try {
    return storage?.getItem?.(key) === alternative ? alternative : fallback
  } catch {
    return fallback
  }
}

/**
 * @param {{ setItem?: (key: string, value: string) => void } | null | undefined} storage
 * @param {string} key
 * @param {string} value
 */
function save(storage, key, value) {
  try {
    storage?.setItem?.(key, value)
  } catch {
    // Storage can be unavailable in private browsing; the choice still applies for this visit.
  }
}

/**
 * @param {{ getItem?: (key: string) => string | null } | null | undefined} storage
 * @returns {ViewMode}
 */
export const readView = storage => /** @type {ViewMode} */ (read(storage, VIEW_KEY, 'focus', 'overview'))

/**
 * @param {{ setItem?: (key: string, value: string) => void } | null | undefined} storage
 * @param {ViewMode} view
 */
export const saveView = (storage, view) => save(storage, VIEW_KEY, view)

/**
 * @param {{ getItem?: (key: string) => string | null } | null | undefined} storage
 * @returns {LookMode}
 */
export const readLook = storage => /** @type {LookMode} */ (read(storage, LOOK_KEY, 'terminal', 'clean'))

/**
 * @param {{ setItem?: (key: string, value: string) => void } | null | undefined} storage
 * @param {LookMode} look
 */
export const saveLook = (storage, look) => save(storage, LOOK_KEY, look)

/**
 * @param {{ getItem?: (key: string) => string | null } | null | undefined} storage
 * @returns {string[]}
 */
export function readDeviceOrder(storage) {
  try {
    const value = JSON.parse(storage?.getItem?.(DEVICE_ORDER_KEY) ?? '[]')
    return Array.isArray(value) ? value.filter(id => typeof id === 'string') : []
  } catch {
    return []
  }
}

/**
 * @param {{ setItem?: (key: string, value: string) => void } | null | undefined} storage
 * @param {string[]} order
 */
export const saveDeviceOrder = (storage, order) => save(storage, DEVICE_ORDER_KEY, JSON.stringify(order))

/**
 * @template {{ id: string }} T
 * @param {T[]} devices
 * @param {string[]} order
 */
export function orderDevices(devices, order) {
  const rank = new Map(order.map((id, index) => [id, index]))
  return [...devices].sort((a, b) => (rank.get(a.id) ?? order.length) - (rank.get(b.id) ?? order.length))
}
