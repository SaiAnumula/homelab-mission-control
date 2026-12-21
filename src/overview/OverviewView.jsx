import { useEffect } from 'react'
import { Activity, CircleAlert, Clock3, Server } from 'lucide-react'
import { DeviceMetrics } from './DeviceMetrics.jsx'
import { Inventory } from './Inventory.jsx'
import { deviceStatus } from '../polling.js'
import { clock, deviceNotice, formatUptime, icons, showLabel } from '../device.js'
import { cardId } from '../incidents.js'
import { revealElement } from '../reveal.js'

function Timestamp({ iso }) {
  const time = Date.parse(iso)
  return Number.isFinite(time) ? <time dateTime={iso} title={new Date(time).toLocaleString()}>{clock.format(time)}</time> : <>Waiting</>
}

function Availability({ availability }) {
  if (!availability) return null
  if (availability.percent == null) return <span>Not enough uptime data yet</span>
  return <span>{availability.percent}% up, 24h{availability.lastDownAt && <> · Last down <Timestamp iso={availability.lastDownAt}/></>}</span>
}

function DeviceCard({ device, status, live, history }) {
  const Icon = icons[device.type] || Server
  const outdated = ['stale', 'down', 'offline'].includes(status)
  const offline = status === 'down' || status === 'offline'
  const fresh = offline ? null : live
  const notice = deviceNotice(device, status, 'Waiting for telemetry')
  return <article className="device-card" id={cardId(device.id)} tabIndex={-1} data-accent={device.accent} aria-label={device.name}>
    <div className="card-head">
      <div className="device-icon"><Icon size={22} /></div>
      <div className="identity">
        <div className="name"><h2>{device.name}</h2>
          {showLabel(device) && <span>{device.label}</span>}
          {device.demo && <span className="demo" title="Demo data. Configure an agent endpoint to connect.">Demo</span>}
        </div>
        <div className="system">{device.os || (device.online ? 'OS unavailable' : 'System unavailable')}
          {device.uptime != null && <span><Clock3 size={12}/>{outdated ? 'Last up' : 'Up'} {formatUptime(device.uptime)}</span>}
        </div>
      </div>
      <span className={`status ${status}`} aria-label={`Status: ${status}`}><i/>{status.toUpperCase()}</span>
    </div>
    {notice &&
      <div className={`notice${status === 'offline' ? ' offline' : ''}`}><CircleAlert size={15}/><div>
        {notice}
        {outdated && <div>Values may be outdated.{device.lastGoodAt && <> Last telemetry <Timestamp iso={device.lastGoodAt}/></>}</div>}
      </div></div>}
    <DeviceMetrics snapshot={device.usage || {}} live={fresh} history={offline ? null : history}/>
    <Inventory device={device}/>
    <div className="checked">
      <span>{!fresh && 'Snapshot · '}Last checked <Timestamp iso={device.checkedAt}/></span>
      <Availability availability={device.availability}/>
      {device.agent_hash && <span>Agent <code>{device.agent_hash}</code></span>}
    </div>
  </article>
}

export function OverviewView({ data, loading, error, live, history, reveal }) {
  useEffect(() => {
    const card = reveal && document.getElementById(cardId(reveal.id))
    if (card) revealElement(card, 'start')
  }, [reveal])
  const statuses = data.devices.map(device => deviceStatus(device, Boolean(error)))
  const count = statuses.length
  return <>
    {error && <div className="error" role="alert"><CircleAlert size={18}/>{error}</div>}
    {loading && !count ? <div className="loading" role="status"><Activity/> Establishing telemetry link…</div> : <section className="device-grid" aria-busy={loading} aria-label="Devices">
      {!error && !count && <div className="loading">No devices configured. Add a device to your local configuration.</div>}
      {data.devices.map((device, i) => <DeviceCard device={device} status={statuses[i]} live={live[device.id]} history={history[device.id]} key={device.id}/>)}
    </section>}
  </>
}
