import test from 'node:test'
import assert from 'node:assert/strict'
import {
  createCalendar, describeOutcome, describeProblem, formatLength, groupByDay, previewProblems, startedRecently, validateProblems,
} from '../src/timeline/timeline.js'

const calendar = createCalendar({ locale: 'en-US', timeZone: 'America/New_York' })
const plain = text => text.replaceAll('\u202f', ' ')

/** @param {Record<string, any>} [overrides] */
const problem = (overrides = {}) => ({
  device: 'server', kind: 'service', subject: 'nginx.service', severity: 'warning', detail: 'failed', state: 'ended',
  start: '2026-01-10T03:02:00-05:00', end: '2026-01-10T03:15:00-05:00',
  lastSeenAt: '2026-01-10T03:14:50-05:00', goneAt: '2026-01-10T03:15:00-05:00', ...overrides,
})
const outcome = (overrides, updatedAt = '2026-01-10T09:00:00-05:00') =>
  plain(describeOutcome(problem(overrides), updatedAt, calendar))

test('says what was wrong in plain words', () => {
  for (const [overrides, expected] of [
    [{}, 'nginx.service was failed'],
    [{ state: 'ongoing' }, 'nginx.service is failed'],
    [{ state: 'unknown' }, 'nginx.service was failed'],
    [{ detail: 'unknown' }, 'nginx.service was in an unknown state'],
    [{ kind: 'device', subject: null, detail: 'Not answering' }, 'Device was not answering'],
    [{ kind: 'container', subject: 'redis', detail: 'exited' }, 'Container redis was stopped'],
    [{ kind: 'drive_health', subject: 'sda', detail: 'failing' }, 'Drive sda was failing'],
    [{ kind: 'drive_health', subject: 'sda', detail: 'warning', state: 'ongoing' }, 'Drive sda has a health warning'],
    [{ kind: 'disk_usage', subject: 'sda', detail: '93% used on /data' }, 'Disk sda reached 93% used on /data'],
    [{ kind: 'disk_usage', subject: 'sda', detail: 'critical usage on /data' }, 'Disk sda had critical usage on /data'],
    [{ kind: 'btrfs', subject: '/data', detail: 'x' }, 'Btrfs on /data had device errors'],
    [{ kind: 'docker', subject: null, detail: 'x' }, 'Docker status check was failing'],
    [{ kind: 'agent', subject: null, detail: 'x', state: 'ongoing' }, 'Agent is reporting an error'],
    [{ kind: 'later', subject: 'ups', detail: 'on battery' }, 'ups: on battery'],
  ]) assert.equal(describeProblem(/** @type {any} */ (problem(overrides))), expected)
  assert.equal(describeProblem(/** @type {any} */ (problem({ kind: 'device', subject: null })), 'Home Server'), 'Home Server was not answering')
})

test('formats elapsed time with at most two units', () => {
  const minute = 60000
  assert.deepEqual([10000, 13 * minute, 60 * minute, 125 * minute, 1445 * minute, 3000 * minute].map(formatLength),
    ['less than 1 min', '13 min', '1 h', '2 h 5 min', '1 d', '2 d 2 h'])
})

test('never presents an ongoing, unknown or unobserved end as a recovery', () => {
  assert.equal(outcome({}), 'Ended after 13 min')
  assert.equal(outcome({ state: 'ongoing', end: null, goneAt: null }), 'Still going, first seen 5 h 58 min ago')
  assert.equal(outcome({ state: 'unknown', end: null, goneAt: null }), "Unknown if it's fixed. Last seen 3:14 AM")
  const unseen = (lastSeenAt, goneAt) => outcome({ end: null, lastSeenAt, goneAt })
  assert.equal(unseen('2026-01-10T03:10:00-05:00', '2026-01-10T07:40:00-05:00'), 'Ended between 3:10 and 7:40 AM')
  assert.equal(unseen('2026-01-10T11:50:00-05:00', '2026-01-10T12:10:00-05:00'), 'Ended between 11:50 AM and 12:10 PM')
  assert.equal(unseen('2026-01-10T23:50:00-05:00', '2026-01-11T07:40:00-05:00'), 'Ended between 11:50 PM and Jan 11, 7:40 AM')
  assert.equal(unseen('2026-01-11T03:10:00-05:00', '2026-01-11T07:40:00-05:00'), 'Ended between Jan 11, 3:10 and 7:40 AM')
})

test('counts real elapsed time and names the zones across clock changes', () => {
  assert.equal(outcome({ start: '2026-03-08T01:30:00-05:00', end: '2026-03-08T03:30:00-04:00' }), 'Ended after 1 h')
  assert.equal(outcome({ start: '2026-11-01T00:30:00-04:00', end: '2026-11-01T02:30:00-05:00' }), 'Ended after 3 h')
  assert.equal(outcome({ start: '2026-11-01T00:30:00-04:00', end: null, lastSeenAt: '2026-11-01T01:50:00-04:00', goneAt: '2026-11-01T01:10:00-05:00' }),
    'Ended between 1:50 AM EDT and 1:10 AM EST')
})

test('groups by local start day across midnight and clock changes', () => {
  const labels = (now, ...starts) => groupByDay(starts.map(start => /** @type {any} */ (problem({ start }))), Date.parse(now), calendar)
    .map(group => [group.label, group.problems.length])
  assert.deepEqual(labels('2026-01-10T09:00:00-05:00', '2026-01-10T05:30:00Z', '2026-01-10T05:00:00Z', '2026-01-10T04:59:00Z', '2026-01-08T12:00:00Z'),
    [['Today', 2], ['Yesterday', 1], ['Thu, Jan 8', 1]])
  assert.deepEqual(labels('2026-03-09T00:10:00-04:00', '2026-03-08T00:05:00-05:00', '2026-03-07T23:55:00-05:00'),
    [['Yesterday', 1], ['Sat, Mar 7', 1]])
  assert.deepEqual(labels('2026-11-01T23:30:00-05:00', '2026-11-01T00:10:00-04:00', '2026-10-31T23:50:00-04:00'),
    [['Today', 1], ['Yesterday', 1]])
})

test('previews at most three problems, from today and yesterday or still ongoing', () => {
  const starts = ['2026-01-10T08:00:00Z', '2026-01-10T07:00:00Z', '2026-01-09T07:00:00Z', '2026-01-09T06:00:00Z']
  const problems = starts.map(start => problem({ start }))
  const preview = (list, now) => previewProblems(/** @type {any} */ (list), item => startedRecently(item, Date.parse(now), calendar))
  assert.equal(preview(problems, '2026-01-10T14:00:00Z').length, 3)
  assert.equal(preview(problems, '2026-01-11T14:00:00Z').length, 2)
  assert.equal(preview(problems, '2026-01-13T14:00:00Z').length, 0)
  const ongoing = problem({ start: '2026-01-05T06:00:00Z', state: 'ongoing', end: null, goneAt: null })
  assert.deepEqual(preview([...problems, ongoing], '2026-01-10T14:00:00Z'), [problems[0], problems[1], ongoing])
  assert.deepEqual(preview([...problems, ongoing], '2026-01-13T14:00:00Z'), [ongoing])
})

test('rejects responses the timeline cannot describe', () => {
  const report = { updatedAt: '2026-01-10T14:00:00Z', problems: [problem()] }
  assert.equal(validateProblems(report), report)
  for (const bad of [null, {}, { ...report, problems: null }, { ...report, updatedAt: 'soon' },
    ...[{ start: 'x' }, { state: 'paused' }, { goneAt: null }, { subject: 4 }].map(change => ({ ...report, problems: [problem(change)] }))]) {
    assert.throws(() => validateProblems(bad), /Invalid problem history/)
  }
})
