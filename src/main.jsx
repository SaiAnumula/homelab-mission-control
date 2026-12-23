import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Activity, ArrowDown, ArrowUp, CircleAlert, LayoutGrid, Minus, Monitor, Moon, PanelTop, RefreshCw, Settings, Sun, Terminal } from 'lucide-react'
import './chrome.css'
import './alerts.css'
import overviewStyles from './overview/styles.css?inline'
import focusStyles from './focus/styles.css?inline'
import { OverviewView } from './overview/OverviewView.jsx'
import { FocusView } from './focus/FocusView.jsx'
import { ExternalMonitorSection } from './monitor/ExternalMonitorSection.jsx'
import { useExternalMonitor } from './monitor/useExternalMonitor.js'
import { Timeline } from './timeline/Timeline.jsx'
import { useProblems } from './timeline/useProblems.js'
import { createPoller, deviceStatus } from './polling.js'
import { appendHistory, createLivePoller, restoreHistory, serializeHistory } from './live.js'
import { STORAGE_KEY, applyTheme, readPreference, savePreference } from './theme.js'
import { orderDevices, readDeviceOrder, readLook, readView, saveDeviceOrder, saveLook, saveView } from './view.js'
import { headerIncidents } from './incidents.js'
import { THRESHOLD_METRICS, ThresholdsContext, readThresholds, saveThresholds, thresholdError } from './thresholds.js'
import { createDemoFetch } from './demo.js'

// `vite build --mode demo` makes the static GitHub Pages demo, which has no server to call.
const DEMO = import.meta.env.MODE === 'demo'
const fetcher = DEMO ? createDemoFetch(`${import.meta.env.BASE_URL}demo.json`) : undefined

// The two layouts reuse class names such as .core, .panel and .plot with different rules,
// so only the active layout's stylesheet is in the document. chrome.css holds the shared
// palette and the header, under mc- class names that neither layout uses.
const views = {
  overview: { label: 'Overview', Icon: LayoutGrid, title: 'All hosts side by side', View: OverviewView, styles: overviewStyles },
  focus: { label: 'Focus', Icon: PanelTop, title: 'One host in detail', View: FocusView, styles: focusStyles },
}

const looks = {
  terminal: { label: 'Terminal', Icon: Terminal, title: 'Colourful terminal style' },
  clean: { label: 'Clean', Icon: Minus, title: 'Plain neutral style' },
}

const themes = {
  auto: { label: 'Auto', Icon: Monitor, title: 'Follow the system theme' },
  light: { label: 'Light', Icon: Sun, title: 'Always light' },
  dark: { label: 'Dark', Icon: Moon, title: 'Always dark' },
}

const updateClock = new Intl.DateTimeFormat(undefined, { timeStyle: 'short' })
const LIVE_HISTORY_KEY = 'mc-live-history'
const HISTORY_SAVE_INTERVAL = 5000

function getStorage() {
  try {
    return globalThis.localStorage
  } catch {
    return null
  }
}

function readHistory() {
  try {
    return restoreHistory(getStorage()?.getItem(LIVE_HISTORY_KEY))
  } catch {
    return {}
  }
}

/**
 * Hook for managing theme state.
 *
 * @returns {[import('./theme.js').ThemeMode, (next: import('./theme.js').ThemeMode) => void]}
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

  const choose = (/** @type {import('./theme.js').ThemeMode} */ next) => {
    savePreference(getStorage(), next)
    setMode(next)
  }

  return [mode, choose]
}

/** @param {{ children: import('react').ReactNode }} props */
function SettingsMenu({ children }) {
  const [open, setOpen] = useState(false)
  const root = useRef(/** @type {HTMLDivElement | null} */ (null))
  const button = useRef(/** @type {HTMLButtonElement | null} */ (null))
  useEffect(() => {
    if (!open) return
    const onPointer = (/** @type {PointerEvent} */ event) => {
      if (!root.current?.contains(/** @type {Node} */ (event.target))) setOpen(false)
    }
    const onKey = (/** @type {KeyboardEvent} */ event) => {
      if (event.key !== 'Escape') return
      setOpen(false)
      button.current?.focus()
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])
  // Closing on focus-out keeps keyboard users from leaving the popup open behind them.
  const onBlur = (/** @type {import('react').FocusEvent} */ event) => {
    if (open && event.relatedTarget instanceof globalThis.Node && !root.current?.contains(event.relatedTarget)) setOpen(false)
  }
  return <div className="mc-settings" ref={root} onBlur={onBlur}>
    <button ref={button} type="button" className="mc-button" onClick={() => setOpen(value => !value)}
      aria-expanded={open} aria-controls={open ? 'mc-settings-panel' : undefined} aria-label="Settings" title="Settings">
      <Settings size={14}/>
    </button>
    {open && <div id="mc-settings-panel" className="mc-panel">{children}</div>}
  </div>
}

/**
 * @template {string} T
 * @param {{ label: string, options: Record<T, { label: string, Icon: import('lucide-react').LucideIcon, title: string }>, value: T, onChange: (next: T) => void }} props
 */
function Toggle({ label, options, value, onChange }) {
  return <div className="mc-toggle" role="group" aria-label={label}>
    {/** @type {Array<[T, { label: string, Icon: import('lucide-react').LucideIcon, title: string }]>} */ (Object.entries(options)).map(([key, option]) =>
      <button key={key} type="button" aria-pressed={value === key} onClick={() => onChange(key)} title={option.title}
        aria-label={option.label}>
        <option.Icon size={14} /><span>{option.label.toUpperCase()}</span>
      </button>)}
  </div>
}

/**
 * Down and stale hosts, each a button that takes the user to that host.
 *
 * @param {{ incidents: ReturnType<typeof headerIncidents>, onReveal: (id: string) => void }} props
 */
function Incidents({ incidents, onReveal }) {
  const { hosts } = incidents
  if (incidents.telemetryFailed) {
    return <div className="mc-incidents mc-incidents-global" role="status">
      <CircleAlert size={14} aria-hidden="true"/>
      <span>Telemetry unavailable. Host incidents return when it reconnects.</span>
    </div>
  }
  if (!hosts.length) return null
  return <nav className="mc-incidents" aria-label="Host incidents">
    <span className="mc-incidents-label">{hosts.length} {hosts.length === 1 ? 'HOST NEEDS' : 'HOSTS NEED'} ATTENTION</span>
    <ul>
      {hosts.map(host => <li key={host.id}>
        <button type="button" className={`mc-incident mc-incident-${host.status}`} onClick={() => onReveal(host.id)}
          aria-label={`${host.name}, ${host.status}. Show host`} title={`Show ${host.name}`}>
          <i aria-hidden="true"/><span>{host.name}</span><b>{host.status.toUpperCase()}</b>
        </button>
      </li>)}
    </ul>
  </nav>
}

/** @param {string} text */
const parse = text => text.trim() === '' ? NaN : Number(text)

/**
 * Edits stay as text so a half-typed value is kept; only valid pairs reach onChange.
 *
 * @param {{ value: import('./thresholds.js').Thresholds, onChange: (key: import('./thresholds.js').ThresholdMetric, pair: import('./thresholds.js').Threshold) => void }} props
 */
function ThresholdEditor({ value, onChange }) {
  const keys = /** @type {import('./thresholds.js').ThresholdMetric[]} */ (Object.keys(THRESHOLD_METRICS))
  const [draft, setDraft] = useState(() => Object.fromEntries(keys.map(key =>
    [key, { warn: String(value[key].warn), danger: String(value[key].danger) }])))
  const beforeEdit = useRef(value)
  const errors = keys.map(key => ({
    key, error: thresholdError(key, parse(draft[key].warn), parse(draft[key].danger)),
  })).filter(item => item.error)
  const edit = (/** @type {import('./thresholds.js').ThresholdMetric} */ key, /** @type {'warn' | 'danger'} */ field, /** @type {string} */ text) => {
    const pair = { ...draft[key], [field]: text }
    setDraft({ ...draft, [key]: pair })
    const warn = parse(pair.warn), danger = parse(pair.danger)
    // A valid first digit can become an invalid pair as the user keeps typing.
    const next = thresholdError(key, warn, danger) ? beforeEdit.current[key] : { warn, danger }
    if (next !== value[key]) onChange(key, next)
  }
  return <div className="mc-panel-row">
    <span id="mc-thresholds-label" aria-hidden="true">THRESHOLDS</span>
    <div className="mc-thresholds" role="group" aria-labelledby="mc-thresholds-label">
      <span/><span aria-hidden="true">ORANGE ABOVE</span><span aria-hidden="true">RED ABOVE</span>
      {keys.map(key => {
        const { label, unit, max } = THRESHOLD_METRICS[key]
        const invalid = errors.some(item => item.key === key)
        return [
          <span key={key}>{label} {unit}</span>,
          ...(/** @type {const} */ (['warn', 'danger'])).map(field =>
            <input key={`${key}-${field}`} type="number" inputMode="decimal" min={0} max={max} step="any" value={draft[key][field]}
              aria-label={`${label} ${field === 'warn' ? 'orange' : 'red'} above, ${unit}`} aria-invalid={invalid}
              aria-describedby={invalid ? 'mc-thresholds-error' : undefined}
              onFocus={() => { beforeEdit.current = value }}
              onChange={event => edit(key, field, event.currentTarget.value)}/>),
        ]
      })}
    </div>
    <p id="mc-thresholds-error" className="mc-thresholds-error" aria-live="polite">
      {errors.map(({ key, error }) => `${THRESHOLD_METRICS[key].label}: ${error}`).join('. ')}
    </p>
  </div>
}

function App() {
  const [themeMode, chooseTheme] = useTheme()
  const monitor = useExternalMonitor({ fetcher })
  const [data, setData] = useState(/** @type {{ devices: Array<{id: string, name: string, online: boolean, checkedAt?: string}>, updatedAt?: string, problemsRevision?: string }} */ ({ devices: [] }))
  const problems = useProblems({ fetcher, revision: data.problemsRevision })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [pollDelay, setPollDelay] = useState(10000)
  const poller = useRef(/** @type {ReturnType<typeof createPoller> | null} */ (null))
  const [live, setLive] = useState(/** @type {Record<string, any>} */ ({}))
  const [history, setHistory] = useState(readHistory)
  const latestHistory = useRef(history)
  useEffect(() => {
    const restored = latestHistory.current
    let saved = restored
    let lastWrite = -Infinity
    const saveHistory = () => {
      const current = latestHistory.current
      if (current === saved) return
      lastWrite = globalThis.performance.now()
      try {
        getStorage()?.setItem(LIVE_HISTORY_KEY, serializeHistory(current))
        saved = current
      } catch {
        // The dashboard still works when storage is full or unavailable.
      }
    }
    const visible = () => document.visibilityState === 'visible'
    const livePoller = createLivePoller({
      fetcher,
      onData: ({ devices }) => {
        setLive(devices)
        latestHistory.current = appendHistory(latestHistory.current, devices, { restored })
        setHistory(latestHistory.current)
        if (globalThis.performance.now() - lastWrite >= HISTORY_SAVE_INTERVAL) saveHistory()
      },
      // Without live data the cards fall back to the ten-second snapshot.
      onError: () => setLive({}),
      visible,
    })
    const active = createPoller({
      fetcher,
      onData: next => { setData(next); setError('') },
      onError: setError,
      onLoading: setLoading,
      onSchedule: setPollDelay,
    })
    poller.current = active
    livePoller.resume()
    active.refresh()
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') saveHistory()
      if (!visible()) return
      livePoller.resume()
      active.refresh()
    }
    document.addEventListener('visibilitychange', onVisibility)
    globalThis.addEventListener('pagehide', saveHistory)
    return () => {
      document.removeEventListener('visibilitychange', onVisibility)
      globalThis.removeEventListener('pagehide', saveHistory)
      livePoller.stop()
      active.stop()
      poller.current = null
    }
  }, [])
  const [view, setView] = useState(() => readView(getStorage()))
  useLayoutEffect(() => {
    const sheet = document.head.appendChild(document.createElement('style'))
    sheet.textContent = views[view].styles
    return () => sheet.remove()
  }, [view])
  // A request, not a selection: each click is a new object so the same host can be revealed twice.
  const [reveal, setReveal] = useState(/** @type {{ id: string } | null} */ (null))
  const changeView = (/** @type {import('./view.js').ViewMode} */ next) => {
    saveView(getStorage(), next)
    setView(next)
    setReveal(null)
  }
  const [look, setLook] = useState(() => readLook(getStorage()))
  useLayoutEffect(() => {
    document.documentElement.dataset.look = look
  }, [look])
  const changeLook = (/** @type {import('./view.js').LookMode} */ next) => {
    saveLook(getStorage(), next)
    setLook(next)
  }
  const [thresholds, setThresholds] = useState(() => readThresholds(getStorage()))
  /** @type {import('react').ComponentProps<typeof ThresholdEditor>['onChange']} */
  const changeThresholds = (key, pair) => {
    saveThresholds(getStorage(), key, pair)
    setThresholds(previous => ({ ...previous, [key]: pair }))
  }
  const [deviceOrder, setDeviceOrder] = useState(() => readDeviceOrder(getStorage()))
  const devices = orderDevices(data.devices, deviceOrder)
  const orderList = useRef(/** @type {HTMLOListElement | null} */ (null))
  const [lastMove, setLastMove] = useState(/** @type {{ index: number, direction: number, message: string } | null} */ (null))
  useLayoutEffect(() => {
    if (!lastMove) return
    const row = orderList.current?.children[lastMove.index]
    const preferred = row?.querySelector(`button[data-direction="${lastMove.direction}"]:enabled`)
    const target = preferred ?? row?.querySelector('button:enabled')
    if (target instanceof globalThis.HTMLButtonElement) target.focus({ preventScroll: true })
  }, [lastMove])
  const moveDevice = (/** @type {number} */ index, /** @type {number} */ offset) => {
    const order = devices.map(device => device.id)
    const destination = index + offset
    order.splice(destination, 0, ...order.splice(index, 1))
    saveDeviceOrder(getStorage(), order)
    setDeviceOrder(order)
    setLastMove({
      index: destination,
      direction: offset,
      message: `${devices[index].name} moved to position ${destination + 1} of ${order.length}.`,
    })
  }
  const names = useMemo(() => Object.fromEntries(data.devices.map(device => [device.id, device.name])), [data.devices])
  const { View } = views[view]
  const stale = Boolean(error)
  const statuses = devices.map(device => deviceStatus(device, stale))
  const count = statuses.length
  const online = statuses.filter(status => status === 'up').length
  const healthy = statuses.filter(status => status === 'up' || status === 'offline').length
  const incidents = headerIncidents(devices, statuses, stale)
  const recovery = stale || statuses.some(status => status === 'stale' || status === 'down')
  const updated = Date.parse(data.updatedAt ?? '')
  const summary = stale ? 'TELEMETRY STALE' : loading && !count ? 'CONNECTING' : !count ? 'NO NODES'
    : healthy === count ? 'NETWORK UP' : 'NETWORK DEGRADED'
  return <main className="mc-main">
    {DEMO && <p className="mc-demo"><b>DEMO DATA</b> These hosts are simulated. No real machines are connected. <a href="https://github.com/SaiAnumula/homelab-mission-control">Source on GitHub</a></p>}
    <header className="mc-header">
      <div className="mc-brand">
        <div className="mc-mark"><Activity size={23}/></div>
        <div><span>{look === 'clean' ? views[view].label.toUpperCase() : `SYS::${view.toUpperCase()}`}</span><h1>{look === 'clean' ? 'Mission Control' : 'mission_control'}</h1></div>
      </div>
      <div className="mc-right">
        {view === 'focus' && count > 1 && <span className="mc-hint">HOST <kbd>←</kbd><kbd>→</kbd></span>}
        <div className={`mc-summary${count && healthy === count && !stale ? '' : ' mc-warn'}`}>
          <span><i/> {summary}</span>
          <b>{online}<small> / {count} NODES · {Number.isFinite(updated)
            ? <time dateTime={new Date(updated).toISOString()} title="Last update">{updateClock.format(updated)}</time>
            : 'WAITING'}</small></b>
        </div>
        <div className="mc-actions">
          <button type="button" className="mc-button" onClick={() => { poller.current?.refresh(); problems.refresh(); if (monitor.state.status !== 'disabled') monitor.refresh() }} disabled={loading}
            aria-label="Refresh telemetry" title="Refresh telemetry" aria-busy={loading}>
            <RefreshCw size={14} className={loading ? 'mc-spin' : ''}/>
          </button>
          <SettingsMenu>
            <div className="mc-panel-row"><span aria-hidden="true">LAYOUT</span><Toggle label="Layout" options={views} value={view} onChange={changeView} /></div>
            <div className="mc-panel-row"><span aria-hidden="true">STYLE</span><Toggle label="Style" options={looks} value={look} onChange={changeLook} /></div>
            <div className="mc-panel-row"><span aria-hidden="true">THEME</span><Toggle label="Theme" options={themes} value={themeMode} onChange={chooseTheme} /></div>
            <ThresholdEditor value={thresholds} onChange={changeThresholds} />
            {devices.length > 1 && <div className="mc-panel-row">
              <span id="mc-device-order-label">DEVICE ORDER</span>
              <ol ref={orderList} className="mc-device-order" aria-labelledby="mc-device-order-label">
                {devices.map((device, index) => <li key={device.id}>
                  <div>
                    <span>{device.name}</span>
                    <button type="button" className="mc-button" aria-label={`Move ${device.name} up`}
                      title="Move up" data-direction="-1" disabled={index === 0} onClick={() => moveDevice(index, -1)}><ArrowUp size={14}/></button>
                    <button type="button" className="mc-button" aria-label={`Move ${device.name} down`}
                      title="Move down" data-direction="1" disabled={index === devices.length - 1} onClick={() => moveDevice(index, 1)}><ArrowDown size={14}/></button>
                  </div>
                </li>)}
              </ol>
              <span className="mc-order-message" role="status">{lastMove?.message}</span>
            </div>}
          </SettingsMenu>
        </div>
      </div>
      <Incidents incidents={incidents} onReveal={id => setReveal({ id })}/>
    </header>
    <Timeline state={problems.state} names={names} healthy={healthy === count}/>
    <ExternalMonitorSection monitor={monitor} devices={devices} view={view} />
    <div className="mc-rule">
      <span>{stale ? 'STALE TELEMETRY' : 'TELEMETRY'}</span><i/>
      <span>{recovery && 'RECOVERY · '}{pollDelay / 1000}S{Object.values(live).some(Boolean) && ' · LIVE 1S'}</span>
    </div>
    <ThresholdsContext value={thresholds}>
      <View data={{ ...data, devices }} loading={loading} error={error} live={live} history={history} reveal={reveal} problems={problems.state.report} />
    </ThresholdsContext>
  </main>
}

const root = document.getElementById('root')
if (!root) throw new Error('Dashboard root is missing')
createRoot(root).render(<App />)
