export const VIEW_KEY = 'mc-view'
export const LOOK_KEY = 'mc-look'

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
export const readLook = storage => /** @type {LookMode} */ (read(storage, LOOK_KEY, 'clean', 'terminal'))

/**
 * @param {{ setItem?: (key: string, value: string) => void } | null | undefined} storage
 * @param {LookMode} look
 */
export const saveLook = (storage, look) => save(storage, LOOK_KEY, look)
