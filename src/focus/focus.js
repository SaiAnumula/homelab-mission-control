import { driveUsageStatus } from '../polling.js'

export function selectedIndex(devices, hash) {
  if (!hash || !devices.length) return 0
  try {
    const id = decodeURIComponent(hash.slice(1))
    return Math.max(0, devices.findIndex(device => device.id === id))
  } catch {
    return 0
  }
}

export function hostShortcut(key, index, count) {
  if (!count) return null
  if (key === 'ArrowRight') return (index + 1) % count
  if (key === 'ArrowLeft') return (index + count - 1) % count
  if (/^[1-9]$/.test(key) && Number(key) <= count) return Number(key) - 1
  return null
}

export function sortProcesses(processes, column, ascending) {
  return [...processes].sort((a, b) => {
    const left = a[column], right = b[column]
    if (left == null || right == null) return Number(left == null) - Number(right == null)
    return ascending ? left - right : right - left
  })
}

export function hasErrors(mount) {
  return mount.status === 'errors' || Object.values(mount.errors ?? {}).some(value => value > 0)
}

export function alertCount(device, status) {
  if (status === 'up') return 0
  if (status !== 'degraded') return 1
  const drives = (device.drives ?? []).filter(d => ['warning', 'failing'].includes(d.health)
    || ['warning', 'critical'].includes(driveUsageStatus(d)))
  const containers = (device.containers ?? []).filter(c => c.state !== 'running' || ['unhealthy', 'starting'].includes(c.health))
  const services = (device.services ?? []).filter(s => s.state !== 'active')
  return Math.max(1, drives.length + containers.length + services.length +
    (device.btrfs ?? []).filter(hasErrors).length + Number(device.docker_status === 'error'))
}
