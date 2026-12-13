export const STORAGE_KEY = 'mc-theme'
export const THEME_COLOR_LIGHT = '#f6f8fb'
export const THEME_COLOR_DARK = '#07100e'

/**
 * @typedef {'light' | 'dark' | 'auto'} ThemeMode
 */

/**
 * Read persisted theme preference from storage.
 * Invalid, missing, or throwing storage falls back to 'auto'.
 *
 * @param {{ getItem?: (key: string) => string | null } | null | undefined} storage
 * @returns {ThemeMode}
 */
export function readPreference(storage) {
  try {
    const value = storage?.getItem?.(STORAGE_KEY)
    return value === 'light' || value === 'dark' ? value : 'auto'
  } catch {
    return 'auto'
  }
}

/**
 * Cycles theme mode: auto -> light -> dark -> auto.
 *
 * @param {ThemeMode | string} mode
 * @returns {ThemeMode}
 */
export function nextMode(mode) {
  if (mode === 'auto') return 'light'
  if (mode === 'light') return 'dark'
  return 'auto'
}

/**
 * Saves theme preference to storage. Auto removes the storage key.
 * Swallows errors if storage access throws.
 *
 * @param {{ setItem?: (key: string, value: string) => void, removeItem?: (key: string) => void } | null | undefined} storage
 * @param {ThemeMode | string} mode
 * @returns {void}
 */
export function savePreference(storage, mode) {
  try {
    if (mode === 'light' || mode === 'dark') storage?.setItem?.(STORAGE_KEY, mode)
    else storage?.removeItem?.(STORAGE_KEY)
  } catch {
    // Storage can be unavailable in private browsing; the choice still applies for this visit.
  }
}

/**
 * Returns human-readable label and next mode description for aria-label and title.
 *
 * @param {ThemeMode | string} mode
 * @returns {string}
 */
export function describe(mode) {
  if (mode === 'light') return 'Theme: Light. Click for Dark.'
  if (mode === 'dark') return 'Theme: Dark. Click for Auto.'
  return 'Theme: Auto (following system). Click for Light.'
}

/**
 * Applies the given theme mode to the document element and theme-color meta tags.
 *
 * @param {{ documentElement?: { setAttribute?: (name: string, value: string) => void, removeAttribute?: (name: string) => void }, querySelectorAll?: (selector: string) => ArrayLike<any> } | null | undefined} doc
 * @param {ThemeMode | string} mode
 * @returns {void}
 */
export function applyTheme(doc, mode) {
  const root = doc?.documentElement
  if (!root) return
  const forced = mode === 'light' || mode === 'dark'
  if (forced) root.setAttribute?.('data-theme', mode)
  else root.removeAttribute?.('data-theme')

  try {
    for (const meta of Array.from(doc.querySelectorAll?.('meta[name="theme-color"]') ?? [])) {
      // Auto restores each tag to the scheme its media query targets.
      const scheme = forced ? mode : meta.getAttribute?.('media') ?? ''
      if (scheme.includes('light')) meta.setAttribute?.('content', THEME_COLOR_LIGHT)
      else if (scheme.includes('dark')) meta.setAttribute?.('content', THEME_COLOR_DARK)
    }
  } catch {
    // Theme-color tags are cosmetic; a failure must not block the theme change.
  }
}
