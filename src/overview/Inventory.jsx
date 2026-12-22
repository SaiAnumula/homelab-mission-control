import { memo } from 'react'
import { Box, ChevronDown, Cpu, Database, HardDrive, Settings2 } from 'lucide-react'
import { deviceProblems, primaryDisk } from '../polling.js'

function Panel({ Icon, title, summary, alert = false, children }) {
  return <details className="panel">
    <summary>
      <Icon size={16}/><strong>{title}</strong>
      <span className={alert ? 'warn' : ''}>{summary}</span><ChevronDown size={15}/>
    </summary>
    <div className="items">{children}</div>
  </details>
}

function Drive({ drive }) {
  const pressure = drive.usage_status
  const warning = pressure === 'critical' || pressure === 'warning'
  const health = ['healthy', 'warning', 'failing'].includes(drive.health) ? drive.health.toUpperCase() : 'N/A'
  return <div className="drive">
    <div><strong>{drive.model || drive.name || 'Storage device'}</strong><code>{drive.capacity}</code></div>
    <div><span>{drive.mount || 'Not mounted'} {drive.device}</span>
      <span className={drive.health}>SMART {health}</span>
    </div>
    <div>
      <span className={pressure} tabIndex={warning ? 0 : undefined}
        title={warning ? `Above the ${pressure} disk pressure threshold` : undefined}>
        {Number.isFinite(drive.usage) ? `${drive.usage}% used` : 'Usage unavailable'}
        {warning && ` · ${pressure}`}
      </span>
      {Number.isFinite(drive.usage) && <progress className={pressure} max="100" value={drive.usage} aria-label={`Disk usage for ${drive.device}`}/>}
    </div>
  </div>
}

function Btrfs({ mounts }) {
  const notable = mounts.filter(mount => mount.status !== 'ok')
  if (!notable.length) return null
  const errors = notable.filter(mount => mount.status === 'errors')
  const total = errors.reduce((sum, mount) => sum + (mount.total_errors ?? 0), 0)
  return <Panel Icon={Database} title="Btrfs" alert={!!errors.length}
    summary={total ? `${total} device ${total === 1 ? 'error' : 'errors'}` : errors.length ? 'Device errors' : 'Stats unavailable'}>
    {notable.map(mount => {
      const detected = Date.parse(mount.last_error_at)
      return <div key={mount.mount}>
        <strong>{mount.mount}</strong>
        {mount.status === 'errors' ? <>
          <div className="failing">{Object.entries(mount.errors || {}).filter(([, value]) => value > 0)
            .map(([key, value]) => `${key.replace(/_errs$/, '')} ${value}`).join(' · ') || 'Device errors'}</div>
          <span title={Number.isFinite(detected) ? undefined : 'No matching kernel error in current logs (cumulative counter)'}>
            Last detected {Number.isFinite(detected) ? new Date(detected).toLocaleString() : 'before current logs'}
          </span>
        </> : <div>Device stats unavailable</div>}
      </div>
    })}
  </Panel>
}

function DeviceInventory({ device }) {
  const specs = device.specs ?? {}
  const drives = device.drives ?? []
  const containers = device.containers ?? []
  const services = device.services ?? []
  const { usage: disk, label: diskLabel } = primaryDisk(device)
  const problems = deviceProblems(device)
  const pressure = problems.drives.length > 0
  const dockerError = device.docker_status === 'error'
  const running = containers.filter(item => item.state === 'running').length
  const healthAlerts = containers.filter(item => ['unhealthy', 'starting'].includes(item.health)).length
  const active = services.filter(item => item.state === 'active').length
  return <div className="inventory">
    <Panel Icon={Cpu} title="Hardware" summary={specs.cpu || 'Unavailable'}>
      <dl>
        <dt>Processor</dt><dd>{specs.cpu || '—'} {specs.cores}</dd>
        <dt>Memory</dt><dd>{specs.memory || '—'}</dd>
        <dt>Graphics</dt><dd>{specs.gpu || '—'}</dd>
        {specs.vram && <><dt>VRAM</dt><dd>{specs.vram}</dd></>}
      </dl>
    </Panel>
    <Panel Icon={HardDrive} title="Drives" alert={pressure} summary={<>
      {pressure ? 'Check drives' : drives.length || specs.disk || 'Unavailable'}
      {Number.isFinite(disk) && <> · {diskLabel} {disk}% <progress max="100" value={disk} aria-label={`Usage of ${diskLabel}`}/></>}
    </>}>
      {drives.length ? drives.map(drive => <Drive key={drive.device || drive.name} drive={drive}/>) : <span>{specs.disk || 'No drive details reported'}</span>}
    </Panel>
    <Btrfs mounts={device.btrfs ?? []}/>
    {(containers.length > 0 || dockerError) && <Panel Icon={Box} title="Containers"
      alert={dockerError || problems.containers.length > 0}
      summary={dockerError ? 'Docker check failed' : healthAlerts ? `${healthAlerts} health ${healthAlerts === 1 ? 'alert' : 'alerts'}` : `${running}/${containers.length} running`}>
      {dockerError && <div className="failing">{device.error || 'Docker status check failed'}</div>}
      {containers.map(item => {
        const running = item.state === 'running'
        const health = running ? item.health : 'stopped'
        const label = running
          ? (['healthy', 'unhealthy', 'starting'].includes(item.health) ? item.health.toUpperCase() : 'NO CHECK')
          : (item.state || 'stopped').toUpperCase()
        return <div className="state" key={item.name}>
          <strong>{item.name}</strong><span className={health}>{label}</span>
          <span>{item.status || item.state}</span>
        </div>
      })}
    </Panel>}
    {services.length > 0 && <Panel Icon={Settings2} title="Services" alert={problems.services.length > 0} summary={`${active}/${services.length} active`}>
      {services.map(item => <div className="state" key={item.id || item.name}>
        <strong>{item.name}</strong><span className={item.state === 'active' ? 'healthy' : 'failing'}>{item.state.toUpperCase()}</span>
        <span>{item.detail}</span>
      </div>)}
    </Panel>}
  </div>
}

export const Inventory = memo(DeviceInventory)
