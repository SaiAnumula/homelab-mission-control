import { createDeviceMonitor, createCachedCollector, createLiveMonitor, fetchTelemetry, MAX_HEALTH_BYTES, validateDevices, dockerCliInstalled, collectDockerContainers } from './telemetry.js'
import express from 'express'
import si from 'systeminformation'
import fs from 'node:fs/promises'
import nodeOs from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const app = express()
const root = path.dirname(fileURLToPath(import.meta.url))
const host = process.env.MISSION_CONTROL_HOST || process.env.HOST || '0.0.0.0'
const port = Number(process.env.PORT || 4242)
const devicesPath = path.resolve(process.env.MISSION_CONTROL_DEVICES || path.join(root, 'devices.json'))

function formatRate(bytesPerSec) {
  if (!Number.isFinite(bytesPerSec) || bytesPerSec <= 0) return '0 B/s'
  if (bytesPerSec >= 1e9) return `${(bytesPerSec / 1e9).toFixed(1)} GB/s`
  if (bytesPerSec >= 1e6) return `${(bytesPerSec / 1e6).toFixed(1)} MB/s`
  if (bytesPerSec >= 1e3) return `${(bytesPerSec / 1e3).toFixed(0)} KB/s`
  return `${Math.round(bytesPerSec)} B/s`
}

async function linuxGpuUsage() {
  if (process.platform !== 'linux') return null
  try {
    const entries = await fs.readdir('/sys/class/drm')
    for (const entry of entries.filter((name) => /^card\d+$/.test(name))) {
      try {
        const raw = await fs.readFile(`/sys/class/drm/${entry}/device/gpu_busy_percent`, 'utf8')
        const value = Number(raw.trim())
        if (Number.isFinite(value)) return Math.round(value)
      } catch (err) {
        if (err.code === 'EBUSY') return 0
      }
    }
  } catch { /* sysfs is unavailable (for example, inside some containers). */ }
  return null
}

async function localStats() {
  const [cpu, load, mem, disks, os, time, graphics, dockerInstalled, temp, net, fsStats] = await Promise.all([
    si.cpu(), si.currentLoad(), si.mem(), si.fsSize(), si.osInfo(), Promise.resolve(si.time()),
    si.graphics().catch(() => ({ controllers: [] })),
    dockerCliInstalled(),
    si.cpuTemperature().catch(() => ({ main: 0, max: 0 })),
    si.networkStats().catch(() => /** @type {import('systeminformation').Systeminformation.NetworkStatsData[]} */ ([])),
    si.fsStats().catch(() => ({ rx_sec: 0, wx_sec: 0 })),
  ])
  // A missing Docker CLI is a supported configuration; only an installed
  // Docker whose daemon cannot be read is a collector failure, and the
  // bounded probe keeps that failure visible instead of an empty list.
  let containers = [], dockerStatus = 'absent', dockerError = null
  if (dockerInstalled) {
    dockerStatus = 'ok'
    try {
      containers = await collectDockerContainers()
    } catch (error) {
      dockerStatus = 'error'
      dockerError = error.message
    }
  }
  const disk = disks.find((item) => item.mount === '/') || disks[0]
  const gpu = graphics.controllers?.[0]
  const gpuLoad = Number.isFinite(gpu?.utilizationGpu) ? Math.round(gpu?.utilizationGpu || 0) : await linuxGpuUsage()
  const vramMb = gpu?.vram || gpu?.memoryTotal
  const vramLabel = vramMb ? `${(vramMb / 1024).toFixed(0)} GB` : null
  const activeNet = net.find((item) => !item.iface?.startsWith('lo')) || net[0]
  const drives = disks
    .filter((d) => d.size > 0 && !d.mount?.startsWith('/dev') && !d.fs?.startsWith('efivarfs'))
    .map((d) => ({
      name: path.basename(d.fs || d.mount),
      device: d.fs,
      model: '',
      capacity: d.size >= 1e12 ? `${(d.size / 1e12).toFixed(1)} TB` : `${(d.size / 1e9).toFixed(0)} GB`,
      size_bytes: d.size,
      mount: d.mount,
      used_bytes: d.used,
      usage: Math.round(d.use || 0),
      health: 'unavailable',
      primary: d.mount === '/',
    }))

  return {
    online: true,
    os: `${os.distro} ${os.release}`,
    uptime: time.uptime,
    specs: {
      cpu: `${cpu.manufacturer} ${cpu.brand}`.trim(),
      cores: `${cpu.physicalCores}C / ${cpu.cores}T`,
      memory: `${(mem.total / 1073741824).toFixed(0)} GB`,
      disk: disk ? `${(disk.size / 1073741824).toFixed(0)} GB` : '—',
      gpu: gpu?.model || 'Integrated / unavailable',
      vram: vramLabel,
    },
    usage: {
      cpu: Math.round(load.currentLoad || 0),
      memory: Math.round(((mem.total - (mem.available || mem.free || 0)) / mem.total) * 100),
      disk: Math.round(disk?.use || 0),
      gpu: gpuLoad,
      gpu_vram: null,
      temperature: Math.round(temp.main || temp.max || 0) || null,
      net_rx_rate: formatRate(activeNet?.rx_sec),
      net_tx_rate: formatRate(activeNet?.tx_sec),
      disk_read_rate: formatRate(fsStats?.rx_sec),
      disk_write_rate: formatRate(fsStats?.wx_sec),
    },
    drives,
    containers,
    docker_status: dockerStatus,
    ...(dockerError ? { error: dockerError } : {}),
    services: [],
  }
}

async function localLive() {
  const [load, mem, temp, net, fsStats, gpu, processes] = await Promise.all([
    si.currentLoad(), si.mem(),
    si.cpuTemperature().catch(() => ({ main: 0, max: 0 })),
    si.networkStats().catch(() => /** @type {import('systeminformation').Systeminformation.NetworkStatsData[]} */ ([])),
    si.fsStats().catch(() => ({ rx_sec: 0, wx_sec: 0 })),
    linuxGpuUsage(),
    si.processes().catch(() => null),
  ])
  const used = mem.total - (mem.available || mem.free || 0)
  const activeNet = net.find((item) => !item.iface?.startsWith('lo')) || net[0]
  const rate = value => Number.isFinite(value) && value > 0 ? Math.round(value) : 0
  const cores = load.cpus?.length || 1
  return {
    online: true,
    collectedAt: new Date().toISOString(),
    cpu: Math.round(load.currentLoad || 0),
    cores: (load.cpus || []).map(core => Math.round(core.load || 0)),
    load: nodeOs.loadavg(),
    memory: mem.total ? Math.round(100 * used / mem.total) : null,
    memory_used: used,
    memory_total: mem.total || null,
    swap: mem.swaptotal ? Math.round(100 * mem.swapused / mem.swaptotal) : null,
    gpu,
    gpu_vram: null,
    temperature: Math.round(temp.main || temp.max || 0) || null,
    net_rx: rate(activeNet?.rx_sec),
    net_tx: rate(activeNet?.tx_sec),
    disk_read: rate(fsStats?.rx_sec),
    disk_write: rate(fsStats?.wx_sec),
    // systeminformation reports per-core percentages; the agent reports share of the whole machine.
    processes: (processes?.list || [])
      .filter(item => item.cpu > 0)
      .sort((a, b) => b.cpu - a.cpu)
      .slice(0, 8)
      .map(item => ({ pid: item.pid, name: String(item.name).slice(0, 64), cpu: Math.round(10 * item.cpu / cores) / 10, memory: Math.round(10 * item.mem) / 10 })),
  }
}

function demoLive(device, index) {
  const server = device.type === 'server'
  const t = Date.now() / 1000
  const wave = (period, phase, low, high) => low + (high - low) * (0.5 + 0.5 * Math.sin(t / period + phase + index))
  const cores = Array.from({ length: server ? 12 : 16 }, (_, core) => Math.round(Math.max(0, Math.min(100, wave(3 + core % 5, core, 2, server ? 45 : 80) + (Math.random() - 0.5) * 12))))
  const cpu = Math.round(cores.reduce((sum, value) => sum + value, 0) / cores.length)
  return {
    online: true,
    collectedAt: new Date().toISOString(),
    cpu,
    cores,
    load: [cpu / 8, cpu / 10, cpu / 12].map(value => Math.round(value * 100) / 100),
    memory: Math.round(wave(40, 0, 40, 48)),
    memory_used: Math.round(wave(40, 0, 0.4, 0.48) * (server ? 32 : 16) * 2 ** 30),
    memory_total: (server ? 32 : 16) * 2 ** 30,
    swap: server ? 3 : 0,
    gpu: server ? null : Math.round(wave(5, 1, 5, 60)),
    gpu_vram: server ? null : 15,
    temperature: Math.round(wave(20, 2, 42, 58)),
    net_rx: Math.round(wave(4, 0, 2e5, server ? 6e6 : 1e6)),
    net_tx: Math.round(wave(6, 1, 5e4, server ? 2e6 : 2e5)),
    disk_read: Math.round(wave(7, 0, 0, 2e7)),
    disk_write: Math.round(wave(9, 2, 0, 3e7)),
    processes: [
      { pid: 1201, name: server ? 'jellyfin' : 'firefox', cpu: Math.round(wave(3, 0, 1, 20) * 10) / 10, memory: 6.2 },
      { pid: 884, name: server ? 'immich-server' : 'code', cpu: Math.round(wave(5, 1, 0.5, 9) * 10) / 10, memory: 4.1 },
      { pid: 312, name: 'dockerd', cpu: Math.round(wave(8, 2, 0.2, 3) * 10) / 10, memory: 1.3 },
    ].sort((a, b) => b.cpu - a.cpu),
  }
}

function demoStats(device, index) {
  const values = [[21, 44, 61], [34, 58, 47], [16, 37, 28]][index % 3]
  const server = device.type === 'server'
  const drives = [
    { name: 'nvme0n1', device: '/dev/nvme0n1', model: 'Samsung 980 Pro', capacity: server ? '2 TB' : '1 TB', size_bytes: server ? 2e12 : 1e12, mount: '/', used_bytes: null, usage: values[2], health: 'healthy', primary: true },
    ...(server ? [{ name: 'sda', device: '/dev/sda', model: 'Seagate IronWolf', capacity: '4 TB', size_bytes: 4e12, mount: '/mnt/storage', used_bytes: null, usage: 38, health: 'healthy', primary: false }] : [])
  ]
  return {
    online: true,
    demo: true,
    os: server ? 'Ubuntu Server 24.04' : 'Ubuntu 24.04 LTS',
    uptime: server ? 1450920 : 341880,
    specs: {
      cpu: server ? 'Intel Xeon E-2236' : 'Intel Core i7', cores: server ? '6C / 12T' : '8C / 16T',
      memory: server ? '32 GB' : '16 GB', disk: server ? '2 TB' : '1 TB', gpu: server ? 'Headless' : 'Intel Iris Xe',
      vram: server ? null : '1.2 / 8 GB',
    },
    usage: {
      cpu: values[0], memory: values[1], disk: values[2], gpu: server ? null : 23,
      gpu_vram: server ? null : 15,
      temperature: server ? 42 : 48,
      net_rx_rate: server ? '4.8 MB/s' : '850 KB/s',
      net_tx_rate: server ? '2.1 MB/s' : '120 KB/s',
      disk_read_rate: server ? '12 MB/s' : '0 B/s',
      disk_write_rate: server ? '34 MB/s' : '45 KB/s',
    },
    drives,
    containers: (device.containers || []).map((name, i) => ({
      name,
      state: 'running',
      status: `Up ${i ? '9 days' : '17 hours'} (healthy)`,
      health: 'healthy',
    })),
    services: [],
  }
}

async function getDevices() {
  return validateDevices(JSON.parse(await fs.readFile(devicesPath, 'utf8')))
}

const cachedLocalStats = createCachedCollector(localStats)
const deviceMonitor = createDeviceMonitor({
  load: getDevices,
  collect: async (device, index) => {
    if (device.endpoint === 'local') return cachedLocalStats()
    if (device.endpoint === 'demo') return demoStats(device, index)
    return fetchTelemetry(`${device.endpoint.replace(/\/$/, '')}/api/agent/stats`, {
      headers: device.token ? { Authorization: `Bearer ${device.token}` } : {},
    })
  },
  health: async device => {
    if (['local', 'demo'].includes(device.endpoint)) return null
    try {
      const payload = await fetchTelemetry(`${device.endpoint.replace(/\/$/, '')}/api/health`, {
        timeouts: [1000], maxBytes: MAX_HEALTH_BYTES,
        headers: device.token ? { Authorization: `Bearer ${device.token}` } : {},
      })
      return payload?.ok === true
    } catch { return false }
  },
})
deviceMonitor.start()
const cachedLocalLive = createCachedCollector(localLive, { ttl: 750 })
const liveMonitor = createLiveMonitor({
  collect: async (device, index) => {
    if (device.endpoint === 'local') return cachedLocalLive()
    if (device.endpoint === 'demo') return demoLive(device, index)
    return fetchTelemetry(`${device.endpoint.replace(/\/$/, '')}/api/agent/live`, {
      timeouts: [1500],
      headers: device.token ? { Authorization: `Bearer ${device.token}` } : {},
    })
  },
})

app.get('/api/health', (_req, res) => res.json({ ok: true }))
app.get('/api/devices', async (_req, res) => {
  try { res.json(deviceMonitor.get(await getDevices())) }
  catch { res.status(500).json({ error: 'Unable to load telemetry configuration' }) }
})

app.get('/api/live', async (_req, res) => {
  try { res.json(await liveMonitor.get(await getDevices())) }
  catch { res.status(500).json({ error: 'Unable to load telemetry configuration' }) }
})

app.get('/api/agent/live', async (_req, res) => {
  try { res.json(await cachedLocalLive()) } catch (error) { res.status(500).json({ error: error.message }) }
})
app.get('/api/agent/stats', async (_req, res) => {
  try { res.json(await cachedLocalStats()) } catch (error) { res.status(500).json({ error: error.message }) }
})
app.use('/api', (_req, res) => res.status(404).json({ error: 'Not found' }))

if (process.env.NODE_ENV === 'production') {
  app.use(express.static(path.join(root, 'dist')))
  app.get('/{*splat}', (_req, res) => res.sendFile(path.join(root, 'dist', 'index.html')))
}

const server = app.listen(port, host, () => console.log(`Mission Control API listening on http://${host}:${port}`))
server.on('error', (error) => {
  console.error(`Mission Control failed to start: ${error.message}`)
  process.exitCode = 1
})
