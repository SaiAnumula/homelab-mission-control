import { Laptop, Monitor, Server } from 'lucide-react'

export const icons = { pc: Monitor, server: Server, laptop: Laptop }

export const clock = new Intl.DateTimeFormat(undefined, { timeStyle: 'medium' })

export function formatUptime(seconds = 0) {
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  return days ? `${days}d ${hours}h` : `${hours}h ${Math.floor((seconds % 3600) / 60)}m`
}

/** A demo host's "Demo" badge already says what a label of "demo" would. */
export const showLabel = device => Boolean(device.label) && !(device.demo && device.label.toLowerCase() === 'demo')

/**
 * The message for a host whose readings are outdated or that reports an error,
 * or null. A Docker error is shown with the containers instead.
 *
 * @param {{ error?: string, docker_status?: string }} device
 * @param {string} status
 * @param {string} waiting message for a host that is stale without an error
 */
export function deviceNotice(device, status, waiting) {
  if (!['stale', 'down', 'offline'].includes(status) && !(device.error && device.docker_status !== 'error')) return null
  return device.error || (status === 'down' ? 'Host unreachable' : waiting)
}
