import { use, useId, useState } from 'react'
import { Activity, ArrowDown, ArrowUp, ChevronDown, Cpu, HardDrive, ListOrdered } from 'lucide-react'
import { formatBytes, formatRate } from '../live.js'
import { ThresholdsContext, level } from '../thresholds.js'

function Trace({ values, max, secondary = false }) {
  const id = useId()
  // Use sample indices for x. A missing observation must break both the line and its fill.
  const end = Math.max(1, values.length - 1)
  let line = '', area = '', start = 0, previous = null
  values.forEach((value, x) => {
    if (!Number.isFinite(value)) {
      previous = null
      return
    }
    const y = 100 - Math.round(Math.min(1, Math.max(0, value / max)) * 1000) / 10
    if (previous === null) start = x
    const segment = previous === null ? `M${x} ${y}` : `C${x - 0.5} ${previous} ${x - 0.5} ${y} ${x} ${y}`
    line += segment
    area += segment
    if (!Number.isFinite(values[x + 1])) area += `V100H${start}Z`
    previous = y
  })
  return <svg className={secondary ? 'trace secondary' : 'trace'} viewBox={`0 0 ${end} 100`} preserveAspectRatio="none" aria-hidden="true">
    <defs>
      <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
        <stop stopColor="currentColor" stopOpacity=".32"/>
        <stop offset="1" stopColor="currentColor" stopOpacity=".03"/>
      </linearGradient>
    </defs>
    <path d={area} fill={`url(#${id})`}/>
    <path d={line} fill="none" vectorEffect="non-scaling-stroke" stroke="currentColor" strokeLinecap="round"/>
  </svg>
}

const metrics = [
  { key: 'cpu', label: 'CPU', title: 'CPU load' },
  { key: 'gpu', label: 'GPU', title: 'GPU load' },
  { key: 'memory', label: 'Mem', title: 'Memory usage' },
  { key: 'temperature', label: 'Temp', title: 'Temperature' },
  { key: 'net_rx', label: 'Net', title: 'Network traffic' },
]

function History({ metric, history, core, open, setOpen }) {
  const { key, title } = metric
  const values = core != null ? history.cores[core] : history[key]
  const label = core != null ? `Core ${core} load` : title
  const network = core == null && key === 'net_rx'
  const unit = core == null && key === 'temperature' ? '°C' : '%'
  const peak = Math.max(0, ...values.filter(Number.isFinite))
  const sentPeak = network ? Math.max(0, ...history.net_tx.filter(Number.isFinite)) : 0
  const max = network ? Math.max(1, peak, sentPeak)
    : Math.max(20, Math.ceil(peak / 20) * 20)
  const axis = value => network ? formatRate(value) : `${value}${unit}`
  const end = values.length - 1
  const last = values[end]
  const description = network ? `peak receive ${axis(peak)}, peak send ${axis(sentPeak)}` : `peak ${axis(peak)}`
  return <details className="history" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="section-title">
      <strong><Activity size={15}/>{label}<span className="live-label">Live</span></strong>
      {network ? <span className="legend"><span>↓ Receive</span><span>↑ Send</span></span>
        : <span>Peak <code>{axis(peak)}</code></span>}
      <ChevronDown size={15} className="chevron"/>
    </summary>
    <div className="graph" role="img" aria-label={`${label} history, ${values.length} samples, ${description}`}>
      <div className="scale"><span>{axis(max)}</span><span>{axis(max / 2)}</span><span>0</span></div>
      <div className="plot">
        <Trace values={values} max={max}/>
        {Number.isFinite(last) && <i className="latest" style={{ bottom: `${last / max * 100}%` }}/>}
        {network && <Trace values={history.net_tx} max={max} secondary/>}
      </div>
      <div className="timeline">
        {end < 4 ? <span>Collecting samples…</span> : [1, .75, .5, .25].map(fraction => {
          const then = history.times.at(-1 - Math.round(end * fraction))
          return <span key={fraction}>−{Math.round((history.times.at(-1) - then) / 1000)}s</span>
        })}
        <span>Now</span>
      </div>
    </div>
  </details>
}

function Cores({ live, core, selectCore }) {
  const { cpu } = use(ThresholdsContext)
  const columns = Math.min(6, Math.max(3, Math.ceil(live.cores.length / 4)))
  return <div className="cores">
    <div className="section-title">
      <strong><Cpu size={15}/>CPU cores</strong>
      {live.load?.length > 0 && <span title="Load averages over 1, 5 and 15 minutes">Load <code>{live.load.map(value => value.toFixed(2)).join('  ')}</code></span>}
    </div>
    <div className={columns === 6 ? 'core-grid dense' : 'core-grid'} style={{ gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))` }}>
      {live.cores.map((value, index) => <button type="button" key={index} className={`core ${level(value, cpu)}`} aria-label={`Core ${index}: ${value}%`} aria-pressed={index === core}
        title={index === core ? 'Return to device history' : `Show core ${index} history`}
        onClick={() => selectCore(index === core ? null : index)}
        style={{ backgroundColor: `color-mix(in srgb, var(--heat) ${Math.min(100, Math.max(0, value))}%, var(--idle))` }}>
        <span>{index}</span>{value}%
      </button>)}
    </div>
  </div>
}

// The agent lists only processes that used CPU since its last sample, so the count
// changes every second. A fixed-height scroller keeps the card from resizing.
function Processes({ processes }) {
  return <div className="processes">
    <div className="section-title"><strong><ListOrdered size={16}/>Top processes</strong></div>
    <div className="process-scroll">
    <table>
    <thead><tr><th>Process</th><th>PID</th><th>CPU</th><th>Mem</th></tr></thead>
    <tbody>
      {!processes.length && <tr><td colSpan={4} className="idle">No process used CPU this second</td></tr>}
      {processes.map(proc => <tr key={proc.pid}>
        <th scope="row"><span tabIndex={0} title={proc.name}>{proc.name}</span></th>
        <td>{proc.pid}</td>
        <td><progress aria-label={`${proc.name} CPU`} value={proc.cpu} max="100"/>{proc.cpu.toFixed(1)}%</td>
        <td>{Number.isFinite(proc.memory) ? `${proc.memory.toFixed(1)}%` : '—'}</td>
      </tr>)}
    </tbody>
    </table>
    </div>
  </div>
}

export function DeviceMetrics({ snapshot, live, history }) {
  const [selected, select] = useState(metrics[0])
  const [selectedCore, selectCore] = useState(/** @type {number | null} */ (null))
  const [historyOpen, setHistoryOpen] = useState(true)
  const core = selectedCore != null && selectedCore < live?.cores.length ? selectedCore : null
  const reading = key => Number.isFinite(live?.[key]) ? live[key] : snapshot[key]
  const rate = key => Number.isFinite(live?.[key]) ? formatRate(live[key]) : snapshot[`${key}_rate`]
  const available = metric => live && (history[metric.key].some(Number.isFinite)
    || (metric.key === 'net_rx' && history.net_tx.some(Number.isFinite)))
  const current = available(selected) || core != null ? selected : metrics.find(available)
  const vram = reading('gpu_vram')
  const thresholds = use(ThresholdsContext)
  return <section className="metrics" aria-label={live ? 'Live telemetry' : 'Snapshot telemetry'}>
    <div className="kpis">
      {metrics.map(metric => {
        const { key, label, title } = metric
        const value = reading(key)
        const network = key === 'net_rx'
        const enabled = available(metric)
        const values = enabled ? history[key].slice(-30) : []
        const tx = enabled && network ? history.net_tx.slice(-30) : []
        const max = Math.max(network ? 1 : 20, ...values.filter(Number.isFinite), ...tx.filter(Number.isFinite))
        return <button type="button" className="kpi" disabled={!enabled} key={key} onClick={() => { selectCore(null); select(metric); setHistoryOpen(true) }}
          title={enabled ? `Show ${title.toLowerCase()} history` : title}
          aria-pressed={core == null && current === metric}>
          <span>{label}</span>
          {network ? <span className="rates">
            <span><ArrowDown size={12} aria-label="Receive"/>{rate('net_rx') || '—'}</span>
            <span><ArrowUp size={12} aria-label="Send"/>{rate('net_tx') || '—'}</span>
          </span> : <b className={level(value, thresholds[key])}>
            {Number.isFinite(value) ? <>{value}<small>{key === 'temperature' ? '°C' : '%'}</small></> : '—'}
          </b>}
          {!live && !network && Number.isFinite(value) && <progress aria-label={title} max="100" value={value}/>}
          {current && <span className="spark">
            {enabled && <Trace values={values} max={max}/>}
            {tx.length > 0 && <Trace values={tx} max={max} secondary/>}
          </span>}
        </button>
      })}
    </div>
    {current && <History metric={current} history={history} core={core} open={historyOpen} setOpen={setHistoryOpen}/>}
    {!!live?.cores.length && <Cores live={live} core={core} selectCore={index => { selectCore(index); setHistoryOpen(true) }}/>}
    {(Number.isFinite(live?.memory_used) || Number.isFinite(live?.swap) || Number.isFinite(vram)) &&
      <div className="capacity">
        {Number.isFinite(live?.memory_used) && <span>RAM <code>{formatBytes(live.memory_used)} / {formatBytes(live.memory_total)}</code></span>}
        {Number.isFinite(live?.swap) && <span>Swap <code>{live.swap}%</code></span>}
        {Number.isFinite(vram) && <span>VRAM <code>{vram}%</code></span>}
      </div>}
    {(rate('disk_read') || rate('disk_write')) && <div className="io">
      <strong><HardDrive size={15}/>Disk I/O</strong>
      <span>Read <code>{rate('disk_read') || '—'}</code></span>
      <span>Write <code>{rate('disk_write') || '—'}</code></span>
    </div>}
    {live && <Processes processes={live.processes}/>}
  </section>
}
