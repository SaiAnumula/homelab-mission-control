import { useId, useState } from 'react'
import { HISTORY_LENGTH, LIVE_INTERVAL_MS } from './live.js'

/** @param {{ values?: Array<number | null>, times?: number[], max?: number, label?: string, large?: boolean, secondary?: boolean, overview?: boolean, latest?: boolean, limit?: number }} props */
export function Trace({ values = [], times, max = 100, label, large = false, secondary = false,
  overview = false, latest = false, limit = HISTORY_LENGTH - 1 }) {
  const id = useId()
  const [scale, setScale] = useState({ max, from: 1, revision: 0 })
  if (scale.max !== max) {
    // Restore the previous plotted height before easing into the new range.
    setScale({ max, from: Math.max(.25, Math.min(4, max / scale.max)), revision: scale.revision + 1 })
  }
  const scaleClass = scale.from !== 1 ? 'mc-trace-scale' : undefined
  const scaleStyle = /** @type {import('react').CSSProperties} */ ({ '--mc-trace-scale-start': scale.from })
  const end = Math.max(1, Math.min(limit, values.length) - 1)
  const hasPrevious = values.length > limit
  const tick = times?.at(-1)
  const previousTick = times?.at(-2)
  const scroll = values.length > 1 && tick != null && previousTick != null
    && tick - previousTick <= 3 * LIVE_INTERVAL_MS
  const last = values.at(-1)
  const previous = values.at(-2)
  const connected = previous != null && Number.isFinite(previous)
  const dotMotion = scroll ? connected ? ' tracking' : ' arriving' : ''
  const height = value => 1000 * (1 - Math.max(0, Math.min(1, value / max)))
  let line = '', area = '', start = 0, previousY = null

  values.slice(-limit - 1).forEach((value, index, samples) => {
    if (value == null || !Number.isFinite(value)) {
      previousY = null
      return
    }
    const slot = index - Number(hasPrevious) + Number(values.length === 1)
    const x = 1000 * (slot / end)
    const controlX = x - 500 / end
    const y = height(value)
    if (previousY === null) start = x
    // The last segment is straight so its crossing of the right edge tracks the dot.
    const segment = previousY === null ? `M${x} ${y}`
      : overview && (!latest || slot !== end) ? `C${controlX} ${previousY} ${controlX} ${y} ${x} ${y}` : `L${x} ${y}`
    area += segment
    line += segment
    if (!Number.isFinite(samples[index + 1])) {
      area += `V1000H${start}Z`
      if (x === start) line += 'h0'
    }
    previousY = y
  })

  if (!line) return null
  const a11y = label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true }
  return <svg className={secondary ? 'trace secondary' : 'trace'} viewBox="0 0 1000 1000" preserveAspectRatio="none" {...a11y}>
    <defs>
      <linearGradient id={id} x2="0" y2="1">
        <stop stopColor="currentColor" stopOpacity={overview ? .32 : large ? .42 : .27} />
        <stop offset="1" stopColor="currentColor" stopOpacity={overview ? .03 : .035} />
      </linearGradient>
      <clipPath id={`${id}-clip`}><rect y="-1000" width="1000" height="3000" /></clipPath>
    </defs>
    <g key={scale.revision} className={scaleClass} style={scaleStyle}>
      <g clipPath={`url(#${id}-clip)`}>
        <g key={tick} className={scroll ? 'mc-trace-scroll' : undefined}
          style={/** @type {import('react').CSSProperties} */ ({ '--mc-trace-step': `${100 / end}%`, '--mc-trace-interval': `${LIVE_INTERVAL_MS}ms` })}>
          <path d={area} fill={`url(#${id})`} />
          <path d={line} fill="none" stroke="currentColor" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        </g>
      </g>
      {latest && last != null && Number.isFinite(last) && <path key={tick} className={`mc-trace-dot${dotMotion}`}
        d={`M1000 ${height(last)}h0`} stroke="currentColor" vectorEffect="non-scaling-stroke"
        style={/** @type {import('react').CSSProperties} */ ({
          '--mc-trace-dot-start': `${(height(previous ?? last) - height(last)) / 10}%`,
          '--mc-trace-interval': `${LIVE_INTERVAL_MS}ms`,
        })} />}
    </g>
  </svg>
}
