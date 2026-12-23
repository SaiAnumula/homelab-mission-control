/**
 * @typedef {{
 *   device: string, kind: string, subject: string | null, severity: string, detail: string,
 *   state: 'ongoing' | 'ended' | 'unknown',
 *   start: string, end: string | null, lastSeenAt: string, goneAt: string | null,
 * }} Problem
 * @typedef {{ problems: Problem[], updatedAt: string, revision?: string }} ProblemReport
 * @typedef {ReturnType<typeof createCalendar>} Calendar
 */

const PREVIEW_LIMIT = 3
const DAY_MS = 86400000

const isTime = value => typeof value === 'string' && Number.isFinite(Date.parse(value))

/** @returns {ProblemReport} */
export function validateProblems(data) {
  if (!data || !isTime(data.updatedAt) || !Array.isArray(data.problems) || data.problems.some(problem =>
    !problem || !['device', 'kind', 'severity', 'detail'].every(key => typeof problem[key] === 'string')
    || (problem.subject !== null && typeof problem.subject !== 'string')
    || !['ongoing', 'ended', 'unknown'].includes(problem.state)
    || !isTime(problem.start) || !isTime(problem.lastSeenAt)
    || (problem.end !== null && !isTime(problem.end))
    || (problem.state === 'ended' && !isTime(problem.goneAt)))) throw new Error('Invalid problem history response')
  return data
}

/**
 * What was wrong, in plain words. Present tense only while the server still sees it.
 *
 * @param {Problem} problem
 * @param {string} [deviceName]
 */
export function describeProblem({ kind, subject, detail, state }, deviceName = 'Device') {
  const ongoing = state === 'ongoing'
  const was = ongoing ? 'is' : 'was'
  const had = ongoing ? 'has' : 'had'
  const condition = detail === 'unknown' ? 'in an unknown state' : detail
  switch (kind) {
    case 'device': return `${deviceName} ${was} not answering`
    case 'service': return `${subject} ${was} ${condition}`
    case 'container': return `Container ${subject} ${was} ${condition === 'exited' ? 'stopped' : condition}`
    case 'drive_health': return `Drive ${subject} ${detail === 'failing' ? `${was} failing` : `${had} a health warning`}`
    case 'disk_usage': // The server keeps the worst reading, which the disk may have dropped below since.
      return `Disk ${subject} ${/^\d/.test(detail) ? 'reached' : had} ${detail}`
    case 'btrfs': return `Btrfs on ${subject} ${had} device errors`
    case 'docker': return `Docker status check ${ongoing ? 'is failing' : 'was failing'}`
    case 'agent': return `Agent ${was} reporting an error`
    default: return subject ? `${subject}: ${detail}` : detail
  }
}

/** Elapsed time to the nearest minute. */
export function formatLength(ms) {
  const minutes = Math.round(ms / 60000)
  if (minutes < 1) return 'less than 1 min'
  const parts = [[Math.floor(minutes / 1440), 'd'], [Math.floor(minutes / 60) % 24, 'h'], [minutes % 60, 'min']]
  const first = parts.findIndex(([value]) => value)
  return parts.slice(first, first + 2).filter(([value]) => value).map(part => part.join(' ')).join(' ')
}

/**
 * Local dates and clock times. Tests pass a locale and time zone; the page uses the browser's.
 *
 * @param {{ locale?: string, timeZone?: string }} [options]
 */
export function createCalendar({ locale, timeZone } = {}) {
  const key = new Intl.DateTimeFormat('en-US', { timeZone, calendar: 'gregory', numberingSystem: 'latn', year: 'numeric', month: 'numeric', day: 'numeric' })
  const heading = new Intl.DateTimeFormat(locale, { timeZone, weekday: 'short', month: 'short', day: 'numeric' })
  const clock = new Intl.DateTimeFormat(locale, { timeZone, hour: 'numeric', minute: '2-digit' })
  const zoned = new Intl.DateTimeFormat(locale, { timeZone, hour: 'numeric', minute: '2-digit', timeZoneName: 'short' })
  const date = new Intl.DateTimeFormat(locale, { timeZone, month: 'short', day: 'numeric' })
  const zone = ms => zoned.formatToParts(ms).find(part => part.type === 'timeZoneName')?.value
  /** The local date as a whole day number, so neighbouring days differ by 1 even when a day has 23 or 25 hours. */
  const day = ms => {
    const part = Object.fromEntries(key.formatToParts(ms).map(({ type, value }) => [type, Number(value)]))
    return Date.UTC(part.year, part.month - 1, part.day) / DAY_MS
  }
  const on = (ms, reference, time) => day(ms) === day(reference) ? time : `${date.format(ms)}, ${time}`
  return {
    day,
    time: ms => clock.format(ms),
    /** A clock time, with its date when that differs from the reference's. */
    moment: (ms, reference) => on(ms, reference, clock.format(ms)),
    dayLabel(ms, now) {
      const ago = day(now) - day(ms)
      return ago === 0 ? 'Today' : ago === 1 ? 'Yesterday' : heading.format(ms)
    },
    between(from, to, reference) {
      // Across a clock change the same clock time can occur twice, so name the zones.
      if (zone(from) !== zone(to)) return `${on(from, reference, zoned.format(from))} and ${on(to, from, zoned.format(to))}`
      const start = clock.formatToParts(from)
      const period = start.at(-1)
      const shared = period?.type === 'dayPeriod' && day(from) === day(to)
        && clock.formatToParts(to).at(-1)?.value === period.value
      const time = shared ? start.slice(0, -1).map(part => part.value).join('').trim() : clock.format(from)
      return `${on(from, reference, time)} and ${on(to, from, clock.format(to))}`
    },
  }
}

/**
 * How a problem ended, or that it hasn't.
 *
 * @param {Problem} problem
 * @param {string} updatedAt when the server answered, on the same clock as the problem's times
 * @param {Calendar} calendar
 */
export function describeOutcome(problem, updatedAt, calendar) {
  const start = Date.parse(problem.start)
  const seen = Date.parse(problem.lastSeenAt)
  if (problem.state === 'ongoing') return `Still going, first seen ${formatLength(Date.parse(updatedAt) - start)} ago`
  if (problem.state === 'unknown') return `Unknown if it's fixed. Last seen ${calendar.moment(seen, start)}`
  if (problem.end) return `Ended after ${formatLength(Date.parse(problem.end) - start)}`
  return `Ended between ${calendar.between(seen, Date.parse(problem.goneAt ?? ''), start)}`
}

/**
 * Split newest-first problems by the local day they started.
 *
 * @param {Problem[]} problems
 * @param {number} now
 * @param {Calendar} calendar
 */
export function groupByDay(problems, now, calendar) {
  /** @type {Array<{ day: number, label: string, problems: Problem[] }>} */
  const groups = []
  for (const problem of problems) {
    const start = Date.parse(problem.start)
    const day = calendar.day(start)
    if (groups.at(-1)?.day !== day) groups.push({ day, label: calendar.dayLabel(start, now), problems: [] })
    groups.at(-1)?.problems.push(problem)
  }
  return groups
}

/**
 * A few problems to show first, newest first. Ongoing ones take the places before finished ones,
 * however long ago they started.
 *
 * @param {Problem[]} problems
 * @param {(problem: Problem) => boolean} [isRecent]
 */
export function previewProblems(problems, isRecent = () => true) {
  const ongoing = problems.filter(problem => problem.state === 'ongoing')
  const others = problems.filter(problem => problem.state !== 'ongoing' && isRecent(problem))
  const picked = new Set([...ongoing, ...others].slice(0, PREVIEW_LIMIT))
  return problems.filter(problem => picked.has(problem))
}

/** Whether a problem started today or yesterday. */
export function startedRecently(problem, now, calendar) {
  return calendar.day(now) - calendar.day(Date.parse(problem.start)) <= 1
}
