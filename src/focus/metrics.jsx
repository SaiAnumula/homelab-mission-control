import { use, useId, useState } from 'react'
import { Activity, ArrowDown, ArrowDownUp, ArrowUp, Cpu, EthernetPort, Gauge, HardDrive, ListOrdered, MemoryStick, Thermometer } from 'lucide-react'
import { formatBytes, formatRate } from '../live.js'
import { sortProcesses } from './focus.js'
import { ThresholdsContext, level } from '../thresholds.js'

export function reading(value, unit = '%') {
  return Number.isFinite(value) ? `${value}${unit}` : 'N/A'
}

export function Meter({ value }) {
  if (!Number.isFinite(value)) return null
  return <span className="meter" aria-hidden="true"><i style={{ width: `${Math.max(0, Math.min(value, 100))}%` }} /></span>
}

/** @param {{ values?: Array<number | null>, max?: number, label?: string, large?: boolean, secondary?: boolean }} props */
export function Trace({ values = [], max = 100, label, large = false, secondary = false }) {
  const id = useId()
  const paths = []
  let line = '', start = 0
  for (let i = 0; i < values.length; i++) {
    const value = values[i]
    if (value == null || !Number.isFinite(value)) continue
    const end = values.length === 1 ? 1000 : Math.round(1000 * i / (values.length - 1))
    const y = Math.round(1000 * (1 - Math.min(1, Math.max(0, value / max))))
    if (!line) start = end
    line += `${line ? 'L' : 'M'}${end} ${y}`
    if (!Number.isFinite(values[i + 1])) {
      paths.push(<g key={i}>
        <path d={`${line}V1000H${start}Z`} fill={`url(#${id})`} />
        <path d={start === end ? line + 'h0' : line} fill="none" stroke="currentColor" vectorEffect="non-scaling-stroke" />
      </g>)
      line = ''
    }
  }
  if (!paths.length) return null
  const a11y = label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true }
  return <svg className={secondary ? 'trace secondary' : 'trace'} viewBox="0 0 1000 1000" preserveAspectRatio="none" {...a11y}>
    <defs>
      <linearGradient id={id} x2="0" y2="1">
        <stop stopColor="currentColor" stopOpacity={large ? .42 : .27} />
        <stop offset="1" stopColor="currentColor" stopOpacity=".035" />
      </linearGradient>
    </defs>
    {paths}
  </svg>
}

function CpuChart({ values, time }) {
  const peak = Math.max(...values)
  const max = Math.min(100, Math.max(20, Math.ceil(peak / 20) * 20))
  const last = values.at(-1)
  return <div className="chart">
    <div className="scale">{[1, .75, .5, .25, 0].map(tick => <span key={tick}>{max * tick}%</span>)}</div>
    <div className="plot">
      <Trace label={`CPU history, peak ${peak}%`} values={values} max={max} large />
      {Number.isFinite(last) && <i style={{ bottom: `${Math.min(100, last / max * 100)}%` }} />}
    </div>
    <div className="axis">
      {[0, .25, .5, .75, 1].map(tick => {
        const index = Math.round(tick * (time.length - 1))
        const age = Math.round((time.at(-1) - time[index]) / 1000)
        return <span key={tick}>{tick === 1 ? 'Now' : time.length >= 5 || (!tick && age) ? `${age}s ago` : ''}</span>
      })}
    </div>
  </div>
}

// btop-style bar: the colour runs green to red along the whole track, and the fill
// uncovers it up to the current load.
function CoreBar({ value }) {
  const hidden = 100 - Math.max(0, Math.min(100, value))
  return <span className="core-bar" aria-hidden="true"><i style={{ clipPath: `inset(0 ${hidden}% 0 0)` }} /></span>
}

function Processor({ specs, usage, live, history }) {
  const cores = live?.cores ?? []
  const { cpu, temperature } = use(ThresholdsContext)
  return <section className={`panel processor cpu ${cores.length ? '' : 'single'}`}>
    <div className="total">
      <div className="heading">
        <h3><Cpu />CPU</h3>
        <span>{specs.cpu} {specs.cores && <b>{specs.cores}</b>}</span>
      </div>
      <div className="reading">
        <strong className={level(usage.cpu, cpu)}>{reading(usage.cpu)}</strong>
        {Number.isFinite(usage.temperature) && <span className={`temperature ${level(usage.temperature, temperature)}`}><Thermometer size={16} />{reading(usage.temperature, '°C')}</span>}
        {!!live?.load?.length && <div className="load">
          <span>Load avg</span>
          {live.load.map((value, i) => <b key={i} title={`${[1, 5, 15][i]} minute average`}>{value.toFixed(2)}</b>)}
        </div>}
      </div>
      {history?.cpu.some(Number.isFinite)
        ? <CpuChart values={history.cpu} time={history.times} />
        : <Meter value={usage.cpu} />}
    </div>
    {!!cores.length && <div className="cores">
      <div className="heading"><h3><Activity />Per-core usage</h3><span>{cores.length} logical CPUs</span></div>
      <div className={`core-grid ${cores.length > 8 ? 'wide' : ''}`}>
        {cores.map((value, i) => <div key={i} className="core" role="meter" aria-label={`Core ${i}`}
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={value}>
          <span>C{i}</span>
          <CoreBar value={value} />
          <b className={level(value, cpu)}>{reading(value)}</b>
        </div>)}
      </div>
    </div>}
  </section>
}

function Resource({ gpu = false, specs, usage, live, history }) {
  const key = gpu ? 'gpu' : 'memory'
  const name = gpu ? 'GPU' : 'Memory'
  const sub = gpu ? usage.gpu_vram : live?.swap
  const detail = gpu ? specs.gpu : specs.memory && `${specs.memory} installed`
  const threshold = use(ThresholdsContext)[key]
  const bytes = !gpu && Number.isFinite(live?.memory_used) && Number.isFinite(live?.memory_total)
  return <section className={`panel resource ${key}`}>
    <div className="heading"><h3>{gpu ? <Gauge /> : <MemoryStick />}{name}</h3><span>{detail}</span></div>
    <div className="reading">
      <strong className={level(usage[key], threshold)}>{reading(usage[key])}</strong>
      {bytes && <span>{formatBytes(live.memory_used)} / {formatBytes(live.memory_total)}</span>}
      {Number.isFinite(usage[key]) && <Trace values={history?.[key]} label={`${name} history`} />}
    </div>
    <Meter value={usage[key]} />
    {(gpu || live) && <div className="secondary">
      <span>{gpu ? 'VRAM' : 'Swap'}</span>
      {gpu && specs.vram && <span>{specs.vram}</span>}
      <Meter value={sub} /><b>{reading(sub)}</b>
    </div>}
  </section>
}

function Throughput({ disk = false, usage, live, history }) {
  const keys = disk ? ['disk_read', 'disk_write'] : ['net_rx', 'net_tx']
  const names = disk ? ['Read', 'Write'] : ['Receive', 'Send']
  const available = history && keys.some(key => history[key].some(Number.isFinite))
  const peak = available ? Math.max(0, ...history[keys[0]], ...history[keys[1]]) : null
  return <section className={`panel throughput ${disk ? 'disk' : 'network'}`}>
    <div className="heading">
      <h3>{disk ? <HardDrive /> : <EthernetPort />}{disk ? 'Disk I/O' : 'Network'}</h3>
      {available && <span>Peak {formatRate(peak)}</span>}
    </div>
    <div className="rates">{keys.map((key, i) => <span key={key}>
      {i ? <ArrowUp /> : <ArrowDown />}{names[i]}
      <b>{Number.isFinite(live?.[key]) ? formatRate(live[key]) : usage[key + '_rate'] || 'N/A'}</b>
    </span>)}</div>
    {available && <div className="plot">{keys.map((key, i) =>
      <Trace key={key} label={names[i] + ' history'} values={history[key]} max={peak || 1} secondary={i === 1} />)}</div>}
  </section>
}

function Processes({ processes }) {
  const [sort, setSort] = useState({ key: 'cpu', ascending: false })
  const rows = sortProcesses(processes, sort.key, sort.ascending)
  return <section className="panel processes">
    <div className="heading"><h3><ListOrdered />Processes</h3><span>Top by CPU</span></div>
    <div className="process-scroll">
    <table aria-label="Top processes">
      <thead><tr><th>PID</th><th>Process</th>{['cpu', 'memory'].map(key => {
        const active = sort.key === key
        const Icon = !active ? ArrowDownUp : sort.ascending ? ArrowUp : ArrowDown
        return <th key={key} aria-sort={active ? sort.ascending ? 'ascending' : 'descending' : undefined}>
          <button type="button" onClick={() => setSort({ key, ascending: active && !sort.ascending })}>
            {key === 'cpu' ? 'CPU' : 'Mem'}<Icon size={13} />
          </button>
        </th>
      })}</tr></thead>
      <tbody>
        {!rows.length && <tr><td colSpan={4} className="idle">No process used CPU this second</td></tr>}
        {rows.map(proc => <tr key={proc.pid}>
          <td>{proc.pid}</td><td title={proc.name}>{proc.name}</td>
          <td className="cpu"><span><Meter value={proc.cpu} />{proc.cpu.toFixed(1)}%</span></td>
          <td className="memory"><span>{Number.isFinite(proc.memory) ? `${proc.memory.toFixed(1)}%` : '—'}</span></td>
        </tr>)}
      </tbody>
    </table>
    </div>
  </section>
}

export function Metrics({ device, usage, live, history }) {
  const props = { specs: device.specs ?? {}, usage, live, history }
  const processes = live?.processes
  const gpu = Number.isFinite(usage.gpu) || Number.isFinite(usage.gpu_vram) || device.specs?.vram
  return <>
    <Processor {...props} />
    <div className={`resources ${processes ? 'with-table' : ''}`}>
      <div className="stack capacity">
        <Resource {...props} />
        {gpu ? <Resource gpu {...props} /> : <div className="panel absent"><Gauge size={16} />GPU <span>{device.specs?.gpu || 'N/A'}</span></div>}
      </div>
      <div className="stack">
        <Throughput {...props} />
        <Throughput disk {...props} />
      </div>
      {processes && <Processes processes={processes} />}
    </div>
  </>
}
