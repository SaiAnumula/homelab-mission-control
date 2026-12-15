import { deviceProblems } from '../polling.js'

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

export function alertCount(device, status) {
  if (status === 'up' || status === 'offline') return 0
  if (status !== 'degraded') return 1
  const { drives, btrfs, containers, services } = deviceProblems(device)
  return Math.max(1, drives.length + btrfs.length + containers.length + services.length + Number(device.docker_status === 'error'))
}
