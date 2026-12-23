import { memo, useId, useState } from 'react'
import { AlertTriangle, CircleAlert } from 'lucide-react'
import { createCalendar, describeOutcome, describeProblem, groupByDay, previewProblems, startedRecently } from './timeline.js'
import './styles.css'

const calendar = createCalendar()

function Entry({ problem, updatedAt, name }) {
  const critical = problem.severity === 'critical'
  const Icon = critical ? CircleAlert : AlertTriangle
  const severity = critical ? 'Critical' : 'Warning'
  return <li className="mc-tl-entry">
    <time dateTime={problem.start} title={new Date(problem.start).toLocaleString()}>{calendar.time(Date.parse(problem.start))}</time>
    <Icon size={14} className={critical ? 'mc-tl-critical' : 'mc-tl-warning'} role="img" aria-label={severity}/>
    <span className="mc-tl-what">{describeProblem(problem, name)}{name && problem.kind !== 'device' && <> <span>on {name}</span></>}</span>
    <span className={`mc-tl-outcome${problem.state === 'ended' ? '' : ' mc-tl-open'}`}>{describeOutcome(problem, updatedAt, calendar)}</span>
  </li>
}

/** Problems by day: a short preview, with a button for the rest. */
function Days({ report, problems, preview, names, healthy = true }) {
  const [all, setAll] = useState(false)
  const listId = useId()
  const shown = all ? problems : preview
  const more = problems.length > preview.length
  return <>
    {!shown.length && <p className="mc-tl-note">{healthy ? 'No new problems today or yesterday.'
      : 'Nothing new recorded today or yesterday, but not every host is healthy right now.'}</p>}
    {/* Focusable only when it can scroll, so the keyboard can reach the end of a long list. */}
    <div id={listId} className={all ? 'mc-tl-days mc-tl-all' : 'mc-tl-days'} tabIndex={all ? 0 : undefined}
      role={all ? 'region' : undefined} aria-label={all ? 'All recorded problems' : undefined}>
      {groupByDay(shown, Date.now(), calendar).map(group => <div className="mc-tl-day" key={group.day}>
        <h3 className="mc-tl-date">{group.label}</h3>
        <ul>{group.problems.map(problem => <Entry key={[problem.device, problem.kind, problem.subject, problem.start].join('\n')}
          problem={problem} updatedAt={report.updatedAt} name={names ? names[problem.device] ?? problem.device : undefined}/>)}</ul>
      </div>)}
    </div>
    {more && <button type="button" className="mc-tl-more" aria-expanded={all} aria-controls={listId} onClick={() => setAll(value => !value)}>
      {all ? 'Show fewer' : `Show all ${problems.length}`}
    </button>}
  </>
}

/**
 * @param {import('./useProblems.js').ProblemState} state
 * @param {boolean} healthy
 */
function statusNote({ report, error }, healthy) {
  if (error === 'missing') return "This server doesn't record problem history. Update the dashboard server to see it here."
  if (error && !report) return "Couldn't load the problem history. Trying again every minute."
  if (error && report) return `Couldn't refresh the problem history. Showing it as of ${calendar.moment(Date.parse(report.updatedAt), Date.now())}.`
  if (!report) return 'Loading problem history…'
  if (report.problems.length) return ''
  return healthy ? 'No problems recorded in the last 7 days.'
    : 'Nothing recorded in the last 7 days, but not every host is healthy right now.'
}

/**
 * Recorded problems of every device, above both layouts.
 *
 * @param {{ state: import('./useProblems.js').ProblemState, names: Record<string, string>, healthy: boolean }} props
 */
function TimelineSection({ state, names, healthy }) {
  const problems = state.report?.problems ?? []
  const ongoing = problems.filter(problem => problem.state === 'ongoing').length
  const note = statusNote(state, healthy)
  return <section className="mc-tl" aria-labelledby="mc-tl-title">
    <div className="mc-rule">
      <h2 id="mc-tl-title">WHAT HAPPENED</h2><i/>
      <span>{ongoing > 0 && `${ongoing} ONGOING · `}{problems.length > 0 && `${problems.length} IN `}7 DAYS</span>
    </div>
    <div className="mc-tl-shell">
      <p className="mc-tl-note" role="status">{note}</p>
      {state.report && problems.length > 0 && <Days report={state.report} problems={problems} names={names} healthy={healthy}
        preview={previewProblems(problems, problem => startedRecently(problem, Date.now(), calendar))}/>}
    </div>
  </section>
}

/**
 * One device's recorded problems, for the Focus panel. The shared timeline explains loading and failures.
 *
 * @param {{ report: import('./timeline.js').ProblemReport | null, device: string, status: string }} props
 */
function HostSection({ report, device, status }) {
  if (!report) return null
  const problems = report.problems.filter(problem => problem.device === device)
  const trouble = ['down', 'stale', 'degraded'].includes(status)
  const empty = trouble ? `${status[0].toUpperCase()}${status.slice(1)} now, none recorded in 7 days` : 'None recorded in 7 days'
  return <section className="panel mc-tl mc-tl-host" aria-labelledby="mc-tl-host-title">
    <div className="heading">
      <h3 id="mc-tl-host-title">Problems</h3>
      <span>{problems.length ? `${problems.length} in 7 days` : empty}</span>
    </div>
    {problems.length > 0 && <Days report={report} problems={problems} preview={previewProblems(problems)} names={null}/>}
  </section>
}

// The page re-renders every second with live readings; these change only with their own data.
export const Timeline = memo(TimelineSection)
export const HostProblems = memo(HostSection)
