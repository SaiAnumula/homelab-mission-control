import { useEffect, useRef, useState } from 'react'
import { validateProblems } from './timeline.js'

const INTERVAL_MS = 60000
const TIMEOUT_MS = 6000

/** @typedef {{ report: import('./timeline.js').ProblemReport | null, error: '' | 'failed' | 'missing' }} ProblemState */

/**
 * Poll GET /api/problems while the tab is visible, and load it when the server's revision changes.
 * A failure keeps the last report.
 *
 * @param {{ fetcher?: typeof fetch, revision?: string }} [options] revision: the newest one from /api/devices
 */
export function useProblems({ fetcher = fetch, revision } = {}) {
  const [state, setState] = useState(/** @type {ProblemState} */ ({ report: null, error: '' }))
  const load = useRef(() => {})
  const follow = useRef(/** @type {(revision: string) => void} */ (() => {}))

  useEffect(() => {
    /** @type {AbortController | undefined} */
    let controller
    /** @type {ReturnType<typeof setTimeout> | undefined} */
    let next
    /** @type {string | undefined} */
    let loaded
    /** @type {string | undefined} */
    let awaited // Arrived during a request, whose answer may predate it.
    const visible = () => document.visibilityState === 'visible'
    const run = async () => {
      clearTimeout(next)
      controller?.abort()
      controller = undefined
      awaited = undefined
      if (!visible()) return
      const request = controller = new AbortController()
      const deadline = setTimeout(() => request.abort(), TIMEOUT_MS)
      /** @type {ProblemState | null} */
      let result = null
      try {
        const response = await fetcher('/api/problems', { signal: request.signal })
        if (response.status === 404) result = { report: null, error: 'missing' }
        else if (response.ok) result = { report: validateProblems(await response.json()), error: '' }
      } catch {
        // Handled below like any other failed answer.
      }
      clearTimeout(deadline)
      if (controller !== request) return
      controller = undefined
      if (result?.report) loaded = result.report.revision
      setState(previous => result ?? { ...previous, error: 'failed' })
      // A server without the endpoint gains it only by an update, so wait for a refresh or a return to the tab.
      if (result?.error === 'missing') return
      if (awaited && awaited !== loaded) run()
      else next = setTimeout(run, INTERVAL_MS)
    }
    load.current = run
    follow.current = latest => {
      if (controller) awaited = latest
      else if (latest !== loaded) run()
    }
    run()
    document.addEventListener('visibilitychange', run)
    return () => {
      document.removeEventListener('visibilitychange', run)
      clearTimeout(next)
      controller?.abort()
      controller = undefined
    }
  }, [fetcher])

  useEffect(() => {
    if (revision) follow.current(revision)
  }, [revision])

  return { state, refresh: () => load.current() }
}
