import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Activity, Database, LayoutGrid, Monitor, Moon, PanelTop, RefreshCw, ShieldCheck, Sun } from 'lucide-react'
import './chrome.css'
import overviewStyles from './overview/styles.css?inline'
import focusStyles from './focus/styles.css?inline'
import { OverviewView } from './overview/OverviewView.jsx'
import { FocusView } from './focus/FocusView.jsx'
import { createPoller, deviceStatus } from './polling.js'
import { appendHistory, createLivePoller } from './live.js'
import { STORAGE_KEY, applyTheme, describe, nextMode, readPreference, savePreference } from './theme.js'
import { readView, saveView } from './view.js'

// The two layouts reuse class names such as .core, .panel and .plot with different rules,
// so only the active layout's stylesheet is in the document. chrome.css holds the shared
// palette and the header and footer, under mc- class names that neither layout uses.
const views = {
  overview: { label: 'Overview', Icon: LayoutGrid, View: OverviewView, styles: overviewStyles },
  focus: { label: 'Focus', Icon: PanelTop, View: FocusView, styles: focusStyles },
}

const clock = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium' })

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
    className="mc-button mc-theme"
    onClick={onCycle}
    aria-label={label}
    title={label}
  >
    <Icon size={18} />
  </button>
}

function ViewToggle({ view, onChange }) {
  return <div className="mc-toggle" role="group" aria-label="Layout">
    {Object.entries(views).map(([key, { label, Icon }]) =>
      <button key={key} type="button" aria-pressed={view === key} onClick={() => onChange(key)}
        title={key === 'overview' ? 'All hosts side by side' : 'One host in detail'}>
        <Icon size={14} /><span>{label.toUpperCase()}</span>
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
  const stale = Boolean(error)
  const statuses = data.devices.map(device => deviceStatus(device, stale))
  const count = statuses.length
  const online = statuses.filter(status => status === 'up').length
  const recovery = stale || statuses.some(status => status === 'stale' || status === 'down')
  const updated = Date.parse(data.updatedAt ?? '')
  const summary = stale ? 'TELEMETRY STALE' : loading && !count ? 'CONNECTING' : !count ? 'NO NODES'
    : online === count ? 'NETWORK UP' : 'NETWORK DEGRADED'
  return <main className="mc-main">
    <header className="mc-header">
      <div className="mc-brand">
        <div className="mc-mark"><Activity size={23}/></div>
        <div><span>SYS::{view.toUpperCase()}</span><h1>mission_control</h1></div>
      </div>
      <div className="mc-right">
        {view === 'focus' && count > 1 && <span className="mc-hint">HOST <kbd>←</kbd><kbd>→</kbd></span>}
        <ViewToggle view={view} onChange={changeView} />
        <div className={`mc-summary${online === count && !stale ? '' : ' mc-warn'}`}>
          <span><i/> {summary}</span><b>{online}<small> / {count} NODES</small></b>
        </div>
        <button type="button" className="mc-button" onClick={() => poller.current?.refresh()} disabled={loading}
          aria-label="Refresh telemetry" title="Refresh telemetry" aria-busy={loading}>
          <RefreshCw size={18} className={loading ? 'mc-spin' : ''}/>
        </button>
      </div>
    </header>
    <div className="mc-rule"><span>{stale ? 'STALE TELEMETRY' : 'TELEMETRY'}</span><i/></div>
    <View data={data} loading={loading} error={error} live={live} history={history} />
    <footer className="mc-footer">
      <span><ShieldCheck size={14}/> SECURE LOCAL TELEMETRY</span>
      <span>{recovery ? 'RECOVERY VIEW' : 'SNAPSHOT'} · {pollDelay / 1000}S{Object.values(live).some(Boolean) && ' · LIVE 1S'}</span>
      <span><Database size={14}/> {Number.isFinite(updated) ? clock.format(updated) : 'WAITING'}</span>
    </footer>
    <ThemeToggle mode={themeMode} onCycle={cycleTheme} />
  </main>
}

const root = document.getElementById('root')
if (!root) throw new Error('Dashboard root is missing')
createRoot(root).render(<App />)
