import { useEffect, useRef, useState } from 'react'
import { Activity, AlertTriangle, Clock3, Laptop, Monitor, Server } from 'lucide-react'
import { deviceStatus } from '../polling.js'
import { alertCount, hostShortcut, selectedIndex } from './focus.js'
import { Metrics, Trace, reading } from './metrics.jsx'
import { Inventory } from './inventory.jsx'

const icons = { pc: Monitor, server: Server, laptop: Laptop }
const metrics = { cpu: 'CPU', memory: 'Mem', gpu: 'GPU', temperature: 'Temp' }
const clock = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium' })
const checkedTime = date => Number.isFinite(Date.parse(date)) ? clock.format(new Date(date)) : 'Waiting'

function formatUptime(seconds) {
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  return days ? `${days}d ${hours}h` : `${hours}h ${Math.floor((seconds % 3600) / 60)}m`
}

function hostData(device, stale, sample, series) {
  const status = deviceStatus(device, stale)
  const outdated = status === 'down' || status === 'stale'
  const live = outdated ? null : sample
  const usage = { ...device.usage }
  if (live) {
    for (const key of [...Object.keys(metrics), 'gpu_vram']) {
      if (Number.isFinite(live[key])) usage[key] = live[key]
    }
  }
  return { device, status, outdated, usage, live, history: live ? series : null }
}

function Status({ status }) {
  return <span className={`status ${status}`}>{status.toUpperCase()}</span>
}

function Fleet({ hosts, index }) {
  const rail = useRef(/** @type {HTMLDivElement | null} */ (null))
  const count = hosts.length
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
          (target instanceof globalThis.HTMLElement && (target.isContentEditable || target.closest('input, textarea, select')))) return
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
            const values = history?.[key]?.slice(-36)
            return <span key={key} className={key}>
              <span>{name} <b>{reading(usage[key], key === 'temperature' ? '°C' : '%')}</b></span>
              {Number.isFinite(usage[key]) && values?.some(Number.isFinite)
                ? <Trace values={values} max={Math.max(10, ...values)} />
                : <i />}
            </span>
          })}
        </span>
        {outdated && <span className="outdated">Readings may be outdated</span>}
      </button>
    })}
  </div>
}

function Host({ host, index }) {
  const { device, status, outdated, live } = host
  return <article role="tabpanel" id="host-panel" aria-labelledby={`host-tab-${index}`} tabIndex={0}>
    <div className="host-head">
      <h2>{device.name}</h2>
      {device.demo && <span className="demo">Demo data</span>}
      {device.label && !(device.demo && device.label.toLowerCase() === 'demo') && <b>{device.label}</b>}
      <Status status={status} />
      <div className="system">
        {device.os && <span>{device.os}</span>}
        {device.uptime != null && <span><Clock3 size={14} />{outdated ? 'Last up' : 'Up'} {formatUptime(device.uptime)}</span>}
      </div>
      <div className="freshness">
        {!outdated && <span className={live ? 'healthy' : ''}><Activity size={15} />{live ? 'Live 1s' : 'Snapshot'}</span>}
        <span>Last checked {checkedTime(device.checkedAt)}</span>
      </div>
    </div>
    {(outdated || (device.error && device.docker_status !== 'error')) && <div className="notice warn" role="status">
      {device.error || (status === 'down' ? 'Host unreachable' : 'Waiting for fresh telemetry')}.
      {outdated && ' Readings may be outdated.'}
      {outdated && Number.isFinite(Date.parse(device.lastGoodAt ?? '')) && ` Last telemetry ${new Date(device.lastGoodAt).toLocaleString()}`}
    </div>}
    <Metrics {...host} />
    <Inventory device={device} />
    {device.agent_hash && <div className="agent">Agent {device.agent_hash}</div>}
  </article>
}

export function FocusView({ data, loading, error, live, history }) {
  const [hash, setHash] = useState(globalThis.location.hash)
  useEffect(() => {
    const change = () => setHash(globalThis.location.hash)
    globalThis.addEventListener('hashchange', change)
    return () => globalThis.removeEventListener('hashchange', change)
  }, [])
  const index = selectedIndex(data.devices, hash)
  const hosts = data.devices.map(device => hostData(device, Boolean(error), live[device.id], history[device.id]))
  return <>
    {error && <div className="notice danger" role="alert">{error}</div>}
    {hosts.length ? <>
      <Fleet hosts={hosts} index={index} />
      <Host key={hosts[index].device.id} host={hosts[index]} index={index} />
    </> : !error && <div className="empty" role="status">
      {loading ? 'Establishing telemetry link…' : 'No hosts configured. Add a device to your local configuration.'}
    </div>}
  </>
}
