export const VIEW_KEY = 'mc-view'

/** @typedef {'overview' | 'focus'} ViewMode */

/**
 * @param {{ getItem?: (key: string) => string | null } | null | undefined} storage
 * @returns {ViewMode}
 */
export function readView(storage) {
  try {
    return storage?.getItem?.(VIEW_KEY) === 'focus' ? 'focus' : 'overview'
  } catch {
    return 'overview'
  }
}

/**
 * @param {{ setItem?: (key: string, value: string) => void } | null | undefined} storage
 * @param {ViewMode} view
 */
export function saveView(storage, view) {
  try {
    storage?.setItem?.(VIEW_KEY, view)
  } catch {
    // Storage can be unavailable in private browsing; the view still switches for this visit.
  }
}
