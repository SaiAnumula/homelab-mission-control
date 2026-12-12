import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Activity, Box, ChevronDown, Cpu, Database, Gamepad2, Gauge, HardDrive, Laptop, Layers, MemoryStick, Monitor, Moon, RefreshCw, Server, ShieldCheck, Sun, Thermometer, Wifi, WifiOff } from 'lucide-react'
import './styles.css'
import { createPoller, deviceStatus, driveUsageStatus } from './polling.js'
import { STORAGE_KEY, applyTheme, describe, nextMode, readPreference, savePreference } from './theme.js'

const icons = { pc: Cpu, server: Server, laptop: Laptop }

function formatUptime(seconds = 0) {
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  return days ? `${days}d ${hours}h` : `${hours}h ${Math.floor((seconds % 3600) / 60)}m`
}

function Meter({ label, value, Icon, unit = '%', tone = /** @type {string | null} */ (null) }) {
  const safe = Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : 0
  const level = tone !== null ? tone : safe > 85 ? 'danger' : safe > 70 ? 'warn' : ''
  return <div className="meter">
    <div className="meter-top"><span><Icon size={15} />{label}</span><strong>{Number.isFinite(value) ? `${value}${unit}` : 'N/A'}</strong></div>
    <div className="track"><i className={level} style={{ width: `${safe}%` }} /></div>
  </div>
}

function TooltipText({ children }) {
  if (!children) return '—'
  return <span className="tooltip-text" data-tooltip={children} tabIndex={0}>
    <span className="tooltip-value">{children}</span>
  </span>
}

function healthLabel(health) {
  return health === 'healthy' ? 'HEALTHY' : health === 'warning' ? 'WARNING' : health === 'failing' ? 'FAILING' : 'SMART N/A'
}

function DriveRow({ drive, primary = false }) {
  const pressure = driveUsageStatus(drive)
  const usageTone = pressure === 'critical' ? 'danger' : pressure === 'warning' ? 'warn' : ''
  return <div className={`drive-row ${primary ? 'primary' : ''}`}>
    <div className="drive-name">
      <HardDrive size={14} />
      <span><b><TooltipText>{drive.model || drive.name || 'Storage device'}</TooltipText></b><small>{drive.mount || 'Not mounted'} · {drive.device}</small></span>
    </div>
    <strong>{drive.capacity || '—'}</strong>
    <em className={usageTone} title={usageTone ? `Above the ${pressure} disk pressure threshold` : undefined}>
      {Number.isFinite(drive.usage) ? `${drive.usage}% USED` : 'USAGE N/A'}
    </em>
    <i className={`health ${drive.health || 'unavailable'}`}>{healthLabel(drive.health)}</i>
  </div>
}

function DriveDetails({ drives = [], fallback }) {
  const primary = drives.find(drive => drive.primary) || drives[0]
  if (!primary) return <div className="drive-panel"><div className="drive-label">STORAGE</div><b>{fallback || '—'}</b></div>
  const others = drives.filter(drive => drive !== primary)
  if (!others.length) return <div className="drive-panel"><div className="drive-label">STORAGE</div><DriveRow drive={primary} primary /></div>
  return <details className="drive-panel">
    <summary>
      <span className="drive-label">STORAGE · {drives.length} DRIVES</span>
      <DriveRow drive={primary} primary />
      <ChevronDown className="drive-chevron" size={16} />
    </summary>
    <div className="drive-list">{others.map(drive => <DriveRow drive={drive} key={drive.device || drive.name} />)}</div>
  </details>
}

function formatDetectedTime(iso) {
  if (!iso) return 'Prior to current logs'
  const parsed = Date.parse(iso)
  if (!Number.isFinite(parsed)) return 'Prior to current logs'
  return new Date(parsed).toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  })
}

function BtrfsDetails({ mounts }) {
  const [open, setOpen] = useState(false)
  // Only mounts worth attention render: climbing device errors, or a
  // collector that cannot read a Btrfs filesystem it knows is there.
  const notable = (mounts || []).filter(mount => mount.status !== 'ok')
  if (!notable.length) return null
  const hasErrors = notable.some(mount => mount.status === 'errors')
  const totalErrors = notable.reduce((sum, mount) => sum + (Number.isFinite(mount.total_errors) ? mount.total_errors : 0), 0)
  const latestIso = notable
    .map(mount => mount.last_error_at)
    .filter(iso => typeof iso === 'string' && Number.isFinite(Date.parse(iso)))
    .sort((a, b) => Date.parse(b) - Date.parse(a))[0] || null
  const mountSummary = notable.map(mount => mount.mount).join(', ')
  const summarySubtitle = hasErrors
    ? `${mountSummary} · Last detected: ${formatDetectedTime(latestIso)}`
    : `${mountSummary} · device stats unavailable`
  const summaryTitle = latestIso
    ? new Date(latestIso).toLocaleString()
    : 'No matching kernel error in current logs (cumulative counter)'
  return <details
    className="drive-panel btrfs-panel"
    open={open}
    onToggle={event => setOpen(event.currentTarget.open)}
  >
    <summary>
      <span className="drive-label">BTRFS{notable.length > 1 ? ` · ${notable.length} MOUNTS` : ''}</span>
      <div className="drive-row btrfs-row primary">
        <div className="drive-name">
          <HardDrive size={14} />
          <span>
            <b>{hasErrors ? 'Filesystem Errors' : 'Stats Unavailable'}</b>
            <small title={hasErrors ? summaryTitle : undefined}>{summarySubtitle}</small>
          </span>
        </div>
        <em>{hasErrors ? `${totalErrors} ${totalErrors === 1 ? 'ERROR' : 'ERRORS'}` : 'N/A'}</em>
        <i className={`health ${hasErrors ? 'failing' : 'unavailable'}`}>{hasErrors ? 'DEVICE ERRORS' : 'STATS N/A'}</i>
      </div>
      <ChevronDown className="drive-chevron" size={16} />
    </summary>
    <div className="drive-list">
      {notable.map(mount => {
        const errorText = mount.status === 'errors'
          ? Object.entries(mount.errors || {}).filter(([, value]) => value > 0)
            .map(([key, value]) => `${key.replace(/_errs$/, '').toUpperCase()} ${value}`).join(' · ') || 'ERRORS'
          : 'device stats unavailable'
        const detectedFull = mount.last_error_at && Number.isFinite(Date.parse(mount.last_error_at))
          ? new Date(mount.last_error_at).toLocaleString()
          : 'No matching kernel error in current logs (cumulative counter)'
        return <div className="drive-row btrfs-row" key={mount.mount}>
          <div className="drive-name">
            <HardDrive size={14} />
            <span>
              <b><TooltipText>{mount.mount}</TooltipText></b>
              <small title={mount.status === 'errors' ? detectedFull : undefined}>
                {mount.status === 'errors' ? `Last detected: ${formatDetectedTime(mount.last_error_at)}` : 'Collector could not read stats'}
              </small>
            </span>
          </div>
          <em>{errorText}</em>
          <i className={`health ${mount.status === 'errors' ? 'failing' : 'unavailable'}`}>{mount.status === 'errors' ? 'ERRORS' : 'N/A'}</i>
        </div>
      })}
    </div>
  </details>
}

function DeviceCard({ device, index, stale }) {
  const status = deviceStatus(device, stale)
  const Icon = icons[device.type] || Server
  const usage = device.usage || {}
  const drives = device.drives || []
  const dockerError = device.docker_status === 'error'
  return <article className={`device-card accent-${device.accent || 'green'}`} style={/** @type {import('react').CSSProperties} */ ({ '--delay': `${index * 70}ms` })}>
    <div className="card-head">
      <div className="device-icon"><Icon size={22} /></div>
      <div className="identity"><span>{device.label || 'SYSTEM NODE'}</span><h2>{device.name}</h2></div>
      <div className={`status ${status}`} aria-label={`Status: ${status}`}>{status === 'up' ? <Wifi size={14}/> : <WifiOff size={14}/>} {status.toUpperCase()}</div>
    </div>
    {device.demo && <div className="demo-tag">DEMO DATA · configure endpoint to connect</div>}
    <div className="system-line">
      <span>{status === 'stale' ? (device.error || 'Telemetry may be outdated') : device.online ? (device.os || 'System unavailable') : 'Host unreachable'}</span>
      <span>{status === 'stale' ? (device.uptime != null ? `LAST UP ${formatUptime(device.uptime)}` : 'CONNECTING') : device.online ? `UP ${formatUptime(device.uptime)}` : 'DISCONNECTED'}</span>
    </div>
    <div className="last-checked">Last checked: {Number.isFinite(Date.parse(device.checkedAt)) ? new Date(device.checkedAt).toLocaleTimeString() : 'Waiting'}{['stale', 'down'].includes(status) && ' · Values may be outdated'}{device.lastGoodAt && ` · Last telemetry: ${new Date(device.lastGoodAt).toLocaleTimeString()}`}{device.agent_hash && ` · Agent ${device.agent_hash}`}</div>
    <div className="spec-grid">
      <div><small>PROCESSOR</small><b><TooltipText>{device.specs?.cpu}</TooltipText></b><em>{device.specs?.cores}</em></div>
      <div><small>MEMORY</small><b>{device.specs?.memory || '—'}</b></div>
      <div>
        <small>GRAPHICS</small>
        <b><TooltipText>{device.specs?.gpu}</TooltipText></b>
        {device.specs?.vram && <em>VRAM {device.specs.vram}</em>}
      </div>
    </div>
    <DriveDetails drives={device.drives} fallback={device.specs?.disk} />
    <BtrfsDetails mounts={device.btrfs} />
    <div className="meters">
      <Meter label="CPU LOAD" value={usage.cpu} Icon={Cpu} />
      <Meter label="GPU LOAD" value={usage.gpu} Icon={Gauge} />
      {Number.isFinite(usage.gpu_vram) && <Meter label="GPU VRAM" value={usage.gpu_vram} Icon={Layers} />}
      <Meter label="MEMORY" value={usage.memory} Icon={MemoryStick} />
      <Meter
        label="STORAGE"
        value={usage.disk}
        Icon={HardDrive}
        tone={(() => { const pressure = driveUsageStatus(drives.find(drive => drive.primary) || drives[0]); return pressure === 'critical' ? 'danger' : pressure === 'warning' ? 'warn' : '' })()}
      />
      {Number.isFinite(usage.temperature) && <Meter label="THERMAL" value={usage.temperature} Icon={Thermometer} unit="°C" />}
    </div>
    {(usage.net_rx_rate || usage.net_tx_rate || usage.disk_read_rate || usage.disk_write_rate) && (
      <div className="io-grid">
        <div className="io-item" title="Network Throughput">
          <small><Activity size={10} /> NETWORK</small>
          <span>↓ {usage.net_rx_rate || '0 B/s'} &nbsp; ↑ {usage.net_tx_rate || '0 B/s'}</span>
        </div>
        <div className="io-item" title="Disk Throughput">
          <small><HardDrive size={10} /> DISK I/O</small>
          <span>R: {usage.disk_read_rate || '0 B/s'} &nbsp; W: {usage.disk_write_rate || '0 B/s'}</span>
        </div>
      </div>
    )}
    {!!(device.containers?.length || dockerError) && <div className="containers">
      <div className="section-title">
        <span><Box size={14}/> CONTAINERS</span>
        <small>{dockerError ? 'DOCKER CHECK FAILED' : `${device.containers.filter(c => c.state === 'running').length}/${device.containers.length} ACTIVE`}</small>
      </div>
      {dockerError && <div className="container-row">
        <span className="pulse unhealthy" />
        <b>Docker collector</b>
        <em>{device.error || 'Docker status check failed'}</em>
      </div>}
      {device.containers.map((container) => {
        const running = container.state === 'running'
        const pulseClass = !running
          ? 'stopped'
          : container.health === 'unhealthy'
          ? 'unhealthy'
          : container.health === 'starting'
          ? 'starting'
          : container.health === 'healthy'
          ? ''
          : 'nocheck'
        const healthPrefix = !running
          ? ''
          : container.health === 'healthy' ? 'HEALTHY · '
          : container.health === 'unhealthy' ? 'UNHEALTHY · '
          : container.health === 'starting' ? 'STARTING · '
          : 'NO CHECK · '
        return <div className="container-row" key={container.name}>
          <span className={`pulse ${pulseClass}`} title={healthPrefix.trim() || undefined} />
          <b><TooltipText>{container.name}</TooltipText></b>
          <em>{healthPrefix}{container.status || container.state}</em>
        </div>
      })}
    </div>}
    {!!device.services?.length && <div className="containers services">
      <div className="section-title"><span><Gamepad2 size={14}/> SERVICES</span><small>{device.services.filter(s => s.state === 'active').length}/{device.services.length} ACTIVE</small></div>
      {device.services.map((service) => <div className="container-row" key={service.id}>
        <span className={`pulse ${service.state !== 'active' ? 'stopped' : ''}`} />
        <b><TooltipText>{service.name}</TooltipText></b><em>{service.state.toUpperCase()} · {service.detail}</em>
      </div>)}
    </div>}
  </article>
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

function App() {
  const [themeMode, cycleTheme] = useTheme()
  const [data, setData] = useState(/** @type {{ devices: Array<{id: string, online: boolean, checkedAt?: string}>, updatedAt?: string }} */ ({ devices: [] }))
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [pollDelay, setPollDelay] = useState(10000)
  const poller = useRef(/** @type {ReturnType<typeof createPoller> | null} */ (null))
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
  const stale = Boolean(error)
  const online = data.devices.filter(d => deviceStatus(d, stale) === 'up').length
  const summary = stale ? 'TELEMETRY STALE' : loading && !data.devices.length ? 'CONNECTING' : !data.devices.length ? 'NO NODES' : online === data.devices.length ? 'NETWORK UP' : 'NETWORK DEGRADED'
  return <main>
    <header>
      <div className="brand"><div className="mark"><Activity size={23}/></div><div><span>SYS::OVERVIEW</span><h1>mission_control</h1></div></div>
      <div className="header-right">
        <div className="summary"><span><i /> {summary}</span><b>{online}<small> / {data.devices.length} NODES</small></b></div>
        <button onClick={() => poller.current?.refresh()} disabled={loading} aria-label="Refresh telemetry" aria-busy={loading}><RefreshCw size={18} className={loading ? 'spin' : ''}/></button>
      </div>
    </header>
    <div className="rule"><span>{stale ? 'STALE TELEMETRY' : 'TELEMETRY'}</span><i /></div>
    {error && <div className="error" role="alert">{error}</div>}
    {loading && !data.devices.length ? <div className="loading"><Activity/> Establishing telemetry link…</div> : <section className="device-grid" aria-busy={loading}>
      {!loading && !error && !data.devices.length && <div className="loading">No devices configured. Add nodes to your local configuration.</div>}
      {data.devices.map((device, i) => <DeviceCard device={device} index={i} stale={stale} key={device.id}/>) }
    </section>}
    <footer><span><ShieldCheck size={14}/> SECURE LOCAL TELEMETRY</span><span>{error || data.devices.some(d => ['stale', 'down'].includes(deviceStatus(d))) ? 'RECOVERY VIEW' : 'TELEMETRY'} · {pollDelay / 1000}S</span><span><Database size={14}/> {data.updatedAt ? new Date(data.updatedAt).toLocaleTimeString() : 'WAITING'}</span></footer>
    <ThemeToggle mode={themeMode} onCycle={cycleTheme} />
  </main>
}

const root = document.getElementById('root')
if (!root) throw new Error('Dashboard root is missing')
createRoot(root).render(<App />)
