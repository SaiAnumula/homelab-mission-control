import { useState } from 'react'
import { AlertTriangle, ChevronDown, Clock3, Radio, RefreshCw, ShieldAlert, ShieldCheck, ShieldOff } from 'lucide-react'
import { DEFAULT_RESOLVED_LIMIT, summarizeMonitor } from './monitor.js'
import './styles.css'

const MAX_INLINE_CHECKS = 6

/**
 * Format a Unix-second timestamp for HTML `dateTime` and hover `title`.
 *
 * @param {number} timestampSec
 */
function timestampAttrs(timestampSec) {
  const date = new Date(timestampSec * 1000)
  if (!Number.isFinite(date.getTime())) return {}
  return { dateTime: date.toISOString(), title: date.toLocaleString() }
}

/** @param {{ host: any, canFocusHost: boolean }} props */
function HostRow({ host, canFocusHost }) {
  const [showAllChecks, setShowAllChecks] = useState(false)
  const visibleLimit = Math.max(MAX_INLINE_CHECKS, host.failingCount)
  const hiddenCount = host.checks.length - visibleLimit
  const displayedChecks = showAllChecks || hiddenCount <= 0 ? host.checks : host.checks.slice(0, visibleLimit)

  const percent = host.uptime.percent
  let meterTone = 'muted'
  if (percent !== null) {
    if (host.status === 'expected_offline') meterTone = 'muted'
    else if (host.status === 'unreachable' || percent < 95) meterTone = 'danger'
    else if (host.status === 'degraded' || percent < 99.5) meterTone = 'warn'
    else meterTone = 'healthy'
  }

  return <li className={`mc-mon-host is-${host.tone}`}>
    <div className="mc-mon-host-head">
      <div className="mc-mon-host-id">
        {canFocusHost ? (
          <button
            type="button"
            className="mc-mon-host-link"
            onClick={() => { globalThis.location.hash = encodeURIComponent(host.id) }}
            title={`Focus ${host.name}`}
          >
            {host.name}
          </button>
        ) : (
          <h4>{host.name}</h4>
        )}
        {host.name !== host.id && <code className="mc-mon-code">{host.id}</code>}
      </div>
      <span className={`mc-mon-badge is-${host.tone}`}>
        <i aria-hidden="true" />
        {host.statusLabel}
      </span>
    </div>

    <div className="mc-mon-uptime">
      <span className={`mc-mon-pct is-${meterTone}`}>{host.uptime.percentLabel}</span>
      <span className="mc-mon-meter" aria-hidden="true">
        <i
          className={`is-${meterTone}`}
          style={{ width: percent === null ? '0%' : `${Math.max(0, Math.min(100, percent))}%` }}
        />
      </span>
      <span className="mc-mon-observed">
        {host.uptime.observedLabel}
        {host.uptime.downLabel && <> · <b className="is-warn-text">{host.uptime.downLabel}</b></>}
      </span>
    </div>

    {host.checks.length > 0 && (
      <div className="mc-mon-checks" aria-label={`External checks for ${host.name}`}>
        {displayedChecks.map(check => {
          const checkTone = host.status === 'expected_offline' && !check.ok ? 'muted' : check.state
          return (
            <span key={check.id} className={`mc-mon-check is-${checkTone}`}>
              <span className="mc-mon-check-name">{check.id}</span>
              <code className="mc-mon-code">{check.display}</code>
            </span>
          )
        })}
        {hiddenCount > 0 && (
          <button
            type="button"
            className="mc-mon-inline-toggle"
            onClick={() => setShowAllChecks(value => !value)}
            aria-expanded={showAllChecks}
          >
            {showAllChecks ? 'Show fewer' : `+${hiddenCount} passing`}
          </button>
        )}
      </div>
    )}
  </li>
}

/** @param {{ incident: any, defaultOpen: boolean }} props */
function IncidentRow({ incident, defaultOpen }) {
  const [userExpanded, setUserExpanded] = useState(/** @type {boolean | null} */ (null))
  const expanded = userExpanded ?? defaultOpen
  const panelId = `mc-mon-inc-${incident.id.replace(/[^a-zA-Z0-9_-]/g, '_')}`

  return <li className={`mc-mon-incident ${incident.isOpen ? `is-open is-${incident.tone}` : 'is-resolved'}`}>
    <button
      type="button"
      className="mc-mon-incident-trigger"
      onClick={() => setUserExpanded(!expanded)}
      aria-expanded={expanded}
      aria-controls={panelId}
    >
      <div className="mc-mon-incident-main">
        <div className="mc-mon-incident-top">
          <span className={`mc-mon-badge is-${incident.isOpen ? incident.tone : 'muted'}`}>
            {incident.isOpen ? 'Open' : 'Resolved'}
          </span>
          <strong className="mc-mon-incident-host">{incident.hostName}</strong>
          <span className={`mc-mon-incident-kind${incident.isOpen ? ` is-${incident.tone}-text` : ''}`}>
            {incident.kindLabel}
          </span>
        </div>
        <div className="mc-mon-incident-meta">
          <time {...timestampAttrs(incident.startedAt)}>{incident.startedLabel}</time>
          <span aria-hidden="true">·</span>
          <span className={incident.isOpen ? `is-${incident.tone}-text` : ''}>{incident.durationLabel}</span>
          {incident.hostDowntimeLabel && !incident.isOpen && (
            <>
              <span aria-hidden="true">·</span>
              <span>{incident.hostDowntimeLabel}</span>
            </>
          )}
          {incident.affectedServices.length > 0 && (
            <>
              <span aria-hidden="true">·</span>
              <span className="mc-mon-services">{incident.affectedServices.join(', ')}</span>
            </>
          )}
        </div>
      </div>
      <span className="mc-mon-incident-chevron" aria-hidden="true">
        <span className="mc-mon-step-count">{incident.transitions.length}</span>
        <ChevronDown size={14} className={expanded ? 'is-rotated' : ''} />
      </span>
    </button>

    {expanded && (
      <div id={panelId} className="mc-mon-timeline">
        <ol className="mc-mon-transitions">
          {incident.transitions.map((transition, index) => (
            <li key={`${transition.at}-${transition.kind}-${index}`} className={`mc-mon-transition is-${transition.tone}`}>
              <span className="mc-mon-dot" aria-hidden="true" />
              <div className="mc-mon-transition-body">
                <div className="mc-mon-transition-head">
                  <time className="mc-mon-code" {...timestampAttrs(transition.at)}>{transition.timeLabel}</time>
                  <span className={`mc-mon-transition-kind is-${transition.tone}-text`}>{transition.label}</span>
                </div>
                {transition.detail && <div className="mc-mon-transition-detail">{transition.detail}</div>}
              </div>
            </li>
          ))}
        </ol>
        <div className="mc-mon-incident-foot">
          <span>Incident <code className="mc-mon-code">{incident.id}</code></span>
          {incident.endedAt != null && (
            <span>Ended <time {...timestampAttrs(incident.endedAt)}>{incident.endedLabel}</time></span>
          )}
        </div>
      </div>
    )}
  </li>
}

/**
 * Off-site external monitoring section: monitor health, 24h host reachability, and incident timeline.
 * Renders nothing when GET /api/monitor returns 404 (disabled) or before the initial probe resolves.
 *
 * @param {{
 *   monitor: { state: import('./monitor.js').MonitorState, nowSec: number, refresh: () => void },
 *   devices: Array<{ id: string, name?: string }>,
 *   view: import('../view.js').ViewMode,
 * }} props
 */
export function ExternalMonitorSection({ monitor, devices, view }) {
  const [showAllResolved, setShowAllResolved] = useState(false)
  const summary = summarizeMonitor(monitor.state, devices, monitor.nowSec)
  if (!summary.visible) return null

  const StatusIcon = summary.tone === 'danger'
    ? ShieldAlert
    : summary.tone === 'warn'
      ? AlertTriangle
      : summary.tone === 'healthy'
        ? ShieldCheck
        : ShieldOff

  const ruleRight = summary.mode === 'ready' && summary.health
    ? `${summary.health.stale ? 'STALE · ' : ''}${summary.health.cadenceLabel.toUpperCase()} · ${summary.health.windowHours}H WINDOW`
    : 'UNAVAILABLE'

  const resolvedList = summary.resolvedIncidents ?? []
  const displayedResolved = showAllResolved ? resolvedList : resolvedList.slice(0, DEFAULT_RESOLVED_LIMIT)
  const hiddenResolvedCount = resolvedList.length - DEFAULT_RESOLVED_LIMIT
  const openList = summary.openIncidents ?? []
  const hostList = summary.hosts ?? []
  const expectedOfflineCount = hostList.filter(host => host.status === 'expected_offline').length
  const activeHosts = hostList.filter(host => host.status !== 'expected_offline')
  const reachableActiveCount = activeHosts.filter(host => host.reachable).length

  return <section className="mc-mon" aria-label="External monitor">
    <div className="mc-rule">
      <span>{summary.mode === 'ready' && summary.health?.stale ? 'EXTERNAL MONITOR · STALE' : 'EXTERNAL MONITOR'}</span>
      <i />
      <span>{ruleRight}</span>
    </div>

    <div className={`mc-mon-shell is-${summary.tone}`}>
      {summary.mode !== 'ready' ? (
        <div className="mc-mon-unavailable" role="status">
          <div className="mc-mon-unavailable-head">
            <span className="mc-mon-status-icon is-warn"><StatusIcon size={16} /></span>
            <div>
              <h2>{summary.headline}</h2>
              <p className="mc-mon-error-msg">{summary.error}</p>
            </div>
            <button
              type="button"
              className="mc-mon-retry"
              onClick={() => monitor.refresh()}
              disabled={monitor.state.loading}
              aria-busy={monitor.state.loading}
            >
              <RefreshCw size={13} className={monitor.state.loading ? 'mc-spin' : ''} />
              <span>Retry</span>
            </button>
          </div>
          {summary.guidance && <p className="mc-mon-guidance">{summary.guidance}</p>}
        </div>
      ) : (
        <>
          <div className="mc-mon-health">
            <div className="mc-mon-health-main">
              <span className={`mc-mon-status-icon is-${summary.tone}`} aria-hidden="true">
                <StatusIcon size={16} />
              </span>
              <div className="mc-mon-health-text">
                <div className="mc-mon-headline-row">
                  <h2>{summary.headline}</h2>
                  {summary.health?.stale && summary.headline !== 'Monitor snapshot stale' && (
                    <span className="mc-mon-badge is-warn">Stale snapshot</span>
                  )}
                </div>
                {summary.health && (
                  <div className="mc-mon-health-meta">
                    <span>
                      <Clock3 size={12} aria-hidden="true" />
                      Last sweep <time {...timestampAttrs(summary.health.lastCompletedAt)}>{summary.health.lastSweepAge}</time>
                    </span>
                    <span aria-hidden="true">·</span>
                    <span>
                      <Radio size={12} aria-hidden="true" />
                      {summary.health.cadenceLabel}
                    </span>
                    {summary.health.channels.map(channel => (
                      <span key={channel.id} className={channel.tone === 'warn' ? 'is-warn-text' : ''}>
                        <span aria-hidden="true">· </span>
                        {channel.label}: <b>{channel.value}</b>
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
            <div className="mc-mon-health-counts">
              {expectedOfflineCount > 0 && activeHosts.length > 0 ? (
                <span>
                  <b>{reachableActiveCount}</b>/{activeHosts.length} active · {expectedOfflineCount} offline
                </span>
              ) : (
                <span>
                  <b>{hostList.filter(host => host.reachable).length}</b>/{hostList.length} reachable
                </span>
              )}
              <span className={openList.length > 0 ? 'is-danger-text' : ''}>
                <b>{openList.length}</b> open {openList.length === 1 ? 'incident' : 'incidents'}
              </span>
            </div>
          </div>

          {summary.staleWarning && (
            <div className="mc-mon-banner is-warn" role="status">
              <AlertTriangle size={15} aria-hidden="true" />
              <p>{summary.staleWarning}</p>
            </div>
          )}

          {summary.refreshWarning && (
            <div className="mc-mon-banner is-warn" role="status">
              <AlertTriangle size={15} aria-hidden="true" />
              <p>{summary.refreshWarning}</p>
            </div>
          )}

          <div className="mc-mon-body">
            <div className="mc-mon-col">
              <div className="mc-mon-col-head">
                <h3>Host reachability ({summary.health?.windowHours ?? 24}h)</h3>
                <span>{hostList.length} {hostList.length === 1 ? 'host' : 'hosts'}</span>
              </div>
              {hostList.length === 0 ? (
                <p className="mc-mon-empty">No hosts are configured in the external monitor snapshot.</p>
              ) : (
                <ul className="mc-mon-hosts">
                  {hostList.map(host => (
                    <HostRow key={host.id} host={host} canFocusHost={view === 'focus' && host.hasDeviceMatch} />
                  ))}
                </ul>
              )}
            </div>

            <div className="mc-mon-col mc-mon-col-incidents">
              <div className="mc-mon-col-head">
                <h3>Incidents &amp; outage history</h3>
                <span>
                  {openList.length > 0
                    ? `${openList.length} open · ${resolvedList.length} resolved`
                    : resolvedList.length > 0
                      ? `${resolvedList.length} resolved`
                      : 'Clear'}
                </span>
              </div>

              {openList.length === 0 && resolvedList.length === 0 ? (
                <p className="mc-mon-empty">No outages or service incidents recorded in the current history.</p>
              ) : (
                <div className="mc-mon-incident-groups">
                  {openList.length > 0 && (
                    <ul className="mc-mon-incidents" aria-label="Open incidents">
                      {openList.map((incident, index) => (
                        <IncidentRow key={incident.id} incident={incident} defaultOpen={index === 0 && openList.length <= 2} />
                      ))}
                    </ul>
                  )}

                  {resolvedList.length > 0 && (
                    <div className="mc-mon-resolved-group">
                      {openList.length > 0 && <div className="mc-mon-sublabel">Resolved history</div>}
                      <ul className="mc-mon-incidents" aria-label="Resolved incidents">
                        {displayedResolved.map(incident => (
                          <IncidentRow key={incident.id} incident={incident} defaultOpen={false} />
                        ))}
                      </ul>
                      {hiddenResolvedCount > 0 && (
                        <div className="mc-mon-more">
                          <button
                            type="button"
                            className="mc-mon-more-btn"
                            onClick={() => setShowAllResolved(value => !value)}
                            aria-expanded={showAllResolved}
                          >
                            {showAllResolved ? 'Show fewer resolved incidents' : `Show all ${resolvedList.length} resolved incidents`}
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  </section>
}
