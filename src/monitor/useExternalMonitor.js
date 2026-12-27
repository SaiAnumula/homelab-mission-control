import { useEffect, useRef, useState } from 'react'
import { createMonitorPoller } from './monitor.js'

const CLOCK_TICK_MS = 5000

/**
 * Subscribe to GET /api/monitor with automatic pause while hidden and a lightweight age clock.
 *
 * @param {{ fetcher?: typeof fetch }} [options]
 */
export function useExternalMonitor({ fetcher } = {}) {
  const [state, setState] = useState(/** @type {import('./monitor.js').MonitorState} */ ({
    status: 'idle',
    report: null,
    error: '',
    loading: false,
  }))
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000)
  const poller = useRef(/** @type {ReturnType<typeof createMonitorPoller> | null} */ (null))

  useEffect(() => {
    const visible = () => document.visibilityState === 'visible'
    const active = createMonitorPoller({
      fetcher,
      onState: next => {
        setState(next)
        setNowSec(Date.now() / 1000)
      },
      visible,
    })
    poller.current = active
    active.resume()

    const onVisibility = () => {
      if (!visible()) return
      setNowSec(Date.now() / 1000)
      active.resume()
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      active.stop()
      poller.current = null
    }
  }, [fetcher])

  // Keep relative ages ("last sweep 25s ago", "Ongoing · 4m") current only while visible with data.
  const activeClock = state.status !== 'idle' && state.status !== 'disabled' && state.report !== null
  useEffect(() => {
    if (!activeClock) return
    /** @type {ReturnType<typeof setTimeout> | undefined} */
    let timer
    const tick = () => {
      if (document.visibilityState === 'visible') setNowSec(Date.now() / 1000)
      timer = setTimeout(tick, CLOCK_TICK_MS)
    }
    timer = setTimeout(tick, CLOCK_TICK_MS)
    return () => clearTimeout(timer)
  }, [activeClock])

  return {
    state,
    nowSec,
    refresh: () => poller.current?.refresh(),
  }
}
