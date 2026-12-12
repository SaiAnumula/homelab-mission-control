import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { LayoutGrid, Monitor, Moon, PanelTop, Sun } from 'lucide-react'
import overviewStyles from './overview/styles.css?inline'
import focusStyles from './focus/styles.css?inline'
import { OverviewView } from './overview/OverviewView.jsx'
import { FocusView } from './focus/FocusView.jsx'
import { createPoller } from './polling.js'
import { appendHistory, createLivePoller } from './live.js'
import { STORAGE_KEY, applyTheme, describe, nextMode, readPreference, savePreference } from './theme.js'
import { readView, saveView } from './view.js'

// The two layouts reuse class names such as .core, .panel and .plot with different rules,
// so only the active layout's stylesheet is in the document.
const views = {
  overview: { label: 'Overview', Icon: LayoutGrid, View: OverviewView, styles: overviewStyles },
  focus: { label: 'Focus', Icon: PanelTop, View: FocusView, styles: focusStyles },
}

function getStorage() {
  try {
    return globalThis.localStorage
  } catch {
    return null
  }
}

/**
 * Hook for managing theme state.
 *
 * @returns {[import('./theme.js').ThemeMode, () => void]}
 */
function useTheme() {
  const [mode, setMode] = useState(() => readPreference(getStorage()))

  useEffect(() => {
    applyTheme(document, mode)
  }, [mode])

  useEffect(() => {
    const onStorage = (/** @type {StorageEvent} */ event) => {
      if (event.key === null || event.key === STORAGE_KEY) setMode(readPreference(getStorage()))
    }
    globalThis.addEventListener('storage', onStorage)
    return () => globalThis.removeEventListener('storage', onStorage)
  }, [])

  const cycle = () => {
    const next = nextMode(mode)
    savePreference(getStorage(), next)
    setMode(next)
  }

  return [mode, cycle]
}

function ThemeToggle({ mode, onCycle }) {
  const Icon = mode === 'light' ? Sun : mode === 'dark' ? Moon : Monitor
  const label = describe(mode)
  return <button
    type="button"
    className="theme-toggle"
    onClick={onCycle}
    aria-label={label}
    title={label}
  >
    <Icon size={18} />
  </button>
}

function ViewToggle({ view, onChange }) {
  return <div className="view-toggle" role="group" aria-label="Layout">
    {Object.entries(views).map(([key, { label, Icon }]) =>
      <button key={key} type="button" aria-pressed={view === key} onClick={() => onChange(key)}
        title={key === 'overview' ? 'All hosts side by side' : 'One host in detail'}>
        <Icon size={15} /><span>{label}</span>
      </button>)}
  </div>
}

function App() {
  const [themeMode, cycleTheme] = useTheme()
  const [data, setData] = useState(/** @type {{ devices: Array<{id: string, online: boolean, checkedAt?: string}>, updatedAt?: string }} */ ({ devices: [] }))
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [pollDelay, setPollDelay] = useState(10000)
  const poller = useRef(/** @type {ReturnType<typeof createPoller> | null} */ (null))
  const [live, setLive] = useState(/** @type {Record<string, any>} */ ({}))
  const [history, setHistory] = useState(/** @type {Record<string, any>} */ ({}))
  useEffect(() => {
    const livePoller = createLivePoller({
      onData: ({ devices }) => {
        setLive(devices)
        setHistory(previous => appendHistory(previous, devices, { now: Date.now() }))
      },
      // Without live data the cards fall back to the ten-second snapshot.
      onError: () => setLive({}),
      visible: () => document.visibilityState === 'visible',
    })
    livePoller.resume()
    const onVisibility = () => { if (document.visibilityState === 'visible') livePoller.resume() }
    document.addEventListener('visibilitychange', onVisibility)
    return () => { document.removeEventListener('visibilitychange', onVisibility); livePoller.stop() }
  }, [])
  useEffect(() => {
    const active = createPoller({
      onData: next => { setData(next); setError('') },
      onError: setError,
      onLoading: setLoading,
      onSchedule: setPollDelay,
    })
    poller.current = active
    active.refresh()
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        active.refresh()
      }
    }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      active.stop()
      poller.current = null
    }
  }, [])
  const [view, setView] = useState(() => readView(getStorage()))
  const sheet = useRef(/** @type {HTMLStyleElement | null} */ (null))
  useLayoutEffect(() => {
    sheet.current ??= document.head.appendChild(document.createElement('style'))
    sheet.current.textContent = views[view].styles
  }, [view])
  const changeView = (/** @type {import('./view.js').ViewMode} */ next) => {
    saveView(getStorage(), next)
    setView(next)
  }
  const { View } = views[view]
  return <View data={data} loading={loading} error={error} pollDelay={pollDelay} live={live} history={history}
    onRefresh={() => poller.current?.refresh()}
    controls={<>
      <ViewToggle view={view} onChange={changeView} />
      <ThemeToggle mode={themeMode} onCycle={cycleTheme} />
    </>} />
}

const root = document.getElementById('root')
if (!root) throw new Error('Dashboard root is missing')
createRoot(root).render(<App />)
