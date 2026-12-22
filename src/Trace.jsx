import { useId, useState } from 'react'
import { HISTORY_LENGTH, LIVE_INTERVAL_MS } from './live.js'

const TRACE_LIMIT = HISTORY_LENGTH - 1
const SCROLL_DURATION = 3 * LIVE_INTERVAL_MS
export const TRACE_SPAN_SECONDS = (TRACE_LIMIT - 1) * LIVE_INTERVAL_MS / 1000

/** @param {{ values?: Array<number | null>, times?: number[], max?: number, label?: string, large?: boolean, secondary?: boolean, overview?: boolean, latest?: boolean, limit?: number }} props */
export function Trace({ values = [], times, max = 100, label, large = false, secondary = false,
  overview = false, latest = false, limit = TRACE_LIMIT }) {
  const id = useId()
  const [scale, setScale] = useState({ max, from: 1, revision: 0 })
  if (scale.max !== max) {
    // Restore the previous plotted height before easing into the new range.
    setScale({ max, from: Math.max(.25, Math.min(4, max / scale.max)), revision: scale.revision + 1 })
  }
  const scaleClass = scale.from !== 1 ? 'mc-trace-scale' : undefined
  const scaleStyle = /** @type {import('react').CSSProperties} */ ({ '--mc-trace-scale-start': scale.from })
  const span = (limit - 1) * LIVE_INTERVAL_MS
  const velocity = 1000 / span
  const tick = times?.at(-1) ?? 0
  const previousTick = times?.at(-2)
  const scroll = values.length > 1 && previousTick != null && tick > previousTick
    && tick - previousTick <= SCROLL_DURATION
  const sampleTimes = times?.slice(-values.length) ?? []
  const last = values.at(-1)
  const height = value => 1000 * (1 - Math.max(0, Math.min(1, value / max)))
  const delayStart = tick - LIVE_INTERVAL_MS
  const before = latest ? sampleTimes.findIndex(time => time > delayStart) - 1 : -1
  const first = Math.max(0, sampleTimes.findIndex(time => time >= delayStart - span) - 1)
  const beforeValue = values[before]
  const afterValue = values[before + 1]
  let dotStart = null, dotLag = 0
  if (before >= 0 && beforeValue != null && Number.isFinite(beforeValue)) {
    if (before === values.length - 2) {
      // The dot rode the previous sample left while this one was late. Resume from
      // there and catch up along the straight segment instead of jumping to the edge.
      dotStart = height(beforeValue)
      dotLag = (sampleTimes[before] - delayStart) * velocity
    } else if (sampleTimes[before] === delayStart) dotStart = height(beforeValue)
    else if (afterValue != null && Number.isFinite(afterValue)) {
      const portion = (delayStart - sampleTimes[before]) / (sampleTimes[before + 1] - sampleTimes[before])
      dotStart = height(beforeValue) + portion * (height(afterValue) - height(beforeValue))
    }
  }
  const dotMotion = scroll ? dotStart == null ? ' arriving' : ' tracking' : ''
  let line = '', area = '', start = 0, previousY = null, previousX = 0

  for (let index = first; index < values.length; index++) {
    const value = values[index]
    if (value == null || !Number.isFinite(value)) {
      previousY = null
      continue
    }
    const time = sampleTimes[index] ?? (tick - (values.length - 1 - index) * LIVE_INTERVAL_MS)
    const x = 1000 - (tick - time) * velocity
    const controlX = (previousX + x) / 2
    const y = height(value)
    if (previousY === null) start = x
    // Segments crossed by the dot stay straight during the glide.
    const segment = previousY === null ? `M${x} ${y}`
      : overview && (!latest || time <= delayStart) ? `C${controlX} ${previousY} ${controlX} ${y} ${x} ${y}` : `L${x} ${y}`
    area += segment
    line += segment
    if (!Number.isFinite(values[index + 1])) {
      area += `V1000H${start}Z`
      if (x === start) line += 'h0'
    }
    previousX = x
    previousY = y
  }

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
          style={/** @type {import('react').CSSProperties} */ ({
            '--mc-trace-scroll-start': `${LIVE_INTERVAL_MS * velocity}px`,
            '--mc-trace-scroll-end': `${(LIVE_INTERVAL_MS - SCROLL_DURATION) * velocity}px`,
            '--mc-trace-scroll-duration': `${SCROLL_DURATION}ms`,
          })}>
          <path d={area} fill={`url(#${id})`} />
          <path d={line} fill="none" stroke="currentColor" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
        </g>
      </g>
      {latest && last != null && Number.isFinite(last) && <path key={tick} className={`mc-trace-dot${dotMotion}`}
        d={`M1000 ${height(last)}h0`} stroke="currentColor" vectorEffect="non-scaling-stroke"
        style={/** @type {import('react').CSSProperties} */ ({
          '--mc-trace-dot-start-x': `${dotLag}px`,
          '--mc-trace-dot-start-y': `${(dotStart ?? height(last)) - height(last)}px`,
          '--mc-trace-dot-end-x': `${(LIVE_INTERVAL_MS - SCROLL_DURATION) * velocity}px`,
          '--mc-trace-drift-duration': `${SCROLL_DURATION - LIVE_INTERVAL_MS}ms`,
          '--mc-trace-interval': `${LIVE_INTERVAL_MS}ms`,
        })} />}
    </g>
  </svg>
}
