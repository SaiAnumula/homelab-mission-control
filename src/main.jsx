import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Activity, Box, ChevronDown, Cpu, ListOrdered, Database, Gamepad2, Gauge, HardDrive, Laptop, Layers, MemoryStick, Monitor, Moon, RefreshCw, Server, ShieldCheck, Sun, Thermometer, Wifi, WifiOff } from 'lucide-react'
import './styles.css'
import { createPoller, deviceStatus, driveUsageStatus } from './polling.js'
import { appendHistory, createLivePoller, formatBytes, formatRate } from './live.js'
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

function levelOf(value) {
  return value > 85 ? 'danger' : value > 70 ? 'warn' : ''
}

/** A filled history graph; values outside 0..max are clamped and gaps break the line. */
function Sparkline({ values: allValues = [], max = 100, tone = 'cyan', label, length = 120 }) {
  const values = allValues.slice(-length)
  const top = Math.max(max, 1)
  const step = 120 / Math.max(length - 1, 1)
  const offset = 120 - step * (values.length - 1)
  const points = values.map((value, index) => Number.isFinite(value)
    ? `${(offset + index * step).toFixed(2)},${(32 - 30 * Math.min(1, Math.max(0, value / top))).toFixed(2)}`
    : null)
  const segments = []
  let current = []
  for (const point of points) {
    if (point) current.push(point)
    else if (current.length) { segments.push(current); current = [] }
  }
  if (current.length) segments.push(current)
  return <svg className={`sparkline ${tone}`} viewBox="0 0 120 32" preserveAspectRatio="none" role="img" aria-label={label}>
    {segments.map(segment => {
      const first = segment[0].split(',')[0], last = segment[segment.length - 1].split(',')[0]
      return <g key={first}>
        <path className="area" d={`M${first},32 L${segment.join(' L')} L${last},32 Z`} />
        <polyline className="line" points={segment.join(' ')} />
      </g>
    })}
  </svg>
}

function CoreGrid({ cores, history }) {
  return <div className="core-grid" style={/** @type {import('react').CSSProperties} */ ({ '--core-rows': Math.ceil(cores.length / (cores.length > 8 ? 2 : 1)) })}>
    {cores.map((value, index) => <div className="core" key={index} title={`Core ${index}: ${value}%`}>
      <small>C{index}</small>
      <Sparkline values={history?.[index]} tone={levelOf(value) || 'green'} label={`Core ${index} history`} length={30} />
      <div className="core-track"><i className={levelOf(value)} style={{ width: `${Math.max(0, Math.min(100, value))}%` }} /></div>
      <b>{value}%</b>
    </div>)}
  </div>
}

function LivePanel({ live, history }) {
  const netMax = Math.max(1, ...(history?.net_rx || []).filter(Number.isFinite), ...(history?.net_tx || []).filter(Number.isFinite))
  return <section className="live-panel" aria-label="Live telemetry">
    <div className="section-title">
      <span><Activity size={14} /> CPU · LIVE</span>
      <small>{live.load ? `LOAD ${live.load.map(value => value.toFixed(2)).join(' ')}` : ''}{Number.isFinite(live.temperature) ? ` · ${live.temperature}°C` : ''}</small>
    </div>
    <div className="live-graph">
      <Sparkline values={history?.cpu} tone={levelOf(live.cpu) || 'cyan'} label="CPU history" />
      <strong>{Number.isFinite(live.cpu) ? `${live.cpu}%` : 'N/A'}</strong>
    </div>
    {live.cores.length > 0 && <CoreGrid cores={live.cores} history={history?.cores} />}
    <div className="live-pair">
      <div>
        <div className="section-title"><span><MemoryStick size={14} /> MEMORY</span><small>{formatBytes(live.memory_used)} / {formatBytes(live.memory_total)}{Number.isFinite(live.swap) ? ` · SWAP ${live.swap}%` : ''}</small></div>
        <Sparkline values={history?.memory} tone={levelOf(live.memory) || 'purple'} label="Memory history" />
      </div>
      <div>
        <div className="section-title"><span><Wifi size={14} /> NETWORK</span><small>↓ {formatRate(live.net_rx)} ↑ {formatRate(live.net_tx)}</small></div>
        <div className="stacked-graph">
          <Sparkline values={history?.net_rx} max={netMax} tone="green" label="Network receive history" />
          <Sparkline values={history?.net_tx} max={netMax} tone="amber" label="Network transmit history" />
        </div>
      </div>
    </div>
    {live.processes.length > 0 && <div className="process-table">
      <div className="section-title"><span><ListOrdered size={14} /> TOP PROCESSES</span><small>CPU · MEM</small></div>
      {live.processes.map(proc => <div className="process-row" key={proc.pid}>
        <span className="pid">{proc.pid}</span>
        <b><TooltipText>{proc.name}</TooltipText></b>
        <div className="core-track"><i className={levelOf(proc.cpu)} style={{ width: `${Math.min(100, proc.cpu)}%` }} /></div>
        <em>{proc.cpu.toFixed(1)}%</em>
        <em>{Number.isFinite(proc.memory) ? `${proc.memory.toFixed(1)}%` : '—'}</em>
      </div>)}
    </div>}
  </section>
}

/** Live values replace the ten-second snapshot wherever both exist. */
function mergeUsage(usage, live) {
  if (!live) return usage
  const pick = (key, fallback) => Number.isFinite(live[key]) ? live[key] : fallback
  const rate = (key, fallback) => Number.isFinite(live[key]) ? formatRate(live[key]) : fallback
  return {
    ...usage,
    cpu: pick('cpu', usage.cpu),
    memory: pick('memory', usage.memory),
    gpu: pick('gpu', usage.gpu),
    gpu_vram: pick('gpu_vram', usage.gpu_vram),
    temperature: pick('temperature', usage.temperature),
    net_rx_rate: rate('net_rx', usage.net_rx_rate),
    net_tx_rate: rate('net_tx', usage.net_tx_rate),
    disk_read_rate: rate('disk_read', usage.disk_read_rate),
    disk_write_rate: rate('disk_write', usage.disk_write_rate),
  }
}

function DeviceCard({ device, index, stale, live, history }) {
  const status = deviceStatus(device, stale)
  const Icon = icons[device.type] || Server
  const fresh = live && status !== 'down' ? live : null
  const usage = mergeUsage(device.usage || {}, fresh)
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
    {fresh && <LivePanel live={fresh} history={history} />}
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
  const [live, setLive] = useState(/** @type {Record<string, any>} */ ({}))
  const [history, setHistory] = useState(/** @type {Record<string, any>} */ ({}))
  useEffect(() => {
    const livePoller = createLivePoller({
      onData: data => { setLive(data.devices); setHistory(previous => appendHistory(previous, data.devices, { now: Date.now() })) },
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
      {data.devices.map((device, i) => <DeviceCard device={device} index={i} stale={stale} live={live[device.id]} history={history[device.id]} key={device.id}/>) }
    </section>}
    <footer><span><ShieldCheck size={14}/> SECURE LOCAL TELEMETRY</span><span>{error || data.devices.some(d => ['stale', 'down'].includes(deviceStatus(d))) ? 'RECOVERY VIEW' : 'TELEMETRY'} · {pollDelay / 1000}S{Object.values(live).some(Boolean) && ' · LIVE 1S'}</span><span><Database size={14}/> {data.updatedAt ? new Date(data.updatedAt).toLocaleTimeString() : 'WAITING'}</span></footer>
    <ThemeToggle mode={themeMode} onCycle={cycleTheme} />
  </main>
}

const root = document.getElementById('root')
if (!root) throw new Error('Dashboard root is missing')
createRoot(root).render(<App />)
