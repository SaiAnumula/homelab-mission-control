import { clock } from './device.js'

export function Timestamp({ iso }) {
  const time = Date.parse(iso)
  return Number.isFinite(time) ? <time dateTime={iso} title={new Date(time).toLocaleString()}>{clock.format(time)}</time> : <>Waiting</>
}

export function Availability({ availability }) {
  if (!availability) return null
  if (availability.percent == null) return <span>Not enough uptime data yet</span>
  return <span>{availability.percent}% up, 24h{availability.lastDownAt && <> · Last down <Timestamp iso={availability.lastDownAt}/></>}</span>
}
