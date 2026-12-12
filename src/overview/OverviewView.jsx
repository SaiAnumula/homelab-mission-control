import { Activity, CircleAlert, Clock3, Database, Laptop, Monitor, RefreshCw, Server } from 'lucide-react'
import { DeviceMetrics } from './DeviceMetrics.jsx'
import { Inventory } from './Inventory.jsx'
import { deviceStatus } from '../polling.js'

const icons = { pc: Monitor, server: Server, laptop: Laptop }

function formatUptime(seconds = 0) {
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  return days ? `${days}d ${hours}h` : `${hours}h ${Math.floor((seconds % 3600) / 60)}m`
}

const clock = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium' })

function Timestamp({ iso }) {
  const time = Date.parse(iso)
  return Number.isFinite(time) ? <time dateTime={iso} title={new Date(time).toLocaleString()}>{clock.format(time)}</time> : <>Waiting</>
}

function DeviceCard({ device, status, live, history }) {
  const Icon = icons[device.type] || Server
  const outdated = status === 'stale' || status === 'down'
  const fresh = status === 'down' ? null : live
  return <article className="device-card" data-accent={device.accent} aria-label={device.name}>
    <div className="card-head">
      <div className="device-icon"><Icon size={22} /></div>
      <div className="identity">
        <div className="name"><h2>{device.name}</h2>
          {device.label && !(device.demo && device.label.toLowerCase() === 'demo') && <span>{device.label}</span>}
          {device.demo && <span className="demo" title="Demo data. Configure an agent endpoint to connect.">Demo</span>}
        </div>
        <div className="system">{device.os || (device.online ? 'OS unavailable' : 'System unavailable')}
          {device.uptime != null && <span><Clock3 size={12}/>{outdated ? 'Last up' : 'Up'} {formatUptime(device.uptime)}</span>}
        </div>
      </div>
      <span className={`status ${status}`} aria-label={`Status: ${status}`}><i/>{status.toUpperCase()}</span>
    </div>
    {(outdated || (device.error && device.docker_status !== 'error')) &&
      <div className="notice"><CircleAlert size={15}/><div>
        {device.error || (status === 'down' ? 'Host unreachable' : 'Waiting for telemetry')}
        {outdated && <div>Values may be outdated.{device.lastGoodAt && <> Last telemetry <Timestamp iso={device.lastGoodAt}/></>}</div>}
      </div></div>}
    <DeviceMetrics snapshot={device.usage || {}} live={fresh} history={history}/>
    <Inventory device={device}/>
    <div className="checked">
      <span>{!fresh && 'Snapshot · '}Last checked <Timestamp iso={device.checkedAt}/></span>
      {device.agent_hash && <span>Agent <code>{device.agent_hash}</code></span>}
    </div>
  </article>
}

export function OverviewView({ data, loading, error, pollDelay, live, history, onRefresh, controls }) {
  const stale = Boolean(error)
  const statuses = data.devices.map(device => deviceStatus(device, stale))
  const healthy = statuses.filter(status => status === 'up').length
  const count = statuses.length
  const recovery = stale || statuses.some(status => status === 'stale' || status === 'down')
  return <main>
    <header>
      <div className="brand">
        <div className="mark"><Activity size={24} strokeWidth={2.4}/></div>
        <h1>Mission Control</h1>
      </div>
      <div className={`summary ${healthy === count && !stale ? 'up' : 'degraded'}`}>
        <i/>{stale ? 'Telemetry stale' : count ? `${healthy} of ${count} devices healthy` : loading ? 'Connecting' : 'No devices'}
      </div>
      <div className="actions">
        <button onClick={onRefresh} disabled={loading} aria-label="Refresh telemetry" aria-busy={loading}>
          <RefreshCw size={16} className={loading ? 'spin' : ''}/><span>Refresh</span>
        </button>
        {controls}
      </div>
    </header>
    {error && <div className="error" role="alert"><CircleAlert size={18}/>{error}</div>}
    {loading && !count ? <div className="loading" role="status"><Activity/> Connecting to devices…</div> : <section className="device-grid" aria-busy={loading} aria-label="Devices">
      {!error && !count && <div className="loading">No devices configured. Add a device to your local configuration.</div>}
      {data.devices.map((device, i) => <DeviceCard device={device} status={statuses[i]} live={live[device.id]} history={history[device.id]} key={device.id}/>)}
    </section>}
    <footer>
      <span><Database size={14}/>{recovery ? 'Recovery polling' : 'Snapshot'} every {pollDelay / 1000}s</span>
      {Object.values(live).some(Boolean) && <span><Activity size={15}/>Live every 1s</span>}
      <span>Last snapshot <Timestamp iso={data.updatedAt}/></span>
    </footer>
  </main>
}
