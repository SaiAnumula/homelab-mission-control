import { memo } from 'react'
import { Box, Cog, HardDrive, Layers } from 'lucide-react'
import { driveUsageStatus } from '../polling.js'
import { hasErrors } from './focus.js'
import { Meter, reading } from './metrics.jsx'

function Drive({ drive }) {
  const pressure = driveUsageStatus(drive)
  const warning = pressure === 'warning' || pressure === 'critical'
  const health = ['healthy', 'warning', 'failing'].includes(drive.health) ? drive.health : 'N/A'
  return <div className="drive row">
    <div>
      <b>{drive.model || drive.name || 'Drive'}</b>
      <small>{drive.device} {drive.mount || 'Not mounted'}</small>
    </div>
    <span>{drive.capacity || '—'}</span>
    <span className={`usage ${pressure ?? ''}`} tabIndex={warning ? 0 : undefined}
      title={warning ? `Disk pressure reached the ${pressure} threshold` : undefined}>
      <Meter value={drive.usage} />{reading(drive.usage)} {warning && pressure}
    </span>
    <span className={health}>SMART {health}</span>
  </div>
}

function Btrfs({ mounts }) {
  return <section className="panel">
    <div className="heading"><h3><Layers />Btrfs</h3></div>
    {mounts.map(mount => {
      const errors = hasErrors(mount)
      const counts = Object.entries(mount.errors ?? {}).filter(([, value]) => value > 0)
      const total = mount.total_errors ?? counts.reduce((sum, [, value]) => sum + value, 0)
      return <div key={mount.mount} className="filesystem row">
        <div><b>{mount.mount}</b>
          {errors && <small>{Number.isFinite(Date.parse(mount.last_error_at))
            ? `Last detected ${new Date(mount.last_error_at).toLocaleString()}`
            : 'No matching error in current logs'}</small>}
        </div>
        {errors ? <div className="danger">{total} {total === 1 ? 'error' : 'errors'}
          <small>{counts.map(([name, value]) => `${name} ${value}`).join(', ')}</small>
        </div> : <span>{mount.status === 'ok' ? 'No errors' : 'Stats unavailable'}</span>}
      </div>
    })}
  </section>
}

function Workloads({ items, docker = false, error = '' }) {
  const active = docker ? 'running' : 'active'
  return <section className="panel">
    <div className="heading">
      <h3>{docker ? <Box /> : <Cog />}{docker ? 'Containers' : 'Services'}</h3>
      {!error && <span>{items.filter(item => item.state === active).length} / {items.length} {active}</span>}
    </div>
    {error && <p className="danger">Docker check failed. {error}</p>}
    {!!items.length && <div className="rows">{items.map(item => {
      const running = item.state === active
      const check = ['healthy', 'unhealthy', 'starting'].includes(item.health) ? item.health : 'NO CHECK'
      const state = docker && running ? check : item.state
      return <div className="workload row" key={item.id || item.name}>
        <b>{item.name}</b>
        <span>{docker ? item.status || item.state : item.detail}</span>
        <span className={running ? docker ? check === 'NO CHECK' ? undefined : check : 'healthy' : 'danger'}>{state.toUpperCase()}</span>
      </div>
    })}</div>}
  </section>
}

function HostInventory({ device }) {
  const drives = device.drives ?? []
  const primary = drives.find(d => d.primary) ?? drives[0]
  const disk = device.usage?.disk ?? primary?.usage
  const failed = device.docker_status === 'error'
  const workloads = failed || device.containers?.length || device.services?.length
  return <div className={`inventory ${workloads ? '' : 'single'}`}>
    <div className="stack">
      <section className="panel">
        <div className="heading">
          <h3><HardDrive />Storage</h3>
          {Number.isFinite(disk) && <span>Root <b>{reading(disk)} used</b></span>}
        </div>
        {primary ? <>
          <Drive drive={primary} />
          {drives.filter(d => d !== primary).map((drive, i) => <Drive drive={drive} key={drive.device || i} />)}
        </> : <div className="row">{device.specs?.disk || 'No drive data'}<Meter value={disk} /></div>}
      </section>
      {!!device.btrfs?.length && <Btrfs mounts={device.btrfs} />}
    </div>
    {!!workloads && <div className="stack workloads">
      {(failed || !!device.containers?.length) && <Workloads docker items={device.containers ?? []}
        error={failed ? device.error || 'Container status unavailable.' : ''} />}
      {!!device.services?.length && <Workloads items={device.services} />}
    </div>}
  </div>
}

export const Inventory = memo(HostInventory)
