import { use, useEffect, useRef, useState } from 'react'
import { Activity, AlertTriangle, Clock3, Server } from 'lucide-react'
import { Availability } from '../Availability.jsx'
import { deviceEntry } from '../live.js'
import { deviceStatus } from '../polling.js'
import { clock, deviceNotice, formatUptime, icons, showLabel } from '../device.js'
import { alertCount, hostShortcut, selectedIndex } from './focus.js'
import { Trace } from '../Trace.jsx'
import { Metrics, reading } from './metrics.jsx'
import { Inventory } from './inventory.jsx'
import { HostProblems } from '../timeline/Timeline.jsx'
import { revealElement } from '../reveal.js'
import { ThresholdsContext, level } from '../thresholds.js'

const metrics = { cpu: 'CPU', memory: 'Mem', gpu: 'GPU', temperature: 'Temp' }
const checkedTime = date => Number.isFinite(Date.parse(date)) ? clock.format(new Date(date)) : 'Waiting'

function hostData(device, stale, sample, series) {
  const status = deviceStatus(device, stale)
  const outdated = ['stale', 'down', 'offline'].includes(status)
  const live = outdated ? null : sample
  const usage = { ...device.usage }
  if (live) {
    for (const key of [...Object.keys(metrics), 'gpu_vram']) {
      if (Number.isFinite(live[key])) usage[key] = live[key]
    }
  }
  return { device, status, outdated, usage, live, history: outdated ? null : series }
}

function Status({ status }) {
  return <span className={`status ${status}`}>{status.toUpperCase()}</span>
}

function Fleet({ hosts, index }) {
  const rail = useRef(/** @type {HTMLDivElement | null} */ (null))
  const count = hosts.length
  const thresholds = use(ThresholdsContext)
  useEffect(() => {
    const railNode = rail.current
    const tab = railNode?.querySelectorAll('button')[index]
    if (!railNode || !tab) return
    if (tab.offsetLeft < railNode.scrollLeft || tab.offsetLeft + tab.offsetWidth > railNode.scrollLeft + railNode.clientWidth) {
      railNode.scrollLeft = tab.offsetLeft - (railNode.clientWidth - tab.offsetWidth) / 2
    }
  }, [index, count])
  useEffect(() => {
    const handleKey = event => {
      const target = event.target
      if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
          (target instanceof globalThis.HTMLElement && (target.isContentEditable || target.closest('input, textarea, select, .mc-panel')))) return
      const next = count > 1 ? hostShortcut(event.key, index, count) : null
      if (next == null || next === index) return
      event.preventDefault()
      const tab = rail.current?.querySelectorAll('button')[next]
      tab?.focus({ preventScroll: true })
      tab?.click()
    }
    document.addEventListener('keydown', handleKey)
    return () => document.removeEventListener('keydown', handleKey)
  }, [index, count])
  return <div className="fleet" ref={rail} role="tablist" aria-label="Hosts">
    {hosts.map(({ device, status, usage, history, outdated }, i) => {
      const Icon = icons[device.type] ?? Server
      const alerts = alertCount(device, status)
      return <button type="button" key={device.id} className={`tile ${status}`} role="tab" id={`host-tab-${i}`}
        aria-selected={index === i} tabIndex={index === i ? 0 : -1} aria-controls="host-panel"
        title={`${device.name} · Last checked ${checkedTime(device.checkedAt)}`}
        aria-keyshortcuts={count > 1 && i < 9 ? String(i + 1) : undefined}
        onClick={() => { globalThis.location.hash = encodeURIComponent(device.id) }}>
        <span className="tile-head">
          <Icon size={17} className={device.accent} />
          <b title={device.name}>{device.name}</b>
          {device.demo && <span className="demo">Demo</span>}
          {alerts > 0 && <span className="alerts" aria-label={`${alerts} ${alerts === 1 ? 'alert' : 'alerts'}`}><AlertTriangle size={13} />{alerts}</span>}
          <Status status={status} />
          {i < 9 && <kbd>{i + 1}</kbd>}
        </span>
        <span className="previews">
          {Object.entries(metrics).map(([key, name]) => {
            const values = history?.[key]?.slice(-37)
            const tone = level(usage[key], thresholds[key])
            return <span key={key} className={key} data-severity={tone || undefined}>
              <span>{name} <b className={tone}>{reading(usage[key], key === 'temperature' ? '°C' : '%')}</b></span>
              {Number.isFinite(usage[key]) && values?.some(Number.isFinite)
                ? <Trace values={values} times={history.times} max={Math.max(10, ...values.slice(-36))} limit={36} />
                : <i />}
            </span>
          })}
        </span>
        {outdated && <span className="outdated">Readings may be outdated</span>}
      </button>
    })}
  </div>
}

function Host({ host, index, problems }) {
  const { device, status, outdated, live } = host
  const notice = deviceNotice(device, status, 'Waiting for fresh telemetry')
  return <article role="tabpanel" id="host-panel" aria-labelledby={`host-tab-${index}`} tabIndex={0}>
    <div className="host-head">
      <h2>{device.name}</h2>
      {device.demo && <span className="demo">Demo data</span>}
      {showLabel(device) && <b>{device.label}</b>}
      <Status status={status} />
      <div className="system">
        {device.os && <span>{device.os}</span>}
        {device.uptime != null && <span><Clock3 size={14} />{outdated ? 'Last up' : 'Up'} {formatUptime(device.uptime)}</span>}
      </div>
      <div className="freshness">
        {!outdated && <span className={live ? 'healthy' : ''}><Activity size={15} />{live ? 'Live 1s' : 'Snapshot'}</span>}
        <span>Last checked {checkedTime(device.checkedAt)}</span>
        <Availability availability={device.availability} />
      </div>
    </div>
    {notice && <div className={`notice ${status === 'offline' ? 'offline' : 'warn'}`} role="status">
      {notice}.
      {outdated && ' Readings may be outdated.'}
      {outdated && Number.isFinite(Date.parse(device.lastGoodAt ?? '')) && ` Last telemetry ${new Date(device.lastGoodAt).toLocaleString()}`}
    </div>}
    <Metrics {...host} />
    <HostProblems report={problems} device={device.id} status={status} />
    <Inventory device={device} />
    {device.agent_hash && <div className="agent">Agent {device.agent_hash}</div>}
  </article>
}

export function FocusView({ data, loading, error, live, history, reveal, problems }) {
  const [hash, setHash] = useState(globalThis.location.hash)
  useEffect(() => {
    const change = () => setHash(globalThis.location.hash)
    globalThis.addEventListener('hashchange', change)
    return () => globalThis.removeEventListener('hashchange', change)
  }, [])
  useEffect(() => {
    if (!reveal) return
    const target = data.devices.findIndex(device => device.id === reveal.id)
    if (target < 0) return
    globalThis.location.hash = encodeURIComponent(reveal.id)
    const tab = document.getElementById(`host-tab-${target}`)
    if (tab) revealElement(tab, 'nearest')
    // Only a new request moves focus; telemetry polls must not.
  }, [reveal])
  const index = selectedIndex(data.devices, hash)
  const hosts = data.devices.map(device => hostData(device, Boolean(error), deviceEntry(live, device.id), deviceEntry(history, device.id)))
  return <>
    {error && <div className="notice danger" role="alert">{error}</div>}
    {hosts.length ? <>
      <Fleet hosts={hosts} index={index} />
      <Host key={hosts[index].device.id} host={hosts[index]} index={index} problems={problems} />
    </> : !error && <div className="empty" role="status">
      {loading ? 'Establishing telemetry link…' : 'No hosts configured. Add a device to your local configuration.'}
    </div>}
  </>
}
